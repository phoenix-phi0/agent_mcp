import sys as _sys, pathlib as _pl
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[2]))  # 项目根，run_all 不设 PYTHONPATH
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parent))
"""实验任务流程 v5（workflow_demo/exp_task_v5.wf，入口 run_exp_task_v5.zs）的上下文体积与隔离测试（会议 20261211-163753）。

模型步骤用 ScriptClient 假回复（SizeClient 另记每次完整请求 = system + user 消息的 UTF-8 字节数和节点名），
指令节点（exp_check、check_evidence）在 data/tmp 下的临时实验目录里真跑。

1. 多步回放：做完 1 / 41 / 112 件子任务（每件的原始结果、验收各带几 KB：logs、open_issues、checked、suggestions），
   最后一件都是同一件「目标任务」。断言：
   a. 每个节点的完整请求都不超过 64 KiB（65,536 字节）；
   b. 不变性：目标任务的执行、验收请求在三次回放里字节数完全相同（追加无关历史不改变它们）；
   c. 增长受控：总调度（及整体验收、收尾、写报告）每多一件子任务只多一条精简记录，斜率远小于每件的原始体积，
      且原始结果里的大字段（logs、checked 明细、suggestions）不进任何请求。
   对照：同样的剧本在 v4 上，验收请求随历史变大（v4 把整份 done 给验收）。
2. 功能隔离：同一父任务下 A 验收没过、B 接着做、A 重做：B 的执行和验收看不到 A 的评语；A 重做时 retry 里有失败原因；
   换了父任务的 C 也看不到。执行、验收的参考文本按白名单、稳定在前易变在后。
3. 引用隔离：先做一件顶层任务，再拆父任务甲（子任务 A、B）、父任务乙（子任务 C）——sub 被改写两次；之后调度问人停下，
   人答后从头回放：旧记录（顶层任务没有 parent_name、A / B 的 parent_name 是父任务甲）和内容与入库时一致。
"""
import json
import os
import re
import shutil
import uuid

from dsl.client import ScriptClient
from tools import workflow_ctl as wc
import test_wf_exp_task as v1
import test_wf_exp_task_v3 as v3

ROOT = v1.ROOT
check, st, plan, ledger, REPORT, names, roles = v1.check, v1.st, v1.plan, v1.ledger, v1.REPORT, v1.names, v1.roles
job, finish, ask = v3.job, v3.finish, v3.ask

LIMIT = 65536                 # 会议定的初始硬上限：每个完整请求最多 65,536 字节
STEPS = (1, 41, 112)
TARGET = '目标任务'
TARGET_WHY = '按提纲做目标任务'
OUTLINE = plan([st('写训练脚本', '写代码', ['train.py']), st(TARGET, '写代码', ['train.py'])])
BULK_MARK = '原始明细'          # 只出现在原始结果的大字段里：请求里出现就说明没瘦身


class SizeClient(ScriptClient):
    """ScriptClient，另外记每次请求的节点名和完整请求（system + user 消息）的 UTF-8 字节数。"""

    def __init__(self, replies):
        super().__init__([json.dumps(r, ensure_ascii=False) if isinstance(r, dict) else r for r in replies])
        self.offline = True
        self.sizes = []

    def chat_messages(self, messages, temperature=None, **kw):
        user = next((m['content'] for m in reversed(messages) if m.get('role') == 'user'), '')
        m = re.match(r'本次调用：(.+?)（提交格式', user)
        self.sizes.append({'node': m[1] if m else None,
                           'bytes': len(json.dumps(messages, ensure_ascii=False).encode('utf-8'))})
        return super().chat_messages(messages, temperature=temperature, **kw)


def ctx(prompt):
    """从请求里取出参考文本（一行 JSON）。"""
    line = next(x for x in prompt.splitlines() if x.startswith('参考文本：'))
    return json.loads(line[len('参考文本：'):])


def calls_of(c, node):
    return [(x['prompt'], s['bytes']) for x, s in zip(c.calls, c.sizes) if s['node'] == node]


def raw_done(what, i=0):
    """工程师交的原始结果：摘要短，logs / open_issues 带几 KB 原始明细。"""
    return {'status': '完成', 'summary': f'做完{what}，输出写好了', 'outputs': [{'path': 'train.py'}],
            'logs': [f'logs/{BULK_MARK}_{i:03d}_{k:02d}_' + 'x' * 60 + '.log' for k in range(24)],
            'open_issues': [f'{BULK_MARK}：第 {k} 条观察，' + '训练损失曲线前半段抖动较大' * 6 for k in range(5)]}


def raw_acc(decide='通过', task=None, grade='高'):
    """验收员交的原始结果：checked 逐条明细和 suggestions 带几 KB。依据指向真实文件（check_evidence 会抽查）。"""
    r = {'decide': decide, 'summary': f'验收：{decide}', '把握': grade,
         'checked': [{'item': f'{BULK_MARK}第 {k} 条：' + '输出文件存在且内容与结果描述一致' * 4,
                      'result': '满足' if decide == '通过' else ('不满足' if k == 0 else '满足'),
                      '依据': [{'出处': 'README.md:1', '原文': '# 测试用实验目录'}], '把握': grade} for k in range(8)],
         'suggestions': [f'{BULK_MARK}建议 {k}：' + '日志里可以多记一些中间指标' * 5 for k in range(4)]}
    if task:
        r['task'] = task
    return r


def one(name, i, why='接着做'):
    """一件要验收的子任务：调度派活 → 工程师交结果 → 验收通过。"""
    return [job(st(name, '写代码', ['train.py']), verify='是', why=why), raw_done(name, i), raw_acc()]


def script(n):
    """n 件子任务：前 n-1 件无关历史，最后一件是目标任务；之后完成、整体验收、收尾、报告。"""
    replies = [OUTLINE]
    for i in range(n - 1):
        replies += one(f'无关任务{i:03d}', i)
    replies += one(TARGET, 999, why=TARGET_WHY)
    return replies + [finish(), raw_acc(), ledger(), REPORT]


def start(demo, c, entry='run_exp_task_v5.zs'):
    return wc.start(demo, entry=entry, mode='auto', wait=True, client=c,
                    vars={'content': '测试需求：验证新模型', 'exp_dir': v1.EXP, 'exp_root': str(demo / 'work')})


def replay(tmp, n, entry='run_exp_task_v5.zs'):
    demo, d = v1.setup(tmp)
    c = SizeClient(script(n))
    s = v3.go(start(demo, c, entry), c)
    check(s['status'] == 'done' and names(s).count('执行') == n,
          f'[{entry} n={n}] 跑完 {n} 件子任务（{s["status"]} {s.get("error")} 调用 {len(c.calls)} 次）')
    return c


def sizes_test(tmp):
    raw = len(json.dumps(raw_done('无关任务000') , ensure_ascii=False).encode()) + len(json.dumps(raw_acc(), ensure_ascii=False).encode())
    check(raw >= 4000, f'每件子任务的原始结果 + 验收约 {raw} 字节（几 KB）')
    res, prompts = {}, {}
    for n in STEPS:
        c = replay(tmp / f'n{n}', n)
        nodes = {}
        for s in c.sizes:
            nodes.setdefault(s['node'], []).append(s['bytes'])
        top = max(c.sizes, key=lambda s: s['bytes'])
        check(top['bytes'] <= LIMIT, f'n={n}：最大的请求是「{top["node"]}」{top["bytes"]} 字节，不超过 {LIMIT}')
        seen = [(s['node'], set(re.findall(BULK_MARK + r'_(\d{3})_', x['prompt']))) for x, s in zip(c.calls, c.sizes)]
        check(all(not m for node, m in seen if node != '验收')
              and all(m == {'999' if ctx(x['prompt'])['step']['name'] == TARGET else
                            ctx(x['prompt'])['step']['name'][-3:]}
                      for (node, m), x in zip(seen, c.calls) if node == '验收')
              and all(BULK_MARK + '第' not in x['prompt'] and BULK_MARK + '建议' not in x['prompt'] for x in c.calls),
              f'n={n}：原始大字段不进历史——验收只看得到本件结果的 logs，别的节点一条都没有；验收的 checked / suggestions 明细不进任何请求')
        ex, ac, dp = calls_of(c, '执行')[-1], calls_of(c, '验收')[-1], calls_of(c, '调度')
        check(ctx(ex[0])['step']['name'] == TARGET and ctx(ac[0])['step']['name'] == TARGET, f'n={n}：最后一件是目标任务')
        done = ctx(dp[-1][0])['done']
        check(len(done) == n and done[-1]['name'] == TARGET and done[-1]['state'] == '通过',
              f'n={n}：最后一次调度看得到 {n} 条精简记录')
        prompts[n] = (ex[0], ac[0])
        res[n] = dict(exec=ex[1], accept=ac[1], disp=dp[-1][1], disp_first=dp[0][1],
                      **{k: nodes[k][-1] for k in ('整体验收', '收尾', '写报告')})
        print(f'    n={n}: ' + ' '.join(f'{k}={v}' for k, v in res[n].items()))
    a, b, z = (res[n] for n in STEPS)
    check(a['exec'] == b['exec'] == z['exec'],
          f'不变性：目标任务的执行请求在 1 / 41 / 112 件历史后字节数相同（{a["exec"]} {b["exec"]} {z["exec"]}）')
    check(a['accept'] == b['accept'] == z['accept'],
          f'不变性：目标任务的验收请求字节数相同（{a["accept"]} {b["accept"]} {z["accept"]}）')
    check(prompts[STEPS[0]] == prompts[STEPS[1]] == prompts[STEPS[2]], '不变性：执行、验收的请求原文也逐字相同（不只是碰巧一样长）')
    check(a['disp_first'] == b['disp_first'] == z['disp_first'], '第一次调度（还没有历史）的请求三次一样大')
    span = STEPS[2] - STEPS[1]
    for k in ('disp', '整体验收', '收尾', '写报告'):
        slope = (z[k] - b[k]) / span
        check(0 < slope <= 600 and slope * 5 < raw,
              f'增长受控：{k} 每多一件子任务多 {slope:.0f} 字节（一条精简记录；原始结果 {raw} 字节不进请求）')
        early = (b[k] - a[k]) / (STEPS[1] - STEPS[0])
        check(abs(slope - early) < 20,
              f'增长是线性的（每条记录一样大，前后斜率 {early:.0f} / {slope:.0f}），没有越积越快：{k}')

    # 对照：同样的剧本在 v4 上，验收拿整份 done，追加无关历史后请求变大（v5 修的就是这个）
    c1, c6 = replay(tmp / 'v4_1', 1, 'run_exp_task_v4.zs'), replay(tmp / 'v4_6', 6, 'run_exp_task_v4.zs')
    a1, a6 = calls_of(c1, '验收')[-1][1], calls_of(c6, '验收')[-1][1]
    check(a6 - a1 > 5 * 400, f'对照：v4 的验收请求随历史变大（1 件 {a1}，6 件 {a6} 字节），测试能看出没瘦身的流程')


def isolation_test(tmp):
    demo, d = v1.setup(tmp / 'iso')
    pa, pb = st('父任务甲', '写代码', ['train.py']), st('父任务乙', '汇总', ['results.json'])
    note = '评语A：train.py 要打印训练损失'
    c = SizeClient([OUTLINE,
                    job(st('顶层任务', '写代码', ['train.py'])), raw_done('顶层任务'),
                    dict(job(pa), complexity='复杂'),
                    job(st('子任务A', '写代码', ['train.py']), verify='是'), raw_done('子任务A', 1), raw_acc('需修改', task=note),
                    job(st('子任务B', '写代码', ['train.py']), verify='是'), raw_done('子任务B', 2), raw_acc(),
                    job(st('子任务A', '写代码', ['train.py']), verify='是', why='A 改了再做'), raw_done('子任务A重做', 3), raw_acc(),
                    finish('父任务甲做完了'), raw_acc(),
                    dict(job(pb), complexity='复杂'),
                    job(st('子任务C', '汇总', ['results.json'])), raw_done('子任务C', 4),
                    finish('父任务乙做完了'), raw_acc(),
                    ask('要不要再加一个种子？'),
                    finish(), raw_acc(), ledger(), REPORT])
    s = v3.go(start(demo, c), c)
    pd = s.get('pending', {})
    check(s['status'] == 'waiting' and pd.get('name') == '问人', f'跑到调度问人停下（{pd.get("name")} {s.get("error")} {names(s)}）')
    ns = names(s)
    check(ns.count('二级调度') == 6 and ns.count('子目标验收') == 2 and ns.count('执行') == 5,
          f'两个父任务：甲拆 A、B、A 重做，乙拆 C（{ns}）')

    ex = calls_of(c, '执行')
    ac = calls_of(c, '验收')
    exa1, exb, exa2, exc = (ctx(p) for p, _ in ex[1:5])
    acb = ctx(ac[1][0])
    check([e['step']['name'] for e in (exa1, exb, exa2, exc)] == ['子任务A', '子任务B', '子任务A', '子任务C'], '执行的顺序 A、B、A、C')
    check(exa1['retry'] == [], 'A 第一次做：retry 是空的')
    check('评语A' not in ex[2][0] and 'retry' in exb and exb['retry'] == [],
          '功能隔离：同父任务的 B 的执行请求里看不到 A 的验收评语')
    check('评语A' not in ac[1][0] and acb['step']['name'] == '子任务B', '功能隔离：B 的验收请求里也看不到 A 的评语')
    r = exa2['retry']
    check(len(r) == 1 and r[0]['name'] == '子任务A' and r[0]['review']['decide'] == '需修改' and r[0]['review']['task'] == note,
          f'A 重做时 retry 里拿得到上次没过的原因（{r}）')
    check('评语A' not in ex[4][0] and exc['retry'] == [], 'A 重做过了就清掉：换了父任务的 C 也看不到')
    check(all(list(ctx(p)) == ['plan_id', 'prereg', 'rulings', 'step', 'why', 'spend', 'retry'] for p, _ in ex),
          '每次执行的参考文本都只有 plan_id、prereg、rulings、step、why、spend、retry（稳定在前、易变在后）')
    check(all(list(ctx(p)) == ['prereg', 'rulings', 'step', 'result', 'check'] for p, _ in ac),
          '每次验收的参考文本都只有 prereg、rulings、step、result、check，不拿 done')
    check(ctx(ex[0][0])['why'] == '接着做' and '"next"' not in ex[0][0], '执行拿 why=nx.why，不再传整份 next')
    sub = calls_of(c, '二级调度')
    sd = [ctx(p)['done'] for p, _ in sub]
    check([len(x) for x in sd] == [0, 1, 2, 3, 0, 1] and all(e['parent_name'] == '父任务甲' for e in sd[3]),
          f'二级调度只看本父任务下的子任务记录（换父任务清空）：{[len(x) for x in sd]}')
    check(list(ctx(sub[0][0])) == ['plan', 'prereg', 'rulings', 'done', 'parent', 'why', 'parent_feedback'],
          '二级调度的参考文本稳定在前（plan、prereg、rulings、done）、易变在后')
    check(list(ctx(calls_of(c, '调度')[0][0])) == ['plan', 'prereg', 'rulings', 'done', 'holdouts', 'feedback'],
          '总调度的参考文本稳定在前（plan、prereg、rulings、done）、易变在后（holdouts、feedback）')

    # 引用隔离：sub 改写过两次（拆甲、拆乙），之后从头回放，旧记录不变
    disp = calls_of(c, '调度')
    first = ctx(disp[1][0])['done']                    # 做完顶层任务之后
    after_a = ctx(disp[2][0])['done']                  # 父任务甲做完之后
    now = ctx(disp[-1][0])['done']                     # 父任务乙做完之后（sub 已改写两次）
    check(first[0]['name'] == '顶层任务' and 'parent_name' not in first[0] and 'parent' not in first[0],
          '顶层任务的记录没有 parent_name，也没有 parent 引用')
    kids = [e for e in after_a if e.get('parent_name') == '父任务甲']
    check([e['name'] for e in kids] == ['子任务A', '子任务B', '子任务A'] and [e['state'] for e in kids] == ['没过', '通过', '通过'],
          f'父任务甲的子任务记录：标量 parent_name，state 通过 / 没过（{[(e["name"], e["state"]) for e in kids]}）')
    check(all(set(e) <= {'name', 'type', 'parent_name', 'state', 'result', 'check', 'review'} for e in kids)
          and kids[0]['review'] == {'decide': '需修改', 'summary': '验收：需修改', 'task': note}
          and set(kids[0]['result']) == {'status', 'summary', 'outputs'} and set(kids[0]['check']) == {'problems'},
          '精简快照：没有 step、bad、sub；result / check / review 只留投影字段')
    check(now[:len(after_a)] == after_a and after_a[0] == first[0],
          '入库后改写 sub（拆父任务乙）：旧记录的 parent_name 和内容都没变')
    check([e['state'] for e in now if e['name'] in ('父任务甲', '父任务乙')] == ['拆分', '完成', '拆分', '完成'],
          '拆分、子目标完成也是精简条目（state 拆分 / 完成）')
    n_before = len(c.calls)
    s = v3.submit(s, v1.done('人定：不加种子'), c)
    check(s['status'] == 'done', f'人答了，从头回放后接着做完（{s["status"]} {s.get("error")}）')
    again = ctx(calls_of(c, '调度')[-1][0])['done']
    check(len(c.calls) == n_before + 4 and again[:len(now)] == now,
          '回放后的调度看到的旧记录和停下前完全一样（回放不重跑已做的节点，sub 改写不影响旧记录）')


def overcost_test(tmp):
    """提交运行的精简记录：超费时 overcost 是 over.0 的原因字符串，没超费时不写 overcost；两种都不存整个 over 列表。"""
    import copy
    import test_wf_exp_task_v4 as v4

    def spend_run(key, over):
        state = v4.use_table(tmp / key)               # 设 CMD_TABLE / CMD_HOME，run() 收尾时还原
        demo, d = v4.setup(tmp / key)
        step = v4.spend_step()
        if over:                                      # 同 v4 剧本 g：6 元/时 × 已运行 2 时 = 12 元，超过 max_hours=1 的额度
            priced = dict(copy.deepcopy(v4.SPEC), resources={'price_cny_per_hour': 6.0})
            (d / 'jobs' / v4.JOB / 'job_spec.json').write_text(json.dumps(priced, ensure_ascii=False), encoding='utf-8')
            run = state / 'stub_remote' / 'runs' / f'stub-{v4.JOB}-1'
            (run / 'outputs').mkdir(parents=True)
            (run / 'run.json').write_text(json.dumps({'job': v4.JOB, 'attempt': 1, 'phase': 'RUNNING', 'instance_alive': True,
                                                      'self_stop': False}), encoding='utf-8')
            (run / 'outputs' / 'metrics.json').write_text(v4.METRICS, encoding='utf-8')
            (state / 'stub_remote' / 'control.json').write_text(json.dumps({'elapsed_seconds': 7200}), encoding='utf-8')
            step['job_spec'] = copy.deepcopy(priced)
        else:
            v4.remote_done(state)
        c = SizeClient([v4.OUTLINE] + v4.freeze() + [job(step), finish(), v1.acc(),
                                                     ledger(status='中止' if over else '完成'), REPORT])
        s = v3.go(start(demo, c), c)
        s = v3.submit(s, v4.AGREE, c)
        ns = names(s)
        check(s['status'] == 'done' and ('超费停机' in ns) == over, f'[{key}] 花钱提交跑完（超费停机={over}）（{s.get("error")} {ns}）')
        rec = [e for e in ctx(calls_of(c, '调度')[-1][0])['done'] if e['name'] == step['name']]
        check(len(rec) == 1, f'[{key}] 调度的 done 里有这件提交运行的记录')
        return rec[0], calls_of(c, '调度')[-1][0]

    normal, _ = spend_run('oc_normal', False)
    check('overcost' not in normal or not isinstance(normal['overcost'], (list, dict)),
          f'正常提交：done 记录不写 overcost（或只是标量），不存 over 列表（{normal.get("overcost")!r}）')
    check(normal['ledger']['状态'] == '成功' and normal['overstop'] == [],
          '正常提交：账本等其余字段照旧')
    rec, disp = spend_run('oc_over', True)
    oc = rec.get('overcost')
    check(isinstance(oc, str) and oc.startswith('超费停机') and 'COST_LIMIT_EXCEEDED' in oc and '已调exprun_stop强制关机' in oc,
          f'超费提交：overcost 是 over.0 的原因字符串（{oc!r}）')
    check(not any(isinstance(v, list) and v and isinstance(v[0], str) and v[0].startswith('超费停机') for v in rec.values()),
          '超费提交：记录里没有整个 over 列表')
    check('超费停机' in disp and 'COST_LIMIT_EXCEEDED' in disp, '超费提交：调度请求里读得到超费原因')


def run():
    (ROOT / 'data/tmp').mkdir(parents=True, exist_ok=True)
    tmp = ROOT / 'data/tmp' / f'wf_exp5ctx_{uuid.uuid4().hex[:6]}'
    tmp.mkdir(parents=True)
    old_env = {k: os.environ.get(k) for k in ('CMD_HOME', 'CMD_TABLE')}
    os.environ['CMD_HOME'] = str(tmp / 'cmd_home')        # 指令的审计日志写进临时目录，不进 data/tmp/cmd
    try:
        overcost_test(tmp)
        os.environ['CMD_HOME'] = str(tmp / 'cmd_home')
        if old_env['CMD_TABLE'] is None:                  # overcost_test 换过指令表，后面的测试用回原表
            os.environ.pop('CMD_TABLE', None)
        else:
            os.environ['CMD_TABLE'] = old_env['CMD_TABLE']
        isolation_test(tmp)
        sizes_test(tmp)
        print('wf exp_task v5 ctx passed')
    finally:
        for k, v in old_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == '__main__':
    run()
