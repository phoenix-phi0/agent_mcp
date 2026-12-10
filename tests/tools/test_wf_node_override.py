import sys as _sys, pathlib as _pl
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[2]))  # 项目根，run_all 不设 PYTHONPATH
"""按节点换卡 / 换模型：roles / models 的键可以写流程里的节点名，只影响这个名字的节点。

- 同一个角色（ENGINEER）出现在「实现」「收尾」两个节点：只换「收尾」的卡和模型，「实现」不动；
- 遍历里的同名节点「验收」：每一项都换；
- 优先级：当次 execute > 分配清单单项 > 按节点 > 按角色 > 流程原值；status 里每步带实际卡、模型和来源；
- 键既不是卡名也不是节点名：configure / start 报错并列出可用节点，start 不留半截记录；
  拿不到节点清单时不报错、给警告；
- 运行中 configure 只影响后面的节点，history 记下改动；
- 节点名和角色名同名：按节点处理，并给警告。
全程离线假模型。
"""
import json
import shutil
import tempfile
from pathlib import Path

from dsl.client import ScriptClient
from tools import workflow_ctl as wc

ROOT = Path(__file__).resolve().parents[2]

FLOW = '''计划
    任务 列模块
    角色 ARCHITECT
    记录 plan
遍历 m 于 plan.modules
    实现
        任务 m.name
        角色 ENGINEER
        记录 impl
    验收
        任务 m.name
        角色 QA_ENGINEER
        文本 impl
        记录 check
收尾
    任务 汇总
    角色 ENGINEER
    记录 summary
'''
ENTRY = '用包 workflow\n编排执行 flow.wf\n'
CARDS = ('ARCHITECT', 'ENGINEER', 'QA_ENGINEER', 'ENGINEER_SENIOR', 'QA_SENIOR', 'ENGINEER_LITE')
REPLIES = [{'modules': [{'name': 'A'}, {'name': 'B'}]},
           {'v': 'A'}, {'decide': '通过'}, {'v': 'B'}, {'decide': '通过'}, {'summary': 'ok'}]
HAIKU = 'cli:claude/haiku'


def check(cond, msg):
    if not cond:
        raise AssertionError(msg)
    print('  ✓', msg)


def raises(fn, text):
    try:
        fn()
    except wc.ControlError as e:
        if text not in str(e):
            raise AssertionError(f'报错内容不对：{e}')
        return str(e)
    raise AssertionError('应当报错')


def client(replies):
    c = ScriptClient(list(replies))
    c.offline = True
    return c


def demo(tmp, name, flow=FLOW):
    d = tmp / name
    for card in CARDS:
        folder = d / 'agents' / card
        folder.mkdir(parents=True)
        (folder / 'SOUL.md').write_text(f'你是 {card}。', encoding='utf-8')
        (folder / 'agent.json').write_text(json.dumps({
            'model': 'cli:claude/sonnet', 'effort': 'medium', 'tools': [], 'skills': [], 'packages': []}),
            encoding='utf-8')
    (d / 'flow.wf').write_text(flow, encoding='utf-8')
    (d / 'run.zs').write_text(ENTRY, encoding='utf-8')
    return d


def tasks(s):
    return [x for x in s['steps'] if x['status'] == 'ok']


def test_node_only(tmp):
    """同一角色两个节点，只换「收尾」的卡和模型。"""
    c = client(REPLIES)
    s = wc.start(demo(tmp, 'node-only'), mode='auto', wait=True, client=c,
                 roles={'收尾': 'ENGINEER_SENIOR'}, models={'收尾': HAIKU})
    steps = tasks(s)
    check(s['status'] == 'done' and len(steps) == 6, '跑完 6 步')
    impl = [x for x in steps if x['name'] == '实现']
    check(all(x['role'] == 'ENGINEER' and 'default_role' not in x and x['model'] != HAIKU for x in impl),
          '「实现」两次都还是 ENGINEER、卡里的默认模型')
    end = steps[-1]
    check(end['name'] == '收尾' and end['role'] == 'ENGINEER_SENIOR' and end['default_role'] == 'ENGINEER'
          and end['model'] == HAIKU, '「收尾」换成 ENGINEER_SENIOR + haiku')
    check(end['override']['card_from'] == 'node' and end['override']['model_from'] == 'node'
          and end['override']['node'] == '收尾', '「收尾」这步的来源记为按节点')
    check(impl[0]['override']['card_from'] == 'flow' and impl[0]['override']['model_from'] == 'card',
          '没换的步骤来源是流程原值 / 卡默认模型')
    check(sorted((o['kind'], o['key'], o['by']) for o in s['overrides'])
          == [('models', '收尾', 'node'), ('roles', '收尾', 'node')], 'status.overrides 标明按节点')
    check('warnings' not in s, '没有同名冲突，不给警告')


def test_loop_node(tmp):
    """遍历里的同名节点「验收」每一项都换；按角色的覆盖照旧对其他节点生效。"""
    c = client(REPLIES)
    s = wc.start(demo(tmp, 'loop'), mode='auto', wait=True, client=c,
                 roles={'验收': 'QA_SENIOR'}, models={'ENGINEER': HAIKU})
    steps = tasks(s)
    check([x['role'] for x in steps if x['name'] == '验收'] == ['QA_SENIOR', 'QA_SENIOR'], '两项的「验收」都换成 QA_SENIOR')
    eng = [x for x in steps if x.get('default_role', x['role']) == 'ENGINEER']
    check(len(eng) == 3 and all(x['model'] == HAIKU and x['override']['model_from'] == 'role' for x in eng),
          '按角色的模型覆盖照旧作用于 ENGINEER 的三个步骤（来源 role）')
    by = {(o['kind'], o['key']): o['by'] for o in s['overrides']}
    check(by == {('roles', '验收'): 'node', ('models', 'ENGINEER'): 'role'}, 'status 区分按节点 / 按角色')


def test_priority(tmp):
    """execute > 分配清单单项 > 按节点 > 按角色 > 流程原值。"""
    base = dict(mode='auto', roles={'ENGINEER': 'ENGINEER_LITE', '实现': 'ENGINEER_SENIOR'},
                models={'ENGINEER': 'cli:fake/role', '实现': 'cli:fake/node'},
                override_by={'roles': {'ENGINEER': 'role', '实现': 'node'},
                             'models': {'ENGINEER': 'role', '实现': 'node'}})
    impl = dict(step=4, line=1, name='实现', role='ENGINEER', task='t')
    end = dict(step=9, line=2, name='收尾', role='ENGINEER', task='t')
    other = dict(step=5, line=3, name='验收', role='QA_ENGINEER', task='t')
    d = wc._Control(base).decide(impl)
    check(d['role'] == 'ENGINEER_SENIOR' and d['model'] == 'cli:fake/node'
          and d['override']['card_from'] == 'node', '节点 > 角色')
    d = wc._Control(base).decide(end)
    check(d['role'] == 'ENGINEER_LITE' and d['model'] == 'cli:fake/role'
          and d['override']['card_from'] == 'role', '别的同角色节点按角色')
    d = wc._Control(base).decide(other)
    check(d.get('role') is None and d.get('model') is None and d['override']['card_from'] == 'flow',
          '没覆盖的节点用流程原值')
    # 分配清单单项（只管模型，按本步实际用的卡绑定）
    item = dict(record='assignment', index=1, key='a', agent='ENGINEER_SENIOR')
    rows = [dict(key='a', agent='ENGINEER_SENIOR', model='cli:fake/item')]
    cfg = dict(base, item_controls={'assignment': dict(step=3, rows=rows)})
    d = wc._Control(cfg).decide(dict(impl, item=item))
    check(d['model'] == 'cli:fake/item' and d['override']['model_from'] == 'item', '单项 > 节点')
    go = dict(cfg, go={'4': dict(model='cli:fake/go', role='ENGINEER')})
    d = wc._Control(go).decide(dict(impl, item=item))
    check(d['model'] == 'cli:fake/go' and d['role'] == 'ENGINEER'
          and d['override']['card_from'] == 'execute' and d['override']['model_from'] == 'execute', 'execute > 单项')
    # 老控制文件没有 override_by：节点名先、角色名后
    legacy = {k: v for k, v in base.items() if k != 'override_by'}
    d = wc._Control(legacy).decide(impl)
    check(d['role'] == 'ENGINEER_SENIOR', '没有归类的老控制文件：节点名先匹配')
    # 真跑一遍：execute 指定的卡压过按节点覆盖
    c = client(REPLIES)
    s = wc.start(demo(tmp, 'prio'), client=c, roles={'实现': 'ENGINEER_SENIOR'})
    run = s['run']
    s = wc.execute(run, wait=True, client=c)                       # 计划
    check(s['pending']['name'] == '实现' and s['pending']['card'] == 'ENGINEER_SENIOR'
          and s['pending']['override']['card_from'] == 'node', '停在「实现」：待执行步骤显示要用的卡和来源')
    s = wc.execute(run, role='ENGINEER_LITE', wait=True, client=c)
    st = s['steps'][1]
    check(st['role'] == 'ENGINEER_LITE' and st['override']['card_from'] == 'execute', '当次 execute 指定的卡优先')


def test_unknown_node(tmp):
    """键既不是卡名也不是节点名：报错并列出可用节点；拿不到清单时只警告。"""
    d = demo(tmp, 'unknown')
    s = wc.start(d, client=client([]))
    msg = raises(lambda: wc.configure(s['run'], roles={'不存在': 'QA_SENIOR'}), '不存在')
    check('可用节点：计划、实现、验收、收尾' in msg, f'报错列出可用节点（{msg}）')
    raises(lambda: wc.configure(s['run'], models={'没有': HAIKU}), '可用节点')
    raises(lambda: wc.configure(s['run'], roles={'验收': '乱写 卡'}), '角色卡名无效')
    raises(lambda: wc.configure(s['run'], models={'验收': '乱写'}), '模型名无效')
    raises(lambda: wc.configure(s['run'], roles={'': 'QA_SENIOR'}), '键无效')
    check(wc.status(s['run'])['roles'] == {}, '报错时配置不变')
    before = set((d / 'runs').glob('*.json'))
    raises(lambda: wc.start(d, client=client([]), roles={'不存在': 'QA_SENIOR'}), '可用节点')
    check(set((d / 'runs').glob('*.json')) == before, 'start 键写错：不留半截运行记录')
    by, warnings = wc._check_maps(None, {'验收': 'QA_SENIOR', 'ENGINEER': 'ENGINEER_LITE'})
    check(by['roles'] == {'验收': 'node', 'ENGINEER': 'role'} and len(warnings) == 1 and '验收' in warnings[0],
          '拿不到节点清单：不报错，按节点处理并警告')


def test_configure_midway(tmp):
    """运行中 configure：只影响还没跑的节点，history 记下改动。"""
    c = client(REPLIES)
    s = wc.start(demo(tmp, 'midway'), client=c)
    run = s['run']
    for _ in range(2):                                             # 计划、第一次实现
        s = wc.execute(run, wait=True, client=c)
    check(s['pending']['name'] == '验收', '跑完第一次「实现」，停在「验收」')
    s = wc.configure(run, roles={'实现': 'ENGINEER_SENIOR'}, models={'实现': HAIKU})
    check(s['overrides'] and all(o['by'] == 'node' for o in s['overrides']), 'configure 返回的状态标明按节点')
    s = wc.resume(run, wait=True, client=c)
    impl = [x for x in tasks(s) if x['name'] == '实现']
    check(s['status'] == 'done' and impl[0]['role'] == 'ENGINEER' and impl[1]['role'] == 'ENGINEER_SENIOR'
          and impl[1]['model'] == HAIKU, '已经跑过的第一次「实现」不变，第二次换了卡和模型')
    check(tasks(s)[-1]['role'] == 'ENGINEER', '同角色的「收尾」不受影响')
    cfg = wc._load(wc._side(ROOT / run, '.ctl'))
    h = next(x for x in cfg['history'] if x['op'] == 'configure')
    check(h['roles'] == {'实现': 'ENGINEER_SENIOR'} and h['override_by']['roles'] == {'实现': 'node'}
          and h['changed']['roles'] == {'from': {}, 'to': {'实现': 'ENGINEER_SENIOR'}},
          'history 记下改动（改前改后、按节点）')


def test_name_conflict(tmp):
    """节点名和角色名同名：按节点处理（只换叫这个名字的节点），给警告。"""
    flow = FLOW.replace('收尾\n', 'QA_ENGINEER\n')               # 一个叫 QA_ENGINEER 的节点，角色是 ENGINEER
    c = client(REPLIES)
    d = demo(tmp, 'conflict', flow)
    s = wc.start(d, client=c)
    s = wc.configure(s['run'], roles={'QA_ENGINEER': 'QA_SENIOR'})
    check(len(s.get('warnings', [])) == 1 and '同名' in s['warnings'][0], f'configure 给同名警告（{s.get("warnings")}）')
    check(s['overrides'] == [{'kind': 'roles', 'key': 'QA_ENGINEER', 'value': 'QA_SENIOR', 'by': 'node'}], '归为按节点')
    s = wc.resume(s['run'], wait=True, client=c)
    steps = tasks(s)
    check([x['role'] for x in steps if x['name'] == '验收'] == ['QA_ENGINEER', 'QA_ENGINEER'],
          '角色是 QA_ENGINEER 的「验收」不换')
    check(steps[-1]['name'] == 'QA_ENGINEER' and steps[-1]['role'] == 'QA_SENIOR'
          and steps[-1]['default_role'] == 'ENGINEER', '叫 QA_ENGINEER 的节点换了')
    s = wc.start(d, client=client([]), roles={'QA_ENGINEER': 'QA_SENIOR'})
    check(len(s.get('warnings', [])) == 1, 'start 时也给同名警告')
    cfg = wc._load(wc._side(ROOT / s['run'], '.ctl'))
    check(cfg['history'][0]['warnings'] == s['warnings'] and cfg['history'][0]['roles'] == {'QA_ENGINEER': 'QA_SENIOR'},
          'start 的 history 记下覆盖和警告')


def test_plan_rows(tmp):
    """分配清单视图（plan）：每项显示实际用的卡和来源。"""
    flow = ('计划\n    任务 分配\n    角色 ARCHITECT\n    记录 assignment\n'
            '遍历 t 于 assignment.tasks\n    任务实现\n        任务 t.content\n        角色 t.agent\n        记录 impl\n')
    c = client([{'tasks': [{'agent': 'ENGINEER', 'content': 'a'}, {'agent': 'ENGINEER', 'content': 'b'}]},
                {'v': 1}, {'v': 2}])
    s = wc.start(demo(tmp, 'plan', flow), client=c, roles={'任务实现': 'ENGINEER_SENIOR'})
    s = wc.execute(s['run'], wait=True, client=c)
    p = wc.plan(s['run'])
    check([(r['card'], r['card_from']) for r in p['rows']] == [('ENGINEER_SENIOR', 'node')] * 2,
          'plan 每项：实际卡 ENGINEER_SENIOR，来源按节点')


TESTS = (test_node_only, test_loop_node, test_priority, test_unknown_node, test_configure_midway,
         test_name_conflict, test_plan_rows)


def run():
    (ROOT / 'data/tmp').mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkdtemp(prefix='wfnode-', dir=ROOT / 'data/tmp'))
    try:
        for test in TESTS:
            print(test.__name__)
            test(tmp)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print('按节点换卡 / 换模型：全部通过')


if __name__ == '__main__':
    run()
