import sys as _sys, pathlib as _pl
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[2]))  # 项目根，run_all 不设 PYTHONPATH
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parent))      # 借 test_llm_router_agy 的假 agy
"""AI 会议只读看代码（meeting.zs 的入口参数 repo → 流程变量 meeting_repo）：离线，不调真模型。

1. 不传 repo：四类步骤（发言、追问、主持判断、结论）的提示词里没有看代码那句，不是 agentic，记录里没有 repo；
   任务文本和 .wf 里写的一字不差。
2. 传 repo（离线假客户端）：四类步骤的任务都多了「可以在 <repo> 里只读查看代码…文件:行」，记录里标着 repo；
   经 workflow_ctl.start 的 vars 传也一样；人（HUMAN）不受影响，照样停下等人。
3. 传 repo（非离线，换掉 llm_router.submit_call）：claude / codex / agy 三家卡的四类步骤都以
   sandbox=repo-read-only、cwd=repo 调用；claude 只给 Read/Grep/Glob 和只读 Bash；超时默认 600，repo_timeout 可调。
4. 后端（llm_router.submit_call，假 claude / codex 进程、假 agy）：claude dontAsk + 只开 Read/Grep/Glob/Bash、拒 Edit/Write，
   cwd=repo；codex -s read-only、-C repo；agy deny write_file(*)、只放只读命令（没有 python）、cwd=repo、不带 accept-edits；
   三家改了 repo 都报 BackendError；git 里的目录只比对 git 认的文件。
5. repo 校验：~、/、家目录、仓库外、含凭据的目录、不存在都拒；相对 workflow_demo 的路径、仓库根本身可以；
   会议里传坏的 repo 这一步报错。
"""
import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

from dsl.client import ScriptClient
from tools import workflow_ctl as wc
from tools.dsl import DSLEngine
from tools.dsl_core import DSLError

ROOT = Path(__file__).resolve().parents[2]
HINT = '只读查看代码、跑只读命令来核实，不要改任何文件；引用代码时写 文件:行'
PASSED = 0


def check(cond, msg):
    global PASSED
    if not cond:
        raise AssertionError(msg)
    PASSED += 1
    print('  ✓', msg)


def speech(text, agree=False, ask='', question=''):
    return {'speech': text, 'agree': agree, 'ask': ask, 'question': question}


def mcheck(done, *dis):
    return {'done': done, 'disagreements': list(dis), 'summary': f'第几轮 {done}'}


DECISION = {'decision': '照现在的实现', 'reasons': ['看过 tools/x.py:3'], 'dissent': [], 'todo': [], 'summary': '定了'}
# 一场会：A 发言并点名问 B → B 回答 → B 发言 → C 发言 → 主持判断（定了）→ 结论
SCRIPT = [speech('看了 x.py:1', ask='REVIEWER_GPT', question='y 呢？'), speech('y.py:2 是这样'),
          speech('同意', agree=True), speech('同意', agree=True), mcheck('是'), DECISION]
ATTENDEES = 'ARCHITECT,REVIEWER_GPT,REVIEWER_GEMINI'      # claude、codex、agy 各一张
KINDS = ['发言', '追问', '发言', '发言', '主持判断', '会议结论']


def copy(tmp):
    demo = tmp / 'm'
    shutil.copytree(ROOT / 'workflow_demo', demo, ignore=shutil.ignore_patterns('runs', 'work', '*.bak-*', '__pycache__'))
    return demo


def make_repo(tmp):
    repo = tmp / 'code'
    repo.mkdir()
    (repo / 'x.py').write_text('a = 1\nb = 2\n', encoding='utf-8')
    return repo


def client(replies, offline=True):
    c = ScriptClient(list(replies))
    c.offline = offline
    return c


def events(run):
    t = json.loads(Path(run).read_text(encoding='utf-8'))
    return [e for e in t['events'] if e.get('type') == 'task' and e.get('status') == 'ok']


def wf_tasks(demo):
    """meeting_workflow.wf 里四个节点「任务」行的固定开头（{topic} 之后到第一个变量前）。"""
    text = (demo / 'meeting_workflow.wf').read_text(encoding='utf-8')
    return [line.strip()[len('任务 '):] for line in text.splitlines() if line.strip().startswith('任务 ')]


def test_no_repo(tmp):
    print('不传 repo')
    demo = copy(tmp)
    c = client(SCRIPT)
    e = DSLEngine(workdir=demo, verbs_root=ROOT / 'verbs', verbose=False, client=c)
    e.run_file('meeting.zs', params={'topic': '议题甲', 'attendees': ATTENDEES})
    p = [x['prompt'] for x in c.calls]
    check(len(p) == 6 and e.vars['decision'] == DECISION, '六次调用（三人发言、一次追问、判断、结论），出结论')
    check(all(HINT not in x for x in p), '提示词里没有看代码那句')
    check('meeting_repo' not in e.vars, '没有 meeting_repo 变量')
    tails = [t[-12:] for t in wf_tasks(demo)]       # 每个任务的结尾
    order = [0, 1, 0, 0, 2, 3]
    for i, x in enumerate(p):
        line = next(l for l in x.splitlines() if l.startswith('任务：'))
        check(line.endswith(tails[order[i]]), f'第 {i + 1} 次（{KINDS[i]}）任务行以 .wf 原文结尾，后面没多东西')


def test_repo_offline(tmp):
    print('传 repo（离线）')
    demo = copy(tmp)
    repo = make_repo(tmp)
    c = client(SCRIPT)
    e = DSLEngine(workdir=demo, verbs_root=ROOT / 'verbs', verbose=False, client=c)
    e.run_file('meeting.zs', params={'topic': '议题乙', 'attendees': ATTENDEES, 'repo': str(repo)})
    p = [x['prompt'] for x in c.calls]
    check(len(p) == 6 and e.vars['decision'] == DECISION, '照样六次调用、出结论')
    want = f'可以在 {repo.resolve()} 里{HINT}'
    for i, x in enumerate(p):
        check(want in x, f'第 {i + 1} 次（{KINDS[i]}）任务里有「可以在 <repo> 里只读查看代码…文件:行」')
    # 经受控运行（vars 传）：记录里每步标着 repo；相对 workflow_demo 的路径也认
    rel = os.path.relpath(repo, demo)
    c2 = client(SCRIPT)
    s = wc.start(demo, entry='meeting.zs', mode='auto', wait=True, client=c2,
                 vars={'topic': '议题丙', 'attendees': ATTENDEES, 'repo': rel})
    check(s['status'] == 'done', f'workflow_ctl.start 带 vars.repo（相对路径 {rel}）跑完：{s.get("error")}')
    ev = events(s['run'])
    check([x['name'] for x in ev] == KINDS, '步骤顺序不变')
    check(all(x.get('repo') == str(repo.resolve()) and x.get('agentic') for x in ev),
          '每一步的记录里都标着 repo（绝对路径）、agentic')
    check(all(want in x['prompt'] for x in c2.calls), '提示词都带那一句')
    # 人参会：不受 repo 影响，照样停下等人
    c3 = client(SCRIPT)
    s3 = wc.start(demo, entry='meeting.zs', mode='auto', wait=True, client=c3,
                  vars={'topic': '议题丁', 'attendees': 'HUMAN,ARCHITECT', 'repo': str(repo)})
    check(s3['status'] == 'waiting' and s3['pending']['card'] == 'HUMAN' and not c3.calls,
          '人（HUMAN）照样停下等人，不调模型')
    check('repo' not in s3['pending'] and HUMAN_HINT_ABSENT(s3['pending']), '轮到人时 pending 里没有 repo、任务不加那句')
    wc.abort(s3['run'])


def HUMAN_HINT_ABSENT(pending):
    return HINT not in (pending.get('task') or '') and HINT not in (pending.get('prompt') or '')


def test_repo_calls(tmp):
    print('传 repo（非离线：三家卡都以只读 agentic 调用）')
    from tools import llm_router
    demo = copy(tmp)
    repo = make_repo(tmp)
    seen = []
    replies = list(SCRIPT)

    def fake_submit(prompt, system, model, schema, agentic=None, max_tries=3, timeout=None, via=None):
        seen.append({'prompt': prompt, 'model': model, 'agentic': agentic})
        return replies[len(seen) - 1]

    real = llm_router.submit_call
    llm_router.submit_call = fake_submit
    try:
        c = client([], offline=False)
        e = DSLEngine(workdir=demo, verbs_root=ROOT / 'verbs', verbose=False, client=c)
        e.run_file('meeting.zs', params={'topic': '议题戊', 'attendees': ATTENDEES, 'repo': str(repo)})
        check(len(seen) == 6 and not c.calls, '六步都走 submit_call（不经假客户端）')
        models = [x['model'].split('/')[0] for x in seen]
        check(models == ['cli:claude', 'cli:codex', 'cli:codex', 'cli:agy', 'cli:claude', 'cli:claude'],
              f'claude 发言、codex 回答追问和发言、agy 发言、claude 主持判断和结论：{models}')
        for i, x in enumerate(seen):
            ag = x['agentic'] or {}
            check(ag.get('sandbox') == 'repo-read-only' and Path(ag['cwd']) == repo.resolve()
                  and ag.get('timeout') == 600 and not ag.get('venv'),
                  f'第 {i + 1} 次（{KINDS[i]}，{x["model"]}）：sandbox=repo-read-only、cwd=repo、超时 600、不用 venv')
        tools = seen[0]['agentic']['allowed_tools']
        check({'Read', 'Grep', 'Glob', 'Bash(git log:*)', 'Bash(git show:*)', 'Bash(git diff:*)', 'Bash(ls:*)',
               'Bash(cat:*)', 'Bash(grep:*)'} <= set(tools)
              and not any(t.startswith(('Edit', 'Write', 'NotebookEdit')) or t in ('Bash', 'Bash(*)') for t in tools)
              and not any('python' in t or 'rm' in t.split('(')[-1][:3] for t in tools),
              f'claude 只给只读工具：{tools}')
        check(seen[1]['agentic']['allowed_tools'] == [] and seen[3]['agentic']['allowed_tools'] == [],
              'codex / agy 不写 allowed_tools（权限由沙箱 / settings 管）')
        # repo_timeout 可调；不传 repo 时不是 agentic
        seen.clear()
        replies[:] = SCRIPT
        e = DSLEngine(workdir=demo, verbs_root=ROOT / 'verbs', verbose=False, client=client([], offline=False))
        e.run_file('meeting.zs', params={'topic': '议题己', 'attendees': ATTENDEES, 'repo': str(repo),
                                         'repo_timeout': '900'})
        check(all(x['agentic']['timeout'] == 900 for x in seen), 'repo_timeout=900：每步超时 900')
        seen.clear()
        e = DSLEngine(workdir=demo, verbs_root=ROOT / 'verbs', verbose=False, client=client([], offline=False))
        e.run_file('meeting.zs', params={'topic': '议题庚', 'attendees': ATTENDEES})
        check(len(seen) == 6 and all(x['agentic'] is None for x in seen) and all(HINT not in x['prompt'] for x in seen),
              '不传 repo：六步都是纯问答（agentic=None），提示词不变')
        seen.clear()
        e = DSLEngine(workdir=demo, verbs_root=ROOT / 'verbs', verbose=False, client=client([], offline=False))
        try:
            e.run_file('meeting.zs', params={'topic': '议题辛', 'attendees': ATTENDEES, 'repo': str(repo),
                                             'repo_timeout': '10'})
            err = None
        except DSLError as ex:
            err = str(ex)
        check(err and 'repo_timeout' in err and not seen, f'repo_timeout 超出 60–3600：报错，不调模型（{err and err[:60]}）')
    finally:
        llm_router.submit_call = real


SCHEMA = {'type': 'object', 'required': ['speech'], 'additionalProperties': False,
          'properties': {'speech': {'type': 'string', 'minLength': 1}}}


def test_backends(tmp):
    print('后端：三家只读看代码')
    from tools import llm_router as L, wf_submit
    from test_llm_router_agy import Fake
    repo = make_repo(tmp)
    ag = lambda: {'cwd': repo, 'allowed_tools': L.repo_read_tools(), 'timeout': 120, 'max_turns': 40, 'venv': False,
                  'mcp_tools': [], 'sandbox': L.REPO_SANDBOX}
    rec = {}
    real_run = wf_submit.SubmitChannel.run

    def fake_run(self, cmd, cwd, env, stdin_text, timeout, label, grace=0):
        rec.update(cmd=list(cmd), cwd=str(cwd), stdin=stdin_text, timeout=timeout)
        if rec.get('touch'):
            Path(rec['touch']).write_text('changed', encoding='utf-8')
        self.out.write_text(json.dumps({'speech': '看了 x.py:1'}), encoding='utf-8')
        self.stdout = ''
        return {'speech': '看了 x.py:1'}, ''

    old_env = {k: os.environ.get(k) for k in ('CBATCH_CLAUDE', 'GSB_CODEX_BIN', 'DSL_CODEX_LOG_DIR')}
    os.environ.update(CBATCH_CLAUDE=shutil.which('true') or '/bin/true', GSB_CODEX_BIN=shutil.which('true') or '/bin/true',
                      DSL_CODEX_LOG_DIR=str(tmp / 'codex_logs'))
    wf_submit.SubmitChannel.run = fake_run
    try:
        # claude
        r = L.submit_call('议题', '你是参会者。', 'cli:claude/sonnet', SCHEMA, agentic=ag())
        cmd = rec['cmd']

        def after(flag):
            i = cmd.index(flag)
            out = []
            for x in cmd[i + 1:]:
                if x.startswith('--'):
                    break
                out.append(x)
            return out
        check(r == {'speech': '看了 x.py:1'} and rec['cwd'] == str(repo), 'claude：cwd 是 repo，正常交结果')
        check(after('--permission-mode') == ['dontAsk'], 'claude：dontAsk（没放行的一律拒，不停下问）')
        check(after('--tools') == ['Read,Grep,Glob,Bash'], 'claude：内置工具只开 Read/Grep/Glob/Bash')
        check({'Edit', 'Write'} <= set(after('--disallowed-tools')), 'claude：显式拒 Edit/Write')
        allowed = after('--allowed-tools')
        check('Read' in allowed and 'Bash(git log:*)' in allowed and wf_submit.CLAUDE_TOOL in allowed
              and not any(x.startswith(('Edit', 'Write')) for x in allowed), f'claude：放行的只有只读工具和 submit')
        check('acceptEdits' not in cmd, 'claude：不带 acceptEdits')
        check(f'代码目录（只读）：{repo.resolve()}' in rec['stdin'], 'claude：提示词写明代码目录只读')
        rec['touch'] = str(repo / 'x.py')
        e = None
        try:
            L.submit_call('议题', None, 'cli:claude/sonnet', SCHEMA, agentic=ag())
        except L.BackendError as ex:
            e = str(ex)
        check(e and '只读看代码' in e and 'x.py' in e, f'claude 改了 repo：报 BackendError（{e}）')
        rec.clear()
        # codex
        L.submit_call('议题', '你是参会者。', 'cli:codex/gpt-6.2-sol', SCHEMA, agentic=ag())
        cmd = rec['cmd']
        check(cmd[cmd.index('-s') + 1] == 'read-only', 'codex：-s read-only')
        check(cmd[cmd.index('-C') + 1] == str(repo) and rec['cwd'] == str(repo), 'codex：-C repo、cwd 是 repo')
        check(not any('network_access' in x for x in cmd), 'codex：没开网络')
        check(f'代码目录（只读）：{repo.resolve()}' in rec['stdin'], 'codex：提示词写明代码目录只读')
        rec['touch'] = str(repo / 'new.py')
        e = None
        try:
            L.submit_call('议题', None, 'cli:codex/gpt-6.2-sol', SCHEMA, agentic=ag())
        except L.BackendError as ex:
            e = str(ex)
        check(e and '只读看代码' in e and 'new.py' in e, f'codex 在 repo 里建了文件：报 BackendError（{e}）')
        (repo / 'new.py').unlink()
        rec.clear()
    finally:
        wf_submit.SubmitChannel.run = real_run
        for k, v in old_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
    # agy：假 agy 进程
    fdir = tmp / 'fake_agy'
    fdir.mkdir()
    old_agy = {k: os.environ.get(k) for k in ('GSB_AGY_BIN', 'FAKE_AGY_LOG', 'FAKE_AGY_PLAN', 'DSL_AGY_LOG_DIR',
                                              'AGY_SANDBOX_DIR')}
    fake = Fake(fdir)
    # agy 写沙箱的状态父目录不能在仓库里（tmp 在 data/tmp 下），另找一个仓库外的临时目录
    fake.sbx = Path(tempfile.mkdtemp(prefix='mrepo_sbx_'))
    os.environ['AGY_SANDBOX_DIR'] = str(fake.sbx)
    os.environ['DSL_AGY_LOG_DIR'] = str(tmp / 'agy_logs')
    try:
        fake.plan([{'structured_output': {'speech': '看了 x.py:1'}}])
        r = L.submit_call('议题', '你是参会者。', 'cli:agy/gemini-4-neon', SCHEMA, agentic=ag())
        c = fake.calls()[0]
        perm = c['settings']['permissions']
        check(r == {'speech': '看了 x.py:1'} and c['cwd'] == str(repo.resolve()), 'agy：cwd 是 repo，正常交结果')
        check('write_file(*)' in perm['deny'] and not any(x.startswith('write_file(') for x in perm['allow']),
              'agy：deny write_file(*)，不放任何写')
        cmds = sorted(x[len('command('):-1] for x in perm['allow'])
        check(set(cmds) == set(L.REPO_READ_COMMANDS) and not any('python' in x or 'pip' in x for x in cmds),
              f'agy：只放只读命令（没有 python / pytest）：{cmds}')
        check('--mode' not in c['argv'], 'agy：不带 accept-edits')
        check(f'代码目录（只读）：{repo.resolve()}' in c['stdin'], 'agy：提示词写明代码目录只读')
        check(c['home'].startswith(str(fake.sbx)), 'agy：经写沙箱启动（HOME 是槽位假 HOME）')
        fake.plan([{'structured_output': {'speech': '看了'}, 'touch': str(repo / 'evil.py')}])
        r = L.submit_call('议题', None, 'cli:agy/gemini-4-neon', SCHEMA, agentic=ag())
        c = fake.calls()[0]
        check(c.get('touch', '').startswith('denied') and not (repo / 'evil.py').exists(),
              f"agy 想在 repo 里写文件：被 Landlock 拒（repo-read-only 只放状态根）：{c.get('touch')}")
        # 快照比对保留但只记录：Landlock 下 agy 写不了 repo，运行期间的改动来自沙箱外（人在合并、后台任务），
        # 判失败只会误报；结果照交，改动记进用量的 project_changed_outside
        real_snap = L._tree_snapshot
        n = {'n': 0}

        def fake_snap(root, git=False):
            n['n'] += 1
            s = real_snap(root, git)
            if n['n'] > 1:
                s['evil.py'] = (1, 1)
            return s
        L._tree_snapshot = fake_snap
        e, r = None, None
        try:
            fake.plan([{'structured_output': {'speech': '看了'}}])
            r = L.submit_call('议题', None, 'cli:agy/gemini-4-neon', SCHEMA, agentic=ag())
        except L.BackendError as ex:
            e = str(ex)
        finally:
            L._tree_snapshot = real_snap
        changed = (L.LAST_USAGE.get('value') or {}).get('project_changed_outside') or {}
        check(e is None and r is not None and 'evil.py' in str(changed),
              f'agy 期间 repo 被沙箱外改动：不报错，记进 project_changed_outside（错误={e}，记录={changed}）')
    finally:
        shutil.rmtree(fake.sbx, ignore_errors=True)
        for k, v in old_agy.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
    # git 里的目录：只比对 git 认的文件，被忽略的（日志之类）不算
    g = tmp / 'gitrepo'
    g.mkdir()
    subprocess.run(['git', 'init', '-q', str(g)], check=True)
    (g / '.gitignore').write_text('logs/\n', encoding='utf-8')
    (g / 'a.py').write_text('x = 1\n', encoding='utf-8')
    (g / 'logs').mkdir()
    s1 = L._tree_snapshot(g, git=True)
    (g / 'logs' / 'run.log').write_text('log', encoding='utf-8')
    check(not L._snapshot_diff(s1, L._tree_snapshot(g, git=True)), 'git 目录：被忽略的目录里写日志不算改动')
    (g / 'a.py').write_text('x = 2  # 改了\n', encoding='utf-8')
    d = L._snapshot_diff(s1, L._tree_snapshot(g, git=True))
    check(d.get('改动') == ['a.py'], f'git 目录：改了 a.py 查得出来：{d}')
    (g / 'b.py').write_text('', encoding='utf-8')
    check('b.py' in L._snapshot_diff(s1, L._tree_snapshot(g, git=True)).get('新增', []), 'git 目录：新建的未忽略文件查得出来')


def test_check_repo(tmp):
    print('repo 校验')
    from verbs.workflow._agents import check_repo
    demo = copy(tmp)

    def bad(raw, words, msg):
        try:
            check_repo(raw, demo)
            err = None
        except DSLError as e:
            err = str(e)
        check(err is not None and all(w in err for w in words), f'{msg}：{err}')

    bad('~', ['~'], '~ 拒')
    bad('~/proj', ['~'], '~/… 拒')
    bad('/', [], '/ 拒')
    bad(str(Path.home()), [], '家目录拒')
    bad('/tmp', [str(ROOT)], '仓库外拒')
    bad(str(tmp / 'nope'), ['不是目录'], '不存在拒')
    cred = tmp / 'cred'
    (cred / '.ssh').mkdir(parents=True)
    bad(str(cred), ['.ssh'], '直接含凭据目录（.ssh）的拒')
    (tmp / 'cred2').mkdir()
    (tmp / 'cred2' / '.git-credentials').write_text('x', encoding='utf-8')
    bad(str(tmp / 'cred2'), ['.git-credentials'], '含 .git-credentials 的拒')
    bad('   ', ['空'], '空串拒')
    check(check_repo(str(ROOT), demo) == ROOT.resolve(), '仓库根本身可以')
    (demo / 'sub').mkdir()
    check(check_repo('sub', demo) == (demo / 'sub').resolve(), '相对路径按 workflow_demo 算')
    # 会议里传坏的 repo：调模型的那一步报错，不调模型
    c = client(SCRIPT)
    e = DSLEngine(workdir=demo, verbs_root=ROOT / 'verbs', verbose=False, client=c)
    try:
        e.run_file('meeting.zs', params={'topic': '议题', 'attendees': 'ARCHITECT', 'repo': '/'})
        err = None
    except DSLError as ex:
        err = str(ex)
    check(err and 'repo' in err and not c.calls, f'会议传 repo=/：报错，不调模型（{err and err[:80]}）')


def run():
    with tempfile.TemporaryDirectory(prefix='mrepo-', dir=ROOT / 'data/tmp') as folder:
        tmp = Path(folder)
        for i, fn in enumerate((test_no_repo, test_repo_offline, test_repo_calls, test_backends, test_check_repo)):
            sub = tmp / f't{i}'
            sub.mkdir()
            fn(sub)
    print(f'AI 会议只读看代码：全部通过（{PASSED} 项）')


if __name__ == '__main__':
    run()
