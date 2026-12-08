import sys as _sys, pathlib as _pl
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[2]))  # 项目根，run_all 不设 PYTHONPATH
"""人员账号（tools/trace_users.py）：流程记录里记「谁做的」。离线，不调模型。

1. 账号：建、查、换口令、删；文件权限 600，里面没有口令原文；名字规则（汉字可以，保留字不行）。
2. 查看器：自己的口令登录 → 按人的 cookie，/api/whoami 回名字；公共口令照旧登录、不具名；
   换口令、删账号后旧 cookie 立刻失效。人在页面上交结果，记录里是 viewer:张三；公共口令登录的是 viewer。
3. MCP：密钥填个人口令，记录里是 workflow_ctl:张三；原来的密钥照旧是 workflow_ctl；对不上的照样鉴权失败。
4. workflow_ctl 的来源：viewer:名字、workflow_ctl:名字 都收，乱写的不收。
"""
import json
import os
import shutil
import stat
import tempfile
import time
import urllib.parse
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
TOKEN = 'shared-token-for-test-0123456789'
MCP_KEY = 'mcp-key-for-test-0123456789'


def check(cond, msg):
    if not cond:
        raise AssertionError(msg)
    print('  ✓', msg)


def post(ts, runs, path, body, cookie=None, form=False):
    data = (urllib.parse.urlencode(body) if form else json.dumps(body)).encode()
    headers = {'Content-Type': 'application/x-www-form-urlencoded' if form else 'application/json',
               'Content-Length': str(len(data)), 'Origin': 'http://127.0.0.1', 'Host': '127.0.0.1'}
    if cookie:
        headers['Cookie'] = cookie
    return ts.route(runs, 'POST', path, '', headers, data, token=TOKEN, write=True)


def get(ts, runs, path, cookie):
    return ts.route(runs, 'GET', path, '', {'Host': '127.0.0.1', 'Cookie': cookie}, b'', token=TOKEN, write=True)


def login(ts, runs, key):
    code, head, _ = post(ts, runs, '/login', {'key': key, 'next': '/'}, form=True)
    return code, (head.get('Set-Cookie') or '').split(';', 1)[0]


def wait_for(fn, timeout=20):
    end = time.time() + timeout
    while time.time() < end:
        v = fn()
        if v:
            return v
        time.sleep(0.2)
    raise AssertionError('等超时')


def run():
    tmp = Path(tempfile.mkdtemp(prefix='trace_users_', dir=ROOT / 'data' / 'tmp'))
    os.environ['TRACE_USERS'] = str(tmp / 'cfg' / 'trace_users.json')
    from tools import trace_users as tu, trace_server as ts, workflow_ctl as wc
    try:
        print('账号')
        tok = tu.add('张三')
        tok_li = tu.add('li.si')
        f = Path(os.environ['TRACE_USERS'])
        check(stat.S_IMODE(f.stat().st_mode) == 0o600 and tok not in f.read_text(encoding='utf-8'),
              '账号文件权限 600，里面只有加盐哈希，没有口令原文')
        check(tu.lookup(tok) == '张三' and tu.lookup(tok_li) == 'li.si' and tu.lookup('不对的口令') is None
              and tu.lookup('') is None and tu.names() == ['li.si', '张三'], '口令查得到对应的人，对不上的是 None')
        for bad in ('viewer', 'workflow_ctl', '1abc', '', 'a b', 'x' * 40):
            try:
                tu.add(bad)
                raise AssertionError(bad)
            except tu.UserError:
                pass
        check(True, '名字规则：保留字、数字开头、空格、超长都不收（汉字可以）')
        try:
            tu.add('张三')
            raise AssertionError('重名')
        except tu.UserError as e:
            check('reset' in str(e), '重名：报错，提示用 reset')

        print('来源')
        for ok in ('viewer', 'workflow_ctl', 'mcp:muse', 'viewer:张三', 'workflow_ctl:li.si', 'workflow_ctl~张三'):
            wc._check_actor(ok)
        for bad in ('viewer:', 'viewer:1a', 'someone', 'viewer:a b', 'mcp:'):
            try:
                wc._check_actor(bad)
                raise AssertionError(bad)
            except wc.ControlError:
                pass
        check(True, 'workflow_ctl 收 viewer:名字、workflow_ctl:名字，乱写的不收')

        # 一场全是人的会：停在人发言，不调模型
        demo = tmp / 'm'
        shutil.copytree(ROOT / 'workflow_demo', demo,
                        ignore=shutil.ignore_patterns('runs', 'work', '*.bak-*', '__pycache__'))
        runs = demo / 'runs'
        runs.mkdir(exist_ok=True)
        from dsl.client import ScriptClient
        c = ScriptClient([])
        c.offline = True
        s = wc.start(demo, entry='meeting.zs', mode='auto', wait=True, client=c,
                     vars={'topic': '谁做的', 'attendees': 'HUMAN', 'moderator': 'HUMAN'})
        name = Path(s['run']).name
        check(s['status'] == 'waiting' and s['pending']['role'] == 'HUMAN', '开了一场会，停在人发言')

        print('查看器')
        code, ck = login(ts, runs, tok)
        check(code == 303 and ck.startswith('trace_session=u2.') and tok not in ck, '自己的口令登录：发按人的 cookie（不含口令）')
        code, _, body = get(ts, runs, '/api/whoami', ck)
        check(code == 200 and json.loads(body) == {'actor': 'viewer:张三', 'name': '张三'}, '/api/whoami 回名字')
        code, ck_pub = login(ts, runs, TOKEN)
        code2, _, body = get(ts, runs, '/api/whoami', ck_pub)
        check(code == 303 and json.loads(body)['name'] is None, '公共口令照旧能登录，不具名')
        code, _ = login(ts, runs, 'wrong-token-0123456789')
        check(code == 401, '口令不对：401')

        code, _, out = post(ts, runs, '/api/submit', {'name': name, 'result': {
            'speech': '我来说两句', 'agree': False, 'ask': '', 'question': ''}}, cookie=ck)
        check(code == 200, f'张三在页面上交了发言（{out[:80]}）')
        t = wait_for(lambda: (lambda d: d if d.get('status') == 'waiting' and d['pending']['name'] == '主持判断' else None)(
            ts.read_trace(runs / name)))
        hist = ts.read_control(runs / name)['history']
        check(any(h.get('op') == 'submit' and h.get('actor') == 'viewer:张三' for h in hist) or
              any(h.get('actor') == 'viewer:张三' for h in hist), '操作记录里是 viewer:张三')
        steps = wc.status(runs / name)['steps']
        check(any(r.get('actor') == 'viewer:张三' for r in steps), '这一步的记录里写着是张三交的')

        code, _, _ = post(ts, runs, '/api/pause', {'name': name}, cookie=ck_pub)
        hist = ts.read_control(runs / name)['history']
        check(code == 200 and hist[-1].get('actor') == 'viewer', '公共口令登录的人操作：记成 viewer（不具名）')

        tu.reset('张三')
        code, _, _ = get(ts, runs, '/api/runs', ck)
        check(code == 401, '换了口令：旧 cookie 立刻失效')
        tok2 = tu.reset('li.si')
        _, ck_li = login(ts, runs, tok2)
        tu.remove('li.si')
        code, _, _ = get(ts, runs, '/api/runs', ck_li)
        check(code == 401, '删了账号：已登录的 cookie 立刻失效')

        print('MCP')
        from tools import wf_mcp_server as ms
        svc = ms.build_server('127.0.0.1', 0, '/x', True, MCP_KEY, TOKEN, root=tmp, workdirs=['m'])
        tok_wang = tu.add('王五')
        svc.tools['resume'](key=tok_wang, run=name)
        hist = ts.read_control(runs / name)['history']
        check(hist[-1].get('actor') == 'workflow_ctl:王五', 'MCP 密钥填个人口令：记成 workflow_ctl:王五')
        svc.tools['pause'](key=MCP_KEY, run=name)
        hist = ts.read_control(runs / name)['history']
        check(hist[-1].get('actor') == 'workflow_ctl', '原来的密钥照旧：workflow_ctl')
        try:
            svc.tools['pause'](key='not-a-key-0123456789', run=name)
            raise AssertionError('应当鉴权失败')
        except Exception as e:
            check('鉴权失败' in str(e), '对不上的密钥：鉴权失败')
        check(ms.ACTOR.get() == 'workflow_ctl', '调完把来源恢复原样（不串到下一次调用）')

        print('一个对话里换身份（who）')
        svc.tools['resume'](key=MCP_KEY, run=name, who='张三')
        svc.tools['pause'](key=MCP_KEY, run=name, who='李四')
        hist = ts.read_control(runs / name)['history']
        check([h.get('actor') for h in hist[-2:]] == ['workflow_ctl~张三', 'workflow_ctl~李四'],
              '同一把密钥，这次算张三、下次算李四：记成 workflow_ctl~名字（自报，和核对过的 : 分开）')
        svc.tools['resume'](key=tok_wang, run=name, who='赵六')
        hist = ts.read_control(runs / name)['history']
        check(hist[-1].get('actor') == 'workflow_ctl~赵六', '用个人口令调、又报了 who：按报的名字记，标成自报')
        svc.tools['pause'](key=MCP_KEY, run=name)
        hist = ts.read_control(runs / name)['history']
        check(hist[-1].get('actor') == 'workflow_ctl', '不传 who：按密钥记')
        for bad in ('viewer', '1abc', 'a b'):
            try:
                svc.tools['resume'](key=MCP_KEY, run=name, who=bad)
                raise AssertionError(bad)
            except wc.ControlError as e:
                assert 'who 无效' in str(e)
        check(True, 'who 名字不合规则（保留字、数字开头、空格）：报错，不记')
        import inspect
        writes = ('start', 'submit', 'submit_files', 'execute', 'approve', 'reject', 'edit_plan',
                  'pause', 'resume', 'abort', 'configure', 'rewind')
        check(all('who' in inspect.signature(svc.tools[t]).parameters and 'who 可选' in (svc.tools[t].__doc__ or '')
                  for t in writes) and 'who' not in inspect.signature(svc.tools['status']).parameters,
              '会改动的工具都有 who 参数和说明；只读的没有')

        view = (ROOT / 'tools' / 'trace_view.html').read_text(encoding='utf-8')
        check('function whoTxt' in view and 'api/whoami' in view and 'confirmLine(e)' in view,
              '查看器显示谁做的（交结果、执行、通过、打回），顶上显示当前登录的人')
    finally:
        os.environ.pop('TRACE_USERS', None)
        shutil.rmtree(tmp, ignore_errors=True)
    print('trace users passed')


if __name__ == '__main__':
    run()
