import sys as _sys, pathlib as _pl
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[2]))  # 项目根，run_all 不设 PYTHONPATH
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parent))
"""改代码验收流程（workflow_demo/code_accept.wf）：在临时仓库上真跑指令节点（开工作树、记起点、我的改动、
在工作树里跑测试、HEAD 副本里跑基线、对照失败、抽查依据、暂存），模型步骤用假回复；
假回复「交上来」时顺手改工作树里的文件，模拟工程师干活。核对步骤顺序、角色、跳转、停下的位置，
以及指令节点不消耗模型回复。"""
import json
import os
import shutil
import subprocess
import uuid
from pathlib import Path

from dsl.client import ScriptClient
from tools import cmd as cmdmod
from tools import workflow_ctl as wc
from wf_fixtures import impl

ROOT = Path(__file__).resolve().parents[2]
TEST = 'tests/tools/test_v.py'


def check(cond, msg):
    if not cond:
        raise AssertionError(msg)
    print('  ✓', msg)


def git(repo, *a):
    return subprocess.run(['git', '-C', str(repo), '-c', 'user.name=t', '-c', 'user.email=t@t', *a],
                          capture_output=True, text=True, check=True).stdout


class Client(ScriptClient):
    """第 i 次回复之前先跑 effects[i]（模拟工程师在工作树里改文件）。"""

    def __init__(self, replies, effects):
        super().__init__(replies)
        self.effects = effects
        self.offline = True

    def chat_messages(self, messages, temperature=None, **kw):
        fn = self.effects.get(self._i)
        if fn:
            fn()
        return super().chat_messages(messages, temperature=temperature, **kw)


def accept(decide, grip='高', ev=None, task=None):
    ev = ev if ev is not None else [{'出处': 'v.txt:1', '原文': '1 改过'}]
    r = {'decide': decide, 'summary': f'验收：{decide}', '把握': grip,
         'checked': [{'item': '改对了 v.txt', 'result': '满足' if decide == '通过' else '不满足', '依据': ev, '把握': grip}]}
    if task:
        r['task'] = task
    return r


def setup(tmp):
    repo = tmp / 'repo'
    (repo / 'tests/tools').mkdir(parents=True)
    (repo / TEST).write_text('import pathlib\nassert pathlib.Path("v.txt").read_text().startswith("1")\nprint("ok")\n',
                             encoding='utf-8')
    (repo / 'v.txt').write_text('1\n', encoding='utf-8')
    git(repo, 'init', '-q', '-b', 'main')
    git(repo, 'add', '.')
    git(repo, 'commit', '-q', '-m', 'init')
    demo = tmp / 'workflow_demo'
    shutil.copytree(ROOT / 'workflow_demo', demo, ignore=shutil.ignore_patterns('runs', 'work', '*.bak-*', '__pycache__'))
    (demo / 'work').mkdir()
    return repo, demo


def start(demo, repo, client, wt='wt1', **extra):
    return wc.start(demo, entry='run_code_accept.zs', mode='auto', wait=True, client=client,
                    vars={'task': '把 v.txt 改成「1 改过」', 'repo': str(repo), 'allow': '["v.txt"]', 'test': TEST,
                          'checklist': '1 v.txt 第一行是「1 改过」', 'wt': wt, 'wt_root': str(demo / 'work'),
                          'engineer': 'ENGINEER', 'brief': '关', **extra})
    # 入口默认 brief=开；老场景按「不跑任务书」写死了步骤顺序，这里显式传 关。默认值本身由场景 4c 核对


def add_lib(repo):
    """仓库里再提交一个带函数的 .py（任务书要有 .py 文件才有事实可写）。"""
    (repo / 'lib.py').write_text('def login(user, pw):\n    """Check the password and return a token."""\n'
                                 '    if not pw:\n        raise ValueError("empty password")\n    return "tok"\n',
                                 encoding='utf-8')
    git(repo, 'add', '.')
    git(repo, 'commit', '-q', '-m', 'lib')


def trace(s):
    p = Path(s['run'])
    return json.loads(p.read_text(encoding='utf-8'))


def run():
    tmp = ROOT / 'data/tmp' / f'wf_code_accept_{uuid.uuid4().hex[:6]}'
    tmp.mkdir(parents=True)
    # 指令节点会往 CMD_HOME 写审计和日志：指到临时目录，结束后恢复，不在仓库里留 data/tmp/cmd
    old_env = {k: os.environ.get(k) for k in ('CMD_HOME', 'CMD_TABLE')}
    os.environ['CMD_HOME'] = str(tmp / 'cmd_home')
    try:
        # 1. 先越界（多建了 x.txt）→ 范围返工 → 测试过 → 验收把握低 → 升档重判通过 → 暂存 → 停在人确认
        repo, demo = setup(tmp / 'a')
        wt = demo / 'work/wt1'
        effects = {0: lambda: ((wt / 'v.txt').write_text('1 改过\n', encoding='utf-8'),
                               (wt / 'x.txt').write_text('越界\n', encoding='utf-8')),
                   1: lambda: (wt / 'x.txt').unlink()}
        c = Client([impl('改 v.txt'), impl('删掉 x.txt'), accept('通过', '低'), accept('通过', '高')], effects)
        s = start(demo, repo, c)
        pd = s.get('pending', {})
        check(s['status'] == 'waiting' and pd.get('name') == '暂存' and pd.get('phase') == 'after' and pd.get('reason') == 'node'
              and pd.get('result', {}).get('状态') == '成功',
              f'暂存节点写了「确认 之后」：跑完停下等人确认，带着暂存结果（{s["status"]} {pd.get("name")} {pd.get("phase")} {s.get("error")}）')
        names = [x['name'] for x in s['steps']]
        check(names == ['开工作树', '记起点', '改代码', '我的改动', '范围返工', '我的改动', '跑测试', '基线测试', '对照失败',
                        '验收', '升档验收', '抽查依据', '暂存'], f'步骤顺序：{names}')
        roles = [x['role'] for x in s['steps']]
        check(roles[:3] == ['ROBOT', 'ROBOT', 'ENGINEER'] and roles[9:11] == ['ACCEPTOR', 'ACCEPTOR_SENIOR']
              and roles[4] == 'ENGINEER' and roles[-1] == 'ROBOT', f'角色：{roles}')
        check(len(c.calls) == 4, f'只有 4 次模型调用（工程师 2 次、验收 2 次），指令节点不消耗回复（实际 {len(c.calls)}）')
        t = trace(s)
        jumps = [(e['target'], e['count']) for e in t['events'] if e['type'] == 'jump']
        check(jumps == [('c', 1)], f'越界跳回一次：{jumps}')
        tasks = {e['name']: e for e in t['events'] if e['type'] == 'task' and e.get('status') == 'ok'}
        check('x.txt' in c.calls[1]['prompt'] and 'v.txt' in c.calls[1]['prompt'], '范围返工的任务里写了范围外的文件和允许清单')
        check(tasks['对照失败']['result']['data']['new'] == [] and tasks['跑测试']['result']['状态'] == '成功',
              '测试过，没有新挂')
        check('previous' in c.calls[3]['prompt'] and '"把握": "低"' in c.calls[3]['prompt'], '升档验收看得到上一位的结果')
        check(tasks['抽查依据']['result']['状态'] == '成功', '依据抽查对得上')
        check(git(wt, 'diff', '--cached', '--name-only').split() == ['v.txt'] and git(repo, 'status', '--porcelain') == '',
              '工作树里只暂存了 v.txt；主仓库没被动过')
        s2 = wc.approve(s['run'], attempt=pd['attempt'], client=c)
        s2 = wc.status(s['run']) if s2.get('status') == 'running' else s2
        check(s2['status'] == 'done' and len(c.calls) == 4, f'人确认（approve）后流程结束，不再调模型：{s2["status"]}')

        # 2. 改坏了 → 新挂 → 验收需修改但依据写错行 → 依据重判 → 返工改好 → 验收通过 → 暂存
        repo, demo = setup(tmp / 'b')
        wt = demo / 'work/wt1'
        effects = {0: lambda: (wt / 'v.txt').write_text('2\n', encoding='utf-8'),
                   3: lambda: (wt / 'v.txt').write_text('1 改过\n', encoding='utf-8')}
        bad_ev = [{'出处': 'v.txt:9', '原文': '2'}]
        good_ev = [{'出处': 'v.txt:1', '原文': '2'}]
        c = Client([impl('改 v.txt'), accept('需修改', ev=bad_ev, task='v.txt 要以 1 开头'),
                    accept('需修改', ev=good_ev, task='v.txt 要以 1 开头'), impl('改回'), accept('通过')], effects)
        s = start(demo, repo, c)
        names = [x['name'] for x in s['steps']]
        check(s['status'] == 'waiting' and s['pending']['name'] == '暂存' and s['pending']['phase'] == 'after',
              f'最后停在暂存之后等人确认：{s.get("error")}')
        check(names == ['开工作树', '记起点', '改代码', '我的改动', '跑测试', '基线测试', '对照失败', '验收', '抽查依据', '依据重判',
                        '返工', '我的改动', '跑测试', '基线测试', '对照失败', '验收', '抽查依据', '暂存'], f'步骤顺序：{names}')
        t = trace(s)
        oks = [e for e in t['events'] if e['type'] == 'task' and e.get('status') == 'ok']
        f1 = next(e for e in oks if e['name'] == '对照失败')
        check(f1['result']['data']['new'] == [TEST], f'第一轮：测试新挂，按测试路径记：{f1["result"]["data"]}')
        check(TEST in c.calls[1]['prompt'] and '"new"' in c.calls[1]['prompt'], '验收员看得到对照失败的新挂')
        ev = next(e for e in oks if e['name'] == '抽查依据')
        check(ev['result']['状态'] == '失败' and 'evidence' in c.calls[2]['prompt'], '依据写错行：抽查失败，交高档重判，看得到哪条对不上')
        check(c.calls[3]['prompt'].startswith('任务：v.txt 要以 1 开头') or 'v.txt 要以 1 开头' in c.calls[3]['prompt'],
              '返工拿到验收的 task')
        check([(e['target'], e['count']) for e in t['events'] if e['type'] == 'jump'] == [('c', 1)] and len(c.calls) == 5,
              '返工跳回一次，5 次模型调用')

        # 3. 两位验收员都把握低：停下交给人判
        repo, demo = setup(tmp / 'c')
        wt = demo / 'work/wt1'
        c = Client([impl('改 v.txt'), accept('通过', '低'), accept('通过', '低')],
                   {0: lambda: (wt / 'v.txt').write_text('1 改过\n', encoding='utf-8')})
        s = start(demo, repo, c)
        check(s['status'] == 'waiting' and s['pending']['name'] == '人判验收' and s['pending']['card'] == 'HUMAN'
              and len(c.calls) == 3, f'都拿不准：停在人判验收，不往下暂存（{s.get("pending", {}).get("name")}）')
        check(git(wt, 'diff', '--cached', '--name-only') == '', '还没暂存')

        # 4. brief=开：改代码之前多一个「生成任务书」指令节点；第一次改代码带任务书，返工不带
        BRIEF = '## 任务书（由 build_task_prompt 生成）'
        task = '把 v.txt 改成「1 改过」，再改 lib.py 里的 login'
        repo, demo = setup(tmp / 'd')
        add_lib(repo)
        wt = demo / 'work/wt1'
        effects = {0: lambda: (wt / 'v.txt').write_text('1 改过\n', encoding='utf-8')}
        c = Client([impl('改 v.txt'), accept('需修改', task='v.txt 要保留第一行'), impl('再改'), accept('通过')], effects)
        s = start(demo, repo, c, brief='开', task=task, allow='["v.txt","lib.py"]')
        names = [x['name'] for x in s['steps']]
        check(s['status'] == 'waiting' and s['pending']['name'] == '暂存', f'brief=开 也走到暂存等人确认：{s["status"]} {s.get("error")}')
        check(names == ['开工作树', '记起点', '生成任务书', '改代码', '我的改动', '跑测试', '基线测试', '对照失败', '验收', '抽查依据',
                        '返工', '我的改动', '跑测试', '基线测试', '对照失败', '验收', '抽查依据', '暂存'],
              f'步骤顺序里多了「生成任务书」且在「改代码」之前：{names}')
        check([x['role'] for x in s['steps']][2] == 'ROBOT' and len(c.calls) == 4,
              f'生成任务书由 ROBOT 跑，不消耗模型回复：4 次调用（实际 {len(c.calls)}）')
        t = trace(s)
        bp = next(e for e in t['events'] if e['type'] == 'task' and e.get('name') == '生成任务书' and e.get('status') == 'ok')
        check(bp['result']['状态'] == '成功' and bp['result']['data']['ready'] is True
              and bp['result']['args']['change_text'] == task and json.loads(bp['result']['args']['files']) == ['v.txt', 'lib.py'],
              f'指令参数里含空格的需求原文整条传进去，没被切碎：{bp["result"]["args"]}')
        p0 = c.calls[0]['prompt']
        check(task in p0 and BRIEF in p0 and '# 任务书' in p0 and '全局资料说明' in p0
              and p0.index(task) < p0.index(BRIEF) < p0.index('# 任务书'),
              '工程师第一次的提示词：原任务文字后面接「## 任务书（由 build_task_prompt 生成）」和任务书全文')
        check(f'\n\n{BRIEF}\n# 任务书' in p0 or f'\n\n{BRIEF}\n' in p0, '任务书标题和正文各自另起一行')
        check(BRIEF not in c.calls[2]['prompt'] and '任务书' not in c.calls[2]['prompt'] and 'v.txt 要保留第一行' in c.calls[2]['prompt'],
              '返工提示词里没有任务书，任务文字是验收给的 task')
        check(sum(BRIEF in x['prompt'] for x in c.calls) == 1, '整个流程只有一次附任务书')
        check([(e['target'], e['count']) for e in t['events'] if e['type'] == 'jump'] == [('c', 1)], '返工照旧跳回 c 一次')
        check(bp['result']['args'].get('lessons') == 'active' and isinstance(bp['result']['data'].get('lessons'), list),
              f'不传 lessons：默认给命令传 active（{bp["result"]["args"].get("lessons")}）')

        # 4b. brief=开、lessons=all：任务书末尾带上经验库条目（真实库里 applies_to 为空的 submit_required_fields 总会命中）；
        #     lessons 是不认识的值：入口降成 off，不会被命令表拒掉
        LESSONS = '## 通用经验（来自经验库，供参考）'
        for val, want in (('all', 'all'), ('bogus', 'off')):
            repo, demo = setup(tmp / f'd_{val}')
            add_lib(repo)
            wt = demo / 'work/wt1'
            c = Client([impl('改 v.txt'), accept('通过')], {0: lambda: (wt / 'v.txt').write_text('1 改过\n', encoding='utf-8')})
            s = start(demo, repo, c, brief='开', lessons=val, task=task, allow='["v.txt","lib.py"]')
            t = trace(s)
            bp = next(e for e in t['events'] if e['type'] == 'task' and e.get('name') == '生成任务书' and e.get('status') == 'ok')
            p0 = c.calls[0]['prompt']
            check(s['status'] == 'waiting' and s['pending']['name'] == '暂存' and bp['result']['状态'] == '成功'
                  and bp['result']['args']['lessons'] == want,
                  f'lessons={val}：给命令传 {want}，走到暂存（{bp["result"]["args"].get("lessons")} {s.get("error")}）')
            if want == 'all':
                check('submit_required_fields' in bp['result']['data']['lessons'] and LESSONS in p0
                      and '### submit_required_fields' in p0 and p0.index(BRIEF) < p0.index(LESSONS),
                      'lessons=all：任务书末尾追加了经验库条目，工程师第一次的提示词里看得到')
            else:
                check(LESSONS not in p0 and 'lessons' not in bp['result']['data'], 'lessons 是不认识的值：按 off，任务书不带经验')

        # 4c. brief、lessons 都不传：入口默认 brief=开、lessons=active——跑生成任务书，只带经验库里 status=active 的条目
        status = {}
        for p in (ROOT / 'workflow_demo/prompts/entries').glob('*.md'):
            meta = json.loads(p.read_text(encoding='utf-8').split('\n', 1)[0])
            status[meta['id']] = meta['status']
        repo, demo = setup(tmp / 'd_default')
        add_lib(repo)
        wt = demo / 'work/wt1'
        c = Client([impl('改 v.txt'), accept('通过')], {0: lambda: (wt / 'v.txt').write_text('1 改过\n', encoding='utf-8')})
        s = wc.start(demo, entry='run_code_accept.zs', mode='auto', wait=True, client=c,
                     vars={'task': task, 'repo': str(repo), 'allow': '["v.txt","lib.py"]', 'test': TEST,
                           'checklist': '1 v.txt 第一行是「1 改过」', 'wt': 'wt1', 'wt_root': str(demo / 'work'),
                           'engineer': 'ENGINEER'})
        names = [x['name'] for x in s['steps']]
        bp = next(e for e in trace(s)['events'] if e['type'] == 'task' and e.get('name') == '生成任务书' and e.get('status') == 'ok')
        used = bp['result']['data']['lessons']
        check(names[2:4] == ['生成任务书', '改代码'] and bp['result']['args']['lessons'] == 'active'
              and s['status'] == 'waiting' and s['pending']['name'] == '暂存',
              f'都不传：默认跑生成任务书、lessons=active，走到暂存（{names[:4]} {bp["result"]["args"].get("lessons")} {s.get("error")}）')
        check(used and all(status.get(i) == 'active' for i in used) and BRIEF in c.calls[0]['prompt'] and LESSONS in c.calls[0]['prompt'],
              f'默认只带生效的经验条目，工程师第一次的提示词里有任务书和经验（{used}）')

        # 5. brief=开 但任务书 ready=false（files 越界）：改代码的提示词不带任务书，流程照常往下走
        repo, demo = setup(tmp / 'e')
        add_lib(repo)
        wt = demo / 'work/wt1'
        c = Client([impl('改 v.txt'), accept('通过')], {0: lambda: (wt / 'v.txt').write_text('1 改过\n', encoding='utf-8')})
        s = start(demo, repo, c, brief='开', allow='["v.txt","/outside/x.py"]')
        names = [x['name'] for x in s['steps']]
        t = trace(s)
        bp = next(e for e in t['events'] if e['type'] == 'task' and e.get('name') == '生成任务书' and e.get('status') == 'ok')
        check(bp['result']['data']['ready'] is False, f'任务书没准备好（files 越界）：{bp["result"]["data"].get("missing")}')
        check(names[2:4] == ['生成任务书', '改代码'] and s['status'] == 'waiting' and s['pending']['name'] == '暂存' and len(c.calls) == 2,
              f'流程照常往下走到暂存：{names} {s.get("status")} {s.get("error")}')
        check('任务书' not in c.calls[0]['prompt'] and '把 v.txt 改成「1 改过」。在 git 工作树' in c.calls[0]['prompt'],
              'ready=false：改代码的提示词不含任务书，任务文字和 brief=关时一样')

        # 5a. brief=开、需求是空白：任务书同样 ready=false，提示词不带任务书
        repo, demo = setup(tmp / 'g')
        add_lib(repo)
        wt = demo / 'work/wt1'
        c = Client([impl('改 v.txt'), accept('通过')], {0: lambda: (wt / 'v.txt').write_text('1 改过\n', encoding='utf-8')})
        s = start(demo, repo, c, brief='开', task='   ', allow='["v.txt","lib.py"]')
        t = trace(s)
        bp = next(e for e in t['events'] if e['type'] == 'task' and e.get('name') == '生成任务书')
        check(bp.get('status') == 'ok' and bp['result']['data']['ready'] is False
              and s['status'] == 'waiting' and s['pending']['name'] == '暂存' and len(c.calls) == 2
              and BRIEF not in c.calls[0]['prompt'],
              f'需求空白：ready=false，不附任务书，流程照常往下走（{s["status"]} {s.get("error")}）')

        # 5c. brief=开 但指令的参数被命令表真的拒掉（需求超过 60000 字）：不报错停住，直接走原版改代码，走完到暂存
        big = '把 v.txt 改成「1 改过」。' + 'x' * 60000
        rej = cmdmod.run_as('workflow', 'build_task_prompt', {'root': str(ROOT), 'files': '["v.txt"]', 'change_text': big})
        check(rej['status'] == 'rejected' and 'change_text' in rej['reason'], f'这条参数命令表真的拒：{rej["status"]} {rej["reason"]}')
        repo, demo = setup(tmp / 'h')
        add_lib(repo)
        wt = demo / 'work/wt1'
        c = Client([impl('改 v.txt'), accept('通过')], {0: lambda: (wt / 'v.txt').write_text('1 改过\n', encoding='utf-8')})
        audit = Path(os.environ['CMD_HOME']) / 'audit.jsonl'
        n_before = audit.read_text(encoding='utf-8').count('"build_task_prompt"') if audit.exists() else 0
        # 启动入口的 vars 每项最多 4000 字，装不下 60001 字的需求：这一次临时放开入口检查，让真的超长需求进到流程里
        old_check = wc._check_vars
        wc._check_vars = lambda v: dict(v or {})
        try:
            s = start(demo, repo, c, brief='开', task=big, allow='["v.txt","lib.py"]')
        finally:
            wc._check_vars = old_check
        names = [x['name'] for x in s['steps']]
        check(s['status'] == 'waiting' and s['pending']['name'] == '暂存' and not s.get('error') and len(c.calls) == 2,
              f'参数被拒：流程没停在生成任务书，走到暂存（{s["status"]} {s.get("pending", {}).get("name")} {s.get("error")}）')
        check('生成任务书' not in names and names[2] == '改代码', f'参数被拒：没有生成任务书这一步，直接改代码：{names}')
        check(BRIEF not in c.calls[0]['prompt'] and '任务书' not in c.calls[0]['prompt'] and big in c.calls[0]['prompt'],
              '参数被拒：首次改代码提示词只有原任务文字，没有任务书')
        n_after = audit.read_text(encoding='utf-8').count('"build_task_prompt"') if audit.exists() else 0
        check(n_after == n_before, '参数被拒：入口先降级，没有去调 build_task_prompt')
        check(git(wt, 'diff', '--cached', '--name-only').split() == ['v.txt'], '参数被拒：改动已暂存')
        cmp_ = next(e for e in trace(s)['events'] if e['type'] == 'task' and e.get('name') == '对照失败' and e.get('status') == 'ok')
        check(cmp_['result']['data']['new'] == [], '参数被拒：对照失败 new 为空')

        # 5d. brief=开 指令跑了但非零退出（命令表换成退出 3 的假命令，输出里还带一行 ready=true 的 JSON）：不附任务书，走到暂存
        table = json.loads((ROOT / 'tools/cmd_table.json').read_text(encoding='utf-8'))
        fake = next(x for x in table['commands'] if x['name'] == 'build_task_prompt')
        fake['steps'] = ["echo '{{\"ok\": true, \"ready\": true, \"prompt\": \"假任务书\"}}'; exit 3"]
        (tmp / 'table_fail.json').write_text(json.dumps(table, ensure_ascii=False), encoding='utf-8')
        os.environ['CMD_TABLE'] = str(tmp / 'table_fail.json')
        try:
            repo, demo = setup(tmp / 'i')
            add_lib(repo)
            wt = demo / 'work/wt1'
            c = Client([impl('改 v.txt'), accept('通过')], {0: lambda: (wt / 'v.txt').write_text('1 改过\n', encoding='utf-8')})
            s = start(demo, repo, c, brief='开', allow='["v.txt","lib.py"]')
        finally:
            if old_env['CMD_TABLE'] is None:
                os.environ.pop('CMD_TABLE', None)
            else:
                os.environ['CMD_TABLE'] = old_env['CMD_TABLE']
        t = trace(s)
        bp = next(e for e in t['events'] if e['type'] == 'task' and e.get('name') == '生成任务书')
        check(bp.get('status') == 'ok' and bp['result']['状态'] == '失败' and bp['result']['exit_code'] == 3
              and bp['result']['data']['ready'] is True,
              f'非零退出：指令结果是失败（输出里带 ready=true 也不算）：{bp["result"]["状态"]} {bp["result"]["exit_code"]}')
        names = [x['name'] for x in s['steps']]
        check(s['status'] == 'waiting' and s['pending']['name'] == '暂存' and not s.get('error') and names[2:4] == ['生成任务书', '改代码']
              and len(c.calls) == 2, f'非零退出：流程照常走到暂存（{s["status"]} {s.get("pending", {}).get("name")} {s.get("error")}）')
        check('任务书' not in c.calls[0]['prompt'] and '把 v.txt 改成「1 改过」。在 git 工作树' in c.calls[0]['prompt'],
              '非零退出：首次改代码提示词无任务书，和 brief=关时一样')
        check(git(wt, 'diff', '--cached', '--name-only').split() == ['v.txt'], '非零退出：改动已暂存')
        cmp_ = next(e for e in t['events'] if e['type'] == 'task' and e.get('name') == '对照失败' and e.get('status') == 'ok')
        check(cmp_['result']['data']['new'] == [], '非零退出：对照失败 new 为空')

        # 5b. brief=关（不传）：没有「生成任务书」步骤，提示词和不加这个功能时一样
        repo, demo = setup(tmp / 'f')
        wt = demo / 'work/wt1'
        c = Client([impl('改 v.txt'), accept('通过')], {0: lambda: (wt / 'v.txt').write_text('1 改过\n', encoding='utf-8')})
        s = start(demo, repo, c, brief='关')
        check('生成任务书' not in [x['name'] for x in s['steps']] and '任务书' not in c.calls[0]['prompt'], 'brief=关：不跑任务书节点')
        # 6. 验收判通过但带 suggestions：不返工，直接暂存；suggestions 在验收结果里原样留着
        repo, demo = setup(tmp / 'j')
        wt = demo / 'work/wt1'
        sug = ['v.txt 没写结尾换行以外的校验']
        c = Client([impl('改 v.txt'), dict(accept('通过'), suggestions=sug)],
                   {0: lambda: (wt / 'v.txt').write_text('1 改过\n', encoding='utf-8')})
        s = start(demo, repo, c)
        names = [x['name'] for x in s['steps']]
        check(s['status'] == 'waiting' and s['pending']['name'] == '暂存' and '返工' not in names and len(c.calls) == 2
              and git(wt, 'diff', '--cached', '--name-only').split() == ['v.txt'],
              f'通过带 suggestions：不返工，直接暂存（{names} {s.get("error")}）')
        acc = next(e for e in trace(s)['events'] if e['type'] == 'task' and e.get('name') == '验收' and e.get('status') == 'ok')
        check(acc['result']['suggestions'] == sug, '验收结果里带着 suggestions')

        # 7. 验收判需裁决：不返工，停在 HUMAN 节点「人裁决」，任务里看得到 question；人交通过后走到暂存
        repo, demo = setup(tmp / 'k')
        wt = demo / 'work/wt1'
        q = '清单第 1 条和任务矛盾：先改 v.txt 还是先改 lib.py？'
        c = Client([impl('改 v.txt'), dict(accept('需裁决'), question=q)],
                   {0: lambda: (wt / 'v.txt').write_text('1 改过\n', encoding='utf-8')})
        s = start(demo, repo, c)
        names = [x['name'] for x in s['steps']]
        pd = s.get('pending', {})
        check(s['status'] == 'waiting' and pd.get('name') == '人裁决' and pd.get('card') == 'HUMAN'
              and '返工' not in names and len(c.calls) == 2 and git(wt, 'diff', '--cached', '--name-only') == '',
              f'需裁决：停在人裁决（HUMAN），不返工，没暂存（{pd.get("name")} {s.get("error")}）')
        human_task = next(e for e in trace(s)['events'] if e.get('name') == '人裁决')
        check(q in json.dumps(human_task, ensure_ascii=False), '人裁决的任务里带着验收员的 question')
        s2 = wc.submit(s['run'], accept('通过'), client=c, wait=True)
        names = [x['name'] for x in s2['steps']]
        check(s2['status'] == 'waiting' and s2['pending']['name'] == '暂存' and '返工' not in names and len(c.calls) == 2
              and git(wt, 'diff', '--cached', '--name-only').split() == ['v.txt'],
              f'人裁决交通过：接着暂存，不调模型（{names} {s2.get("error")}）')

        # 8. 返工后的验收带 previous_task（= 上一轮验收的 task），第一轮验收没有（空列表）；升档验收同样带
        repo, demo = setup(tmp / 'l')
        wt = demo / 'work/wt1'
        t1 = 'v.txt 第一行要保留「1」开头并加上说明'
        c = Client([impl('改 v.txt'), accept('需修改', task=t1), impl('再改'), accept('通过', '低'), accept('通过')],
                   {0: lambda: (wt / 'v.txt').write_text('1 改过\n', encoding='utf-8')})
        s = start(demo, repo, c)
        names = [x['name'] for x in s['steps']]
        check(s['status'] == 'waiting' and s['pending']['name'] == '暂存', f'返工一次后通过，暂存：{names} {s.get("error")}')
        first, second, senior = c.calls[1]['prompt'], c.calls[3]['prompt'], c.calls[4]['prompt']
        key = json.dumps(t1, ensure_ascii=False)
        check('"previous_task": []' in first and key not in first, '第一轮验收：previous_task 是空的')
        check(f'"previous_task": [{key}]' in second, '返工后的验收：previous_task 等于上一轮的 task')
        check(f'"previous_task": [{key}]' in senior, '返工后升档验收：同样带 previous_task')
        check('只核对' in second and '不加新要求' in second, '验收任务里写明有 previous_task 时只核对它和回归')

        # 8b. 返工后两位验收员都低把握给出非需裁决结论：停在「人判验收」，人收到上一轮实际用于返工的 task
        repo, demo = setup(tmp / 'l2')
        wt = demo / 'work/wt1'
        t2 = 'v.txt 第一行要保留「1」开头并写明改了什么'
        c = Client([impl('改 v.txt'), accept('需修改', task=t2), impl('再改'), accept('通过', '低'), accept('通过', '低')],
                   {0: lambda: (wt / 'v.txt').write_text('1 改过\n', encoding='utf-8')})
        s = start(demo, repo, c)
        names = [x['name'] for x in s['steps']]
        pd = s.get('pending', {})
        check(s['status'] == 'waiting' and pd.get('name') == '人判验收' and pd.get('card') == 'HUMAN'
              and names.count('返工') == 1 and names.count('验收') == 2 and names.count('升档验收') == 1
              and len(c.calls) == 5 and git(wt, 'diff', '--cached', '--name-only') == '',
              f'返工后两位验收员都拿不准：停在人判验收，不暂存（{names} {pd.get("name")} {s.get("error")}）')
        rework_prompt = c.calls[2]['prompt']
        check(t2 in rework_prompt, '返工拿到的就是上一轮验收的 task')
        human_task = json.dumps(next(e for e in trace(s)['events'] if e.get('name') == '人判验收'), ensure_ascii=False)
        key2 = json.dumps(t2, ensure_ascii=False)
        check(f'"previous_task": [{key2}]' in human_task,
              '人判验收收到 previous_task，等于上一轮实际用于返工的 task')
        check('只核对' in human_task and '不加新要求' in human_task, '人判验收的任务里写明有 previous_task 时只核对它和回归')
        # 第一轮就拿不准的人判验收（场景 3 同款）：previous_task 是空列表
        repo, demo = setup(tmp / 'l3')
        wt = demo / 'work/wt1'
        c = Client([impl('改 v.txt'), accept('通过', '低'), accept('通过', '低')],
                   {0: lambda: (wt / 'v.txt').write_text('1 改过\n', encoding='utf-8')})
        s = start(demo, repo, c)
        human_task = json.dumps(next(e for e in trace(s)['events'] if e.get('name') == '人判验收'), ensure_ascii=False)
        check(s['status'] == 'waiting' and s['pending']['name'] == '人判验收' and '"previous_task": []' in human_task,
              '第一轮的人判验收：previous_task 是空列表')

        # 9. 返工 2 次后验收还不过：不再返工，停在 HUMAN 节点「返工用完人判」；人判通过才暂存
        def rework_run(sub, human_reply):
            repo, demo = setup(tmp / sub)
            wt = demo / 'work/wt1'
            c = Client([impl('改 v.txt'), accept('需修改', task='要求一'), impl('改一'), accept('需修改', task='要求二'),
                        impl('改二'), accept('需修改', task='要求三')],
                       {0: lambda: (wt / 'v.txt').write_text('1 改过\n', encoding='utf-8')})
            s = start(demo, repo, c)
            names = [x['name'] for x in s['steps']]
            pd = s.get('pending', {})
            check(s['status'] == 'waiting' and pd.get('name') == '返工用完人判' and pd.get('card') == 'HUMAN'
                  and names.count('返工') == 2 and len(c.calls) == 6 and git(wt, 'diff', '--cached', '--name-only') == '',
                  f'返工 2 次后第三次验收还是需修改：停在返工用完人判，不再返工、不暂存（{names} {pd.get("name")} {s.get("error")}）')
            check([(e['target'], e['count']) for e in trace(s)['events'] if e['type'] == 'jump'] == [('c', 1), ('c', 2)],
                  '只跳回了 2 次，没有跑第三次返工')
            human_task = json.dumps(next(e for e in trace(s)['events'] if e.get('name') == '返工用完人判'), ensure_ascii=False)
            check('"previous_task": ["要求二"]' in human_task and '要求一' not in human_task.split('"previous_task"')[1].split(']')[0]
                  and '要求二' in c.calls[4]['prompt'],
                  '返工用完人判收到 previous_task = ["要求二"]，等于最后一次实际返工的 task')
            check('只核对' in human_task and '不加新要求' in human_task, '返工用完人判的任务里写明只核对上一轮返工要求和回归')
            return c, wt, wc.submit(s['run'], human_reply, client=c, wait=True)

        c, wt, s2 = rework_run('m', accept('通过'))
        check(s2['status'] == 'waiting' and s2['pending']['name'] == '暂存' and len(c.calls) == 6
              and git(wt, 'diff', '--cached', '--name-only').split() == ['v.txt'], f'人判通过：接着暂存（{s2.get("error")}）')
        c, wt, s2 = rework_run('n', accept('需修改', task='还是不行'))
        check(s2['status'] == 'done' and '暂存' not in [x['name'] for x in s2['steps']] and len(c.calls) == 6
              and git(wt, 'diff', '--cached', '--name-only') == '', f'人判需修改：流程到此结束，不暂存、不再返工（{s2["status"]} {s2.get("error")}）')

        # 10. 最终验收判需裁决、把握仍为低（两位验收员都低）：优先停在「人裁决」（带 question），不走「人判验收」、不返工；人交通过后暂存
        repo, demo = setup(tmp / 'o')
        wt = demo / 'work/wt1'
        q = '清单和任务矛盾：以哪个为准？'
        low = dict(accept('需裁决', '低'), question=q)
        c = Client([impl('改 v.txt'), low, low], {0: lambda: (wt / 'v.txt').write_text('1 改过\n', encoding='utf-8')})
        s = start(demo, repo, c)
        names = [x['name'] for x in s['steps']]
        pd = s.get('pending', {})
        check(s['status'] == 'waiting' and pd.get('name') == '人裁决' and pd.get('card') == 'HUMAN' and '人判验收' not in names
              and '升档验收' in names and '返工' not in names and len(c.calls) == 3 and git(wt, 'diff', '--cached', '--name-only') == '',
              f'需裁决且把握低：停在人裁决，不走人判验收、不返工、不暂存（{names} {pd.get("name")} {s.get("error")}）')
        check(q in json.dumps(next(e for e in trace(s)['events'] if e.get('name') == '人裁决'), ensure_ascii=False),
              '低把握需裁决：人裁决的任务里带着 question')
        s2 = wc.submit(s['run'], accept('通过'), client=c, wait=True)
        names = [x['name'] for x in s2['steps']]
        check(s2['status'] == 'waiting' and s2['pending']['name'] == '暂存' and '返工' not in names and len(c.calls) == 3
              and git(wt, 'diff', '--cached', '--name-only').split() == ['v.txt'],
              f'低把握需裁决：人交通过后暂存（{names} {s2.get("error")}）')

        # 11. 连续范围返工用完（第三次我的改动还是超出）：不抛错，停在 HUMAN「范围返工用完人判」，不暂存
        def scope_run(sub):
            repo, demo = setup(tmp / sub)
            wt = demo / 'work/wt1'
            c = Client([impl('改 v.txt'), impl('没删'), impl('还是没删'), accept('通过')],
                       {0: lambda: ((wt / 'v.txt').write_text('1 改过\n', encoding='utf-8'),
                                    (wt / 'x.txt').write_text('越界\n', encoding='utf-8'))})
            return repo, wt, c, start(demo, repo, c)

        repo, wt, c, s = scope_run('p')
        names = [x['name'] for x in s['steps']]
        pd = s.get('pending', {})
        check(s['status'] == 'waiting' and not s.get('error') and pd.get('name') == '范围返工用完人判' and pd.get('card') == 'HUMAN'
              and names.count('范围返工') == 2 and names.count('我的改动') == 3 and '跑测试' not in names
              and len(c.calls) == 3 and git(wt, 'diff', '--cached', '--name-only') == '',
              f'范围返工 2 次用完：停在范围返工用完人判，不抛错、不再返工、不跑测试、不暂存（{names} {pd.get("name")} {s.get("error")}）')
        check([(e['target'], e['count']) for e in trace(s)['events'] if e['type'] in ('jump', 'jump_exhausted')] == [('c', 1), ('c', 2)],
              '只跳回了 2 次，没有触发跳转超限')
        check('x.txt' in json.dumps(next(e for e in trace(s)['events'] if e.get('name') == '范围返工用完人判'), ensure_ascii=False),
              '人判的任务里写了范围外的文件')
        # 人交结果后继续跑测试和验收；暂存仍只放允许文件（x.txt 不进暂存区）
        s2 = wc.submit(s['run'], accept('通过'), client=c, wait=True)
        names = [x['name'] for x in s2['steps']]
        check(s2['status'] == 'waiting' and not s2.get('error') and names[-1] in ('验收', '抽查依据', '暂存') and '跑测试' in names,
              f'人交结果后接着跑测试和验收（{names} {s2.get("error")}）')
        if s2['pending']['name'] == '暂存':
            check(git(wt, 'diff', '--cached', '--name-only').split() == ['v.txt'], '暂存只放允许文件，x.txt 不进暂存区')
        print('wf code accept passed')
    finally:
        for wt in tmp.glob('*/workflow_demo/work/*'):
            subprocess.run(['git', '-C', str(wt), 'worktree', 'remove', '--force', str(wt)], capture_output=True)
        shutil.rmtree(tmp, ignore_errors=True)
        for k, v in old_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


if __name__ == '__main__':
    run()
