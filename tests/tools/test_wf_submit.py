import sys as _sys, pathlib as _pl
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[2]))  # 项目根，run_all 不设 PYTHONPATH
"""提交工具（tools/wf_submit_mcp.py）和格式（tools/wf_submit.py）。

直接起 MCP 服务、按 stdio JSON-RPC 跟它说话：交错格式回具体错误、交对写结果文件、
交错次数用完不再接受、条件规则（if/then）声明时去掉但校验照做。不调模型。
"""
import json
import os
import subprocess
import tempfile
from pathlib import Path

from tools import wf_submit

ROOT = Path(__file__).resolve().parents[2]


def check(cond, msg):
    if not cond:
        raise AssertionError(msg)
    print('  ✓', msg)


class Server:
    def __init__(self, schema, max_tries=2):
        self.ch = wf_submit.SubmitChannel(schema, max_tries)
        env = dict(os.environ, **self.ch.env())
        self.p = subprocess.Popen([_sys.executable, str(wf_submit.SERVER)], stdin=subprocess.PIPE,
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                  encoding='utf-8', env=env)
        self.n = 0

    def call(self, method, params=None, notify=False):
        msg = {'jsonrpc': '2.0', 'method': method, 'params': params or {}}
        if not notify:
            self.n += 1
            msg['id'] = self.n
        self.p.stdin.write(json.dumps(msg, ensure_ascii=False) + '\n')
        self.p.stdin.flush()
        if notify:
            return None
        return json.loads(self.p.stdout.readline())

    def submit(self, args):
        r = self.call('tools/call', {'name': 'submit', 'arguments': args})['result']
        return r['isError'], r['content'][0]['text']

    def close(self):
        self.p.stdin.close()
        self.p.wait(5)
        self.ch.close()


GOOD = {'decide': '通过', 'summary': '好', 'checked': [{'item': 'a', 'result': '满足', 'evidence': 'e'}],
        'not_verified': []}


def run():
    # 交错记录写到临时目录，不进 data/submit_fails
    os.environ['WF_SUBMIT_FAILS'] = tempfile.mkdtemp(prefix='submit_fails_')
    schema = wf_submit.load_format(ROOT / 'workflow_demo', 'acceptance')
    s = Server(schema)
    try:
        r = s.call('initialize', {'protocolVersion': '2025-06-18'})
        check(r['result']['protocolVersion'] == '2025-06-18' and 'tools' in r['result']['capabilities'],
              'initialize 回协议版本和 tools 能力')
        s.call('notifications/initialized', notify=True)
        tools = s.call('tools/list')['result']['tools']
        check([t['name'] for t in tools] == ['submit'], '只有 submit 一个工具')
        shown = wf_submit.model_schema(schema)
        check('if' not in tools[0]['inputSchema'] and tools[0]['inputSchema']['required'] == shown['required'],
              '声明给模型的参数格式去掉了顶层 if/then，其余照旧')
        check('overview' in tools[0]['inputSchema']['properties'] and 'summary' not in tools[0]['inputSchema']['properties']
              and 'overview' in shown['required'] and 'summary' not in shown['required']
              and '就是这个字段' in shown['properties']['overview']['description'],
              '模型看到的字段名：summary 改叫 overview，说明里注明技能里的 summary 就是它')

        err, text = s.submit({'decide': '需修改', 'summary': 'x', 'checked': [], 'not_verified': []})
        check(err and "'task' is a required property" in text and 'checked' in text and '还能再交 1 次' in text,
              '交错：条件规则（需修改必须带 task）照样校验，错误逐条回给模型')
        check(not s.ch.out.exists() and len(s.ch.errors()) == 1, '没写结果文件，错误记进日志')

        err, text = s.submit(GOOD)
        check(not err and '已提交' in text, '交对：回已提交（照技能直接写 summary 的也收）')
        check(json.loads(s.ch.out.read_text(encoding='utf-8')) == GOOD, '结果文件就是交的参数')
        err, text = s.submit(GOOD)
        check(not err and '已经提交过' in text, '交过以后再交不覆盖')
        r = s.call('tools/call', {'name': 'other', 'arguments': {}})['result']
        check(r['isError'], '别的工具名报错')
        r = s.call('bogus')
        check(r['error']['code'] == -32601, '不认识的方法回 -32601')
    finally:
        s.close()

    s = Server(schema)
    try:
        s.call('initialize')
        err, text = s.submit({'decide': '通过', 'checked': GOOD['checked'], 'not_verified': []})
        check(err and "'overview' is a required property" in text and 'summary' not in text,
              '交错：回给模型的错误里字段名是 overview，不出现 summary')
        err, text = s.submit(dict({k: v for k, v in GOOD.items() if k != 'summary'}, overview='好'))
        check(not err and json.loads(s.ch.out.read_text(encoding='utf-8')) == GOOD,
              '交 overview：结果文件里改回 summary，跟格式一致')
    finally:
        s.close()
    check(wf_submit.from_model(schema, dict(GOOD, overview='新')) == dict(GOOD, summary='新')
          and wf_submit.from_model(schema, GOOD) == GOOD,
          'overview 和 summary 都写了以 overview 为准；只写 summary 原样')
    noname = {'type': 'object', 'properties': {'a': {'type': 'string'}}}
    check(wf_submit.model_schema(noname) is noname and wf_submit.to_model_text(noname, 'summary') == 'summary',
          '格式里没有 summary：不改')
    s = Server(schema, max_tries=2)
    try:
        s.call('initialize')
        s.submit({'decide': '乱写'})
        err, text = s.submit({'decide': '乱写'})
        check(err and '次数用完' in text, '第 2 次还错：次数用完')
        err, text = s.submit(GOOD)
        check(err and not s.ch.out.exists(), '用完后交对的也不收')
    finally:
        s.close()

    # 交成数组里的一项（真跑：模块验收把 checked 里的一条当成整份结果，连交三次都是这样）
    ma = wf_submit.load_format(ROOT / 'workflow_demo', 'module_acceptance')
    hint = wf_submit.shape_hint(ma)
    check('整份结果' in hint and all(k in hint for k in ma['required']) and 'checked 是数组' in hint
          and 'evidence' in hint and '不要只把其中一项单独交上去' in hint,
          f'交之前的说明：最外层要带齐 {"、".join(ma["required"])}，checked 的每一项放进数组里')
    one = {'item': 'pytest', 'result': '满足', 'evidence': '243 passed'}
    w = wf_submit.wrong_level_hint(ma, one)
    check(w and 'checked 里的一项' in w and 'decide' in w and 'summary' in w, '交成 checked 里的一项：点明，说出最外层要什么')
    check(wf_submit.wrong_level_hint(ma, {'decide': '通过', 'item': 'x'}) is None
          and wf_submit.wrong_level_hint(ma, {'foo': 1}) is None and wf_submit.wrong_level_hint(ma, {}) is None,
          '最外层有顶层字段、或者是乱写的：不加这句（只有确实交成一项时才说）')
    s = Server(ma, max_tries=3)
    try:
        s.call('initialize')
        tools = s.call('tools/list')['result']['tools']
        shown_hint = wf_submit.shape_hint(wf_submit.model_schema(ma))
        check(shown_hint in tools[0]['description'] and 'overview' in shown_hint and 'summary' not in shown_hint,
              'submit 工具的说明里带上这句（字段名是模型看到的 overview）')
        err, text = s.submit(one)
        check(err and text.startswith(wf_submit.to_model_text(ma, w)) and "'decide' is a required property" in text
              and "'overview' is a required property" in text, '交错时的回复：先点明交成了一项，再列逐条错误')
    finally:
        s.close()
    from tools import llm_router
    import inspect
    check('shape_hint(wf_submit.model_schema(schema, ascii=backend.name == "claude"))'
          in inspect.getsource(llm_router.submit_call),
          'submit_call 给模型的提交说明里也带上这句，字段名跟工具上一致')
    check('一次 submit 里写完' in hint and '不要贴大段原文' in hint and '不要写成一段 JSON 字符串' in hint,
          '说明里还写了：一次交完、证据写短、数组不要写成字符串')

    # 数组写成了 JSON 字符串（Claude 调工具常见）：解开再校验，不算交错
    good = {'decide': '通过', 'summary': '好', 'checked': [one], 'not_verified': [], 'deviations': []}
    as_str = dict(good, checked=json.dumps([one], ensure_ascii=False))
    check(wf_submit.coerce(ma, as_str) == good and wf_submit.coerce(ma, good) == good, 'coerce：数组写成字符串的解开，本来对的不动')
    check(wf_submit.coerce(ma, dict(good, checked='不是 JSON'))['checked'] == '不是 JSON'
          and wf_submit.coerce(ma, dict(good, summary='[1]'))['summary'] == '[1]',
          'coerce：解不开的、格式本来就要字符串的：原样留着（照常报错 / 照常收）')
    nested = {'type': 'object', 'properties': {'rows': {'type': 'array', 'items': {
        'type': 'object', 'properties': {'tags': {'type': 'array', 'items': {'type': 'string'}}}}}}}
    check(wf_submit.coerce(nested, {'rows': [{'tags': '["a","b"]'}]}) == {'rows': [{'tags': ['a', 'b']}]},
          'coerce：数组里每一项的字段也解开')
    s = Server(ma, max_tries=3)
    try:
        s.call('initialize')
        err, text = s.submit(as_str)
        check(not err and json.loads(s.ch.out.read_text(encoding='utf-8')) == good and s.ch.errors() == [],
              'submit：checked 写成字符串也收下，结果文件里是解开的数组，不算交错')
    finally:
        s.close()

    # 交错过的：关闭时留一份每次交的参数和错误（data/submit_fails，测试里换成临时目录）
    kept = Path(os.environ['WF_SUBMIT_FAILS'])
    before = set(kept.glob('*.jsonl'))
    s = Server(ma, max_tries=3)
    try:
        s.call('initialize')
        s.submit(one)
        s.submit(good)
    finally:
        s.close()
    new = sorted(set(kept.glob('*.jsonl')) - before)
    rows = [json.loads(x) for x in new[0].read_text(encoding='utf-8').splitlines()] if new else []
    check(len(new) == 1 and len(rows) == 1 and rows[0]['arguments'] == one and rows[0]['submitted'] is True
          and any('decide' in e for e in rows[0]['errors']), '交错过的：留下交错那次的参数和错误（最后交对了也留，标 submitted）')
    before = set(kept.glob('*.jsonl'))
    s = Server(ma)
    try:
        s.call('initialize')
        s.submit(good)
    finally:
        s.close()
    check(set(kept.glob('*.jsonl')) == before, '一次就交对的：不留')

    # SubmitChannel.run：结果文件一出现就结束进程（假装是一个提交完还想继续说话的模型）
    ch = wf_submit.SubmitChannel(schema)
    try:
        script = (f"import json,time; open({str(ch.out)!r},'w').write(json.dumps({GOOD!r}, ensure_ascii=False));"
                  "time.sleep(60)")
        import time
        t0 = time.time()
        result, _ = ch.run([_sys.executable, '-c', script], ch.dir, dict(os.environ), None, 30, 'fake')
        check(result == GOOD and time.time() - t0 < 10, '提交后不等进程自己结束，马上收')
        ch.out.unlink()
        result, out = ch.run([_sys.executable, '-c', "print('只说话不提交')"], ch.dir, dict(os.environ), None, 30, 'fake')
        check(result is None and '只说话不提交' in out, '进程结束了还没提交：返回 None 和输出')
        try:
            ch.run([_sys.executable, '-c', 'import time; time.sleep(60)'], ch.dir, dict(os.environ), None, 1, 'fake')
            raise AssertionError('应当超时')
        except wf_submit.SubmitError as e:
            check('没有提交' in str(e), '超时报错')
    finally:
        ch.close()

    swallowed(ma, one, good)

    # 格式文件本身
    with tempfile.TemporaryDirectory() as d:
        (Path(d) / 'formats').mkdir()
        (Path(d) / 'formats' / 'arr.json').write_text('{"type": "array"}', encoding='utf-8')
        (Path(d) / 'formats' / 'bad.json').write_text('{"type": 3}', encoding='utf-8')
        for name, text in (('arr', '顶层必须是 type: object'), ('bad', '不是合法的 JSON Schema'),
                           ('none', '没有格式文件'), ('../x', '格式名无效')):
            try:
                wf_submit.load_format(d, name)
                raise AssertionError(name)
            except wf_submit.FormatError as e:
                check(text in str(e), f'格式文件 {name}：{text}')
    for f in sorted((ROOT / 'workflow_demo' / 'formats').glob('*.json')):
        wf_submit.load_format(ROOT / 'workflow_demo', f.stem)
    print('  ✓ workflow_demo 的格式文件都合法')
    print('wf submit passed')


IMPL = {'status': '完成', 'summary': '追加了 parse_last_line，新增 15 个用例。全量测试通过。',
        'changes': [{'target': 'tests/helpers.py', 'action': '修改', 'detail': '末尾追加 parse_last_line（按 "\\n" 切）'},
                    {'target': 'tests/test_cli_helpers.py', 'action': '新增', 'detail': '15 个用例'}],
        'error_handling': ['约定损坏不捕获'], 'verification': {'executed': True, 'method': 'pytest -q', 'result': '859 passed'},
        'open_issues': [], 'need_architect': []}


def swallowed(ma, one, good):
    """真跑（data/submit_fails 2026-11-28）：summary 的结尾写成 </summary>，后面的 changes 被吞进 summary，
    报「缺 changes」，模型看不到自己交了什么，原样连交三次失败。"""
    impl = wf_submit.load_format(ROOT / 'workflow_demo', 'implementation')
    changes = json.dumps(IMPL['changes'], ensure_ascii=False)
    rest = {k: v for k, v in IMPL.items() if k != 'changes'}
    # 1) 字面上的 \n、结尾写成 </summary>（跟真记录一样），changes 是正常 JSON
    bad = dict(rest, summary=IMPL['summary'] + '</summary>\\n<parameter name="changes">' + changes)
    fixed, notes = wf_submit.repair(impl, bad)
    check(fixed == IMPL and notes and 'changes' in notes[0], '修复：summary 里切出被吞的 changes，summary 去掉尾巴，changes 解成数组')
    # 2) 真换行、引号多转义一层、收尾带 </parameter>
    esc = json.dumps(changes, ensure_ascii=False)[1:-1]
    bad2 = dict(rest, summary=IMPL['summary'] + '\n</summary>\n<parameter name=\\"changes\\">' + esc + '\n</parameter>')
    check(wf_submit.coerce(impl, wf_submit.repair(impl, bad2)[0]) == IMPL, '修复：真换行、多转义一层、带 </parameter> 收尾也切得开')
    # 3) 一口气吞了两个参数
    no_two = {k: v for k, v in rest.items() if k != 'need_architect'}
    bad3 = dict(no_two, summary=IMPL['summary'] + '</summary>\n<parameter name="changes">' + changes
                + '</parameter>\n<parameter name="need_architect">[]')
    check(wf_submit.repair(impl, bad3)[0] == IMPL, '修复：吞了两个参数，两个都切出来')
    # 4) 后面的字段写成 JSON 塞进字符串（真记录：模块验收的 checked、not_verified、deviations 进了 summary）
    tail = json.dumps({'checked': good['checked'], 'not_verified': [], 'deviations': []}, ensure_ascii=False)[1:-1]
    bad4 = {'decide': '通过', 'summary': '好", ' + tail}
    check(wf_submit.repair(ma, bad4)[0] == good, '修复：字段写成 JSON 塞进 summary 的也拆开')
    bad5 = {'decide': '通过', 'summary': '好\\", ' + tail.replace('"', '\\"')}
    check(wf_submit.repair(ma, bad5)[0] == good, '修复：引号多转义一层的 JSON 写法也拆开')
    # 不该动的
    ok_text = dict(IMPL, summary='说明里提到 <parameter name="changes"> 这个写法')
    check(wf_submit.repair(impl, ok_text) == (ok_text, []), '不动：字段都在，正文里碰巧有这段文字')
    unknown = dict(rest, summary='x</summary>\n<parameter name="foo">1')
    check(wf_submit.repair(impl, unknown) == (unknown, []), '不动：切出来的名字格式里没有')
    w = wf_submit.swallow_hint(impl, dict(rest, summary='x</summary>\n<parameter name="changes">[坏的'))
    check(w and 'summary 里混进了 changes' in w, '修不好的：报错点明 changes 被吞进了 summary')
    check(wf_submit.swallow_hint(impl, rest) is None, '真漏写的：不加这句')

    # 经提交工具：修得好的直接收、不算交错，留一条记录；修不好的回点明的话
    s = Server(impl, max_tries=3)
    try:
        s.call('initialize')
        err, text = s.submit(bad)
        rows = s.ch.errors()
        check(not err and json.loads(s.ch.out.read_text(encoding='utf-8')) == IMPL
              and len(rows) == 1 and rows[0]['repaired'] and rows[0]['errors'] == [],
              'submit：被吞的参数切出来就收下，不算交错，记一条 repaired')
    finally:
        s.close()
    s = Server(impl, max_tries=3)
    try:
        s.call('initialize')
        err, text = s.submit(dict(rest, summary='x</summary>\n<parameter name="changes">[坏的'))
        check(err and text.startswith('你交的 overview 里混进了 changes') and '还能再交 2 次' in text,
              'submit：修不好的算一次交错，回复先点明被吞')
    finally:
        s.close()

    # 交成数组里的一项：不算次数（真跑：集成验收把 checked 的第 2、3、4 项轮流单独交，三次用完）
    s = Server(ma, max_tries=2)
    try:
        s.call('initialize')
        for _ in range(2):
            err, text = s.submit(one)
            check(err and '不算交错次数' in text and '还能再交' not in text, '交成一项：点明，不算次数')
        err, text = s.submit(good)
        check(not err and '已提交' in text, '宽限过后交对：照收（两次单项没占掉 2 次的额度）')
    finally:
        s.close()
    s = Server(ma, max_tries=1)
    try:
        s.call('initialize')
        s.submit(one)
        err, text = s.submit(one)
        check(err and '次数用完' in text, '宽限也有上限：单项交满 max_tries 次以后照常计数')
    finally:
        s.close()

    from tools import llm_router
    import inspect
    src = inspect.getsource(llm_router.submit_call)
    check('ENABLE_TOOL_SEARCH="false"' in src, 'claude 关掉工具延迟加载：submit 一开始就能用')
    check('if t.get("errors")' in src, '失败信息里的「交错 N 次」不算修好收下的那几条')


if __name__ == '__main__':
    run()
