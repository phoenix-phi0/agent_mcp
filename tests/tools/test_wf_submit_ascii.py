import sys as _sys, pathlib as _pl
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[2]))  # 项目根，run_all 不设 PYTHONPATH
"""提交工具挂给 claude 时的中文字段名（tools/wf_submit.py 的 ascii 模式）。

claude 只收 ^[a-zA-Z0-9_.-]{1,64}$ 的参数名，格式里有中文键时整个 submit 工具被剔掉
（record_note：SCRIBE 十次调用全失败）。ascii 模式下声明的格式里各层都没有中文键，
交上来的别名逐层换回、按原格式校验通过；不开 ascii 的（codex、goose）照旧。不调模型。
"""
import json
import os
import re
import subprocess
from pathlib import Path

from tools import wf_submit

ROOT = Path(__file__).resolve().parents[2]
KEY = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")


def check(cond, msg):
    if not cond:
        raise AssertionError(msg)
    print('  ✓', msg)


def all_keys(s, out):
    if isinstance(s, dict):
        if isinstance(s.get('properties'), dict):
            out.update(s['properties'])
        for k, v in s.items():
            if k not in ('enum', 'const'):
                all_keys(v, out)
    elif isinstance(s, list):
        for v in s:
            all_keys(v, out)
    return out


def rpc(p, n, method, params):
    p.stdin.write(json.dumps({'jsonrpc': '2.0', 'id': n, 'method': method, 'params': params},
                             ensure_ascii=False) + '\n')
    p.stdin.flush()
    return json.loads(p.stdout.readline())


def run():
    # 交错记录写到临时目录，不进 data/submit_fails
    import tempfile
    os.environ['WF_SUBMIT_FAILS'] = tempfile.mkdtemp(prefix='submit_fails_')
    schema = json.loads((ROOT / 'workflow_demo/formats/record_note.json').read_text(encoding='utf-8'))
    shown = wf_submit.model_schema(schema, ascii=True)
    bad = [k for k in all_keys(shown, {}) if not KEY.fullmatch(k)]
    check(not bad, f'ascii 模式下声明的格式里没有中文键（原来有 {len(all_keys(schema, {}))} 个键）')
    check(wf_submit.model_schema(schema) == schema, '不开 ascii 时格式不变（codex、goose 照旧）')
    check('即「状态」' in shown['properties']['state']['description'], '别名的说明里注明原名')
    check(shown['required'][0] == 'state' and 'evidence' in shown['required'], 'required 跟着换')
    item = shown['properties']['evidence']['items']
    check(set(item['properties']) == {'source', 'quote'} and item['required'] == ['source', 'quote'],
          '嵌套的数组项里的键也换了')

    args = {'state': '完成', 'result': '写了报告', 'kind': '汇总报告', 'title': 'T', 'body': '正文',
            'evidence': [{'source': 'done[0]', 'quote': '10 条全过'}], 'confidence': '高'}
    back = wf_submit.from_model(schema, args, ascii=True)
    check(back['依据'] == [{'出处': 'done[0]', '原文': '10 条全过'}] and back['状态'] == '完成', '别名逐层换回原名')
    check(not wf_submit.validate(schema, back), '换回后按原格式校验通过')
    s_args = dict(args, evidence=json.dumps(args['evidence'], ensure_ascii=False))
    back2 = wf_submit.coerce(schema, wf_submit.from_model(schema, s_args, ascii=True))
    check(not wf_submit.validate(schema, back2), '数组写成 JSON 字符串时也换得回来')
    mixed = dict(args, 状态='材料不足')
    check(wf_submit.from_model(schema, mixed, ascii=True)['状态'] == '材料不足', '原名和别名都交了以原名为准')
    check(wf_submit.from_model(schema, {'状态': '完成'}, ascii=False) == {'状态': '完成'}, '不开 ascii 不动')

    # summary → overview 照旧，和 ascii 一起用
    s2 = {'type': 'object', 'required': ['summary', '把握'],
          'properties': {'summary': {'type': 'string'}, '把握': {'enum': ['高', '低']}}}
    sh2 = wf_submit.model_schema(s2, ascii=True)
    check(set(sh2['properties']) == {'overview', 'confidence'}, 'summary 仍叫 overview，中文键换别名')
    check(wf_submit.from_model(s2, {'overview': 'x', 'confidence': '高'}, ascii=True) == {'summary': 'x', '把握': '高'},
          'overview 和别名都换回')
    # 别名撞上已有英文键：换成 f1 这类
    s3 = {'type': 'object', 'properties': {'state': {'type': 'string'}, '状态': {'type': 'string'}}}
    check(wf_submit.ascii_names(s3) == {'状态': 'f1'}, '别名不和已有字段名撞')

    t = wf_submit.to_model_text(schema, '(顶层): \'状态\' is a required property', ascii=True)
    check('状态 就是 state' in t, '错误信息末尾附字段名对照')

    # 起服务：WF_ASCII_KEYS=1 时工具声明里没有中文键，交别名能交上
    ch = wf_submit.SubmitChannel(schema, 2)
    cfg = json.loads(ch.claude_args()[-1])
    check(cfg['mcpServers']['wf']['env'].get('WF_ASCII_KEYS') == '1', 'claude 挂的提交工具开 ascii')
    env = dict(os.environ, **cfg['mcpServers']['wf']['env'])
    p = subprocess.Popen([_sys.executable, str(wf_submit.SERVER)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                         stderr=subprocess.PIPE, text=True, encoding='utf-8', env=env)
    try:
        rpc(p, 1, 'initialize', {})
        tool = rpc(p, 2, 'tools/list', {})['result']['tools'][0]
        bad = [k for k in all_keys(tool['inputSchema'], {}) if not KEY.fullmatch(k)]
        check(not bad, '服务声明的 inputSchema 里没有中文键')
        r = rpc(p, 3, 'tools/call', {'name': 'submit', 'arguments': dict(args, confidence='很高')})['result']
        check(r['isError'] and 'confidence' in r['content'][0]['text'], '交错时错误里带字段名对照')
        r = rpc(p, 4, 'tools/call', {'name': 'submit', 'arguments': args})['result']
        check(not r['isError'], '交别名能交上')
        got = json.loads(ch.out.read_text(encoding='utf-8'))
        check(got['依据'][0]['出处'] == 'done[0]' and got['正文'] == '正文', '结果文件里是原字段名')
    finally:
        p.stdin.close()
        p.wait(5)
        ch.close()
    print('全部通过')


if __name__ == '__main__':
    run()
