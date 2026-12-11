import sys as _sys, pathlib as _pl
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[2]))  # 项目根，run_all 不设 PYTHONPATH
"""纯问答 claude 子进程的 cwd 固定（H3 缓存修复）。不调真模型，用假 claude。

cwd 进系统提示词的环境段，原来是随机的 SubmitChannel 目录，每次都变、前缀缓存全失效。
现在固定在 $XDG_CACHE_HOME/agent_mcp/wf_cwd；SubmitChannel 的文件和 WF_* 仍在 ch.dir 的绝对路径。
"""
import json
import os
import shutil
import stat
import subprocess
import tempfile
import threading
from pathlib import Path

from tools import llm_router, wf_submit

SCHEMA = {"type": "object", "properties": {"v": {"type": "string"}}, "required": ["v"]}
MODEL = "cli:claude/haiku"

# 假 claude：记下 cwd 和 WF_*；起提交服务，先交一次错的（缺 v）再交对的（v = stdin 里的标记）
FAKE = r'''#!__PY__
import json, os, subprocess, sys
tag = sys.stdin.read().split()[0]
args = sys.argv[1:]
cfg = json.loads(args[args.index("--mcp-config") + 1])["mcpServers"]["wf"]
env = dict(os.environ, **cfg["env"])
with open(os.environ["FAKE_REC"], "a") as f:
    f.write(json.dumps({"tag": tag, "cwd": os.getcwd(), "wf_out": cfg["env"]["WF_OUT"],
                        "wf_log": cfg["env"]["WF_LOG"], "wf_schema": cfg["env"]["WF_SCHEMA"]}) + "\n")
p = subprocess.Popen([cfg["command"], *cfg["args"]], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                     text=True, env=env)
def rpc(i, m, params=None):
    p.stdin.write(json.dumps({"jsonrpc": "2.0", "id": i, "method": m, "params": params or {}}) + "\n")
    p.stdin.flush()
    return p.stdout.readline()
rpc(1, "initialize", {"protocolVersion": "2025-06-18"})
if os.environ.get("FAKE_BAD_FIRST"):
    rpc(2, "tools/call", {"name": "submit", "arguments": {"bad": tag}})
rpc(3, "tools/call", {"name": "submit", "arguments": {"v": tag}})
p.stdin.close()
p.wait(5)
print(json.dumps({"result": "ok", "total_cost_usd": 0, "usage": {}}))
'''


def check(cond, msg):
    if not cond:
        raise AssertionError(msg)
    print('  ✓', msg)


def read_rec(path):
    return [json.loads(x) for x in Path(path).read_text(encoding='utf-8').splitlines() if x.strip()]


def in_git(p):
    return any((a / '.git').exists() for a in (Path(p), *Path(p).parents))


def run():
    tmp = Path(tempfile.mkdtemp(prefix='cachecwd_'))
    fake = tmp / 'claude'
    fake.write_text(FAKE.replace('__PY__', _sys.executable), encoding='utf-8')
    fake.chmod(0o755)
    rec = tmp / 'rec.jsonl'
    fails = tmp / 'fails'
    saved = {k: os.environ.get(k) for k in ('CBATCH_CLAUDE', 'XDG_CACHE_HOME', 'FAKE_REC', 'WF_SUBMIT_FAILS',
                                             'FAKE_BAD_FIRST')}
    os.environ.update(CBATCH_CLAUDE=str(fake), FAKE_REC=str(rec), WF_SUBMIT_FAILS=str(fails))
    os.environ.pop('FAKE_BAD_FIRST', None)
    cache = tmp / 'cache'
    os.environ['XDG_CACHE_HOME'] = str(cache)
    try:
        # 1. 两次调用 cwd 相同、没有随机后缀、不在 git 仓库里、跟 SubmitChannel 目录不同
        r1 = llm_router.submit_call('A 请交', None, MODEL, SCHEMA)
        r2 = llm_router.submit_call('B 请交', None, MODEL, SCHEMA)
        recs = read_rec(rec)
        want = str(cache / 'agent_mcp' / 'wf_cwd')
        check(r1 == {'v': 'A'} and r2 == {'v': 'B'}, '两次调用都交对了')
        check(recs[0]['cwd'] == recs[1]['cwd'] == want, f'两次调用 cwd 相同且固定为 {want}（无随机后缀）')
        check(recs[0]['wf_out'] != recs[1]['wf_out'] and not recs[0]['wf_out'].startswith(want),
              '两次 SubmitChannel 路径不同，且不在固定 cwd 里（WF_* 仍是 ch.dir 的绝对路径）')
        check(not in_git(recs[0]['cwd']), 'cwd 不在任何 git 仓库内')
        st = os.lstat(want)
        check(stat.S_ISDIR(st.st_mode) and (st.st_mode & 0o777) == 0o700 and st.st_uid == os.geteuid(),
              '目录是自己的 0700 真目录')
        check(os.listdir(want) == [], '固定 cwd 是空目录（不清理也不往里写）')

        # 2. 并发含错后重交：结果、错误日志不串
        os.environ['FAKE_BAD_FIRST'] = '1'
        rec.unlink()
        out = {}

        def go(t):
            out[t] = llm_router.submit_call(f'{t} 请交', None, MODEL, SCHEMA)
        ths = [threading.Thread(target=go, args=(t,)) for t in ('P', 'Q')]
        [t.start() for t in ths]
        [t.join(60) for t in ths]
        check(out == {'P': {'v': 'P'}, 'Q': {'v': 'Q'}}, '并发两次各自交对，结果不串')
        logs = [json.loads(line) for f in fails.glob('*.jsonl') for line in f.read_text(encoding='utf-8').splitlines()]
        per_file = [[row['arguments'] for row in map(json.loads, f.read_text(encoding='utf-8').splitlines())]
                    for f in fails.glob('*.jsonl')]
        check(len(per_file) == 2 and all(len(x) == 1 for x in per_file), '各留一份错误日志，各只有一条')
        check(sorted(x[0]['bad'] for x in per_file) == ['P', 'Q'] and len(logs) == 2,
              '每份错误日志只含自己那次交的参数')
        os.environ.pop('FAKE_BAD_FIRST')

        # 3. 两进程同时首次创建：复用同一目录，不报错
        fresh = tmp / 'cache2'
        code = ("import sys; sys.path.insert(0, %r); from tools import llm_router; "
                "print(llm_router._fixed_empty_cwd())" % str(_pl.Path(__file__).resolve().parents[2]))
        env = dict(os.environ, XDG_CACHE_HOME=str(fresh))
        procs = [subprocess.Popen([_sys.executable, '-c', code], env=env, stdout=subprocess.PIPE,
                                  stderr=subprocess.PIPE, text=True) for _ in range(4)]
        outs = [p.communicate(timeout=60) + (p.returncode,) for p in procs]
        check(all(o[2] == 0 for o in outs), f'4 个进程同时首次创建都成功：{[o[1][-200:] for o in outs if o[2]]}')
        check(len({o[0].strip() for o in outs}) == 1 and outs[0][0].strip() == str(fresh / 'agent_mcp' / 'wf_cwd'),
              '都复用同一个目录')

        # 4. 普通文件占住该路径：启动 Claude 前报错，SubmitChannel 清理
        def chans():
            return set(Path(tempfile.gettempdir()).glob('wf_submit_*'))

        def expect_fail(label, needle):
            rec.unlink(missing_ok=True)
            before = chans()
            try:
                llm_router.submit_call('X 请交', None, MODEL, SCHEMA)
                raise AssertionError(label + '：应当报错')
            except llm_router.BackendError as e:
                msg = str(e)
            check('wf_cwd' in msg and needle in msg, f'{label}：报错带路径和原因（{msg[:120]}）')
            check(not rec.exists(), f'{label}：Claude 没有被启动')
            check(chans() <= before, f'{label}：SubmitChannel 已清理')

        blocked = tmp / 'cache3'
        (blocked / 'agent_mcp').mkdir(parents=True)
        os.chmod(blocked / 'agent_mcp', 0o700)
        (blocked / 'agent_mcp' / 'wf_cwd').write_text('x', encoding='utf-8')
        os.environ['XDG_CACHE_HOME'] = str(blocked)
        expect_fail('普通文件占住路径', '不是目录')

        # 5. 预置符号链接
        linked = tmp / 'cache4'
        (linked / 'agent_mcp').mkdir(parents=True)
        os.chmod(linked / 'agent_mcp', 0o700)
        (tmp / 'elsewhere').mkdir()
        os.symlink(tmp / 'elsewhere', linked / 'agent_mcp' / 'wf_cwd')
        os.environ['XDG_CACHE_HOME'] = str(linked)
        expect_fail('预置符号链接', '符号链接')

        # 6. 权限放开 / 在 git 仓库里：也报错，不回退
        loose = tmp / 'cache5'
        (loose / 'agent_mcp' / 'wf_cwd').mkdir(parents=True)
        os.chmod(loose / 'agent_mcp', 0o700)
        os.chmod(loose / 'agent_mcp' / 'wf_cwd', 0o755)
        os.environ['XDG_CACHE_HOME'] = str(loose)
        expect_fail('权限放开', '权限')

        repo = tmp / 'repo'
        (repo / '.git').mkdir(parents=True)
        os.environ['XDG_CACHE_HOME'] = str(repo / 'cache')
        expect_fail('在 git 仓库里', 'git 仓库')

        # 7. 已有文件的私有目录：不复用
        full = tmp / 'cache6'
        (full / 'agent_mcp' / 'wf_cwd').mkdir(parents=True)
        os.chmod(full / 'agent_mcp', 0o700)
        os.chmod(full / 'agent_mcp' / 'wf_cwd', 0o700)
        (full / 'agent_mcp' / 'wf_cwd' / 'stray.txt').write_text('x', encoding='utf-8')
        os.environ['XDG_CACHE_HOME'] = str(full)
        expect_fail('目录里已有文件', '不是空目录')

        # 8. 缓存根是指向仓库子目录的符号链接：按真实路径查出在仓库里
        inrepo = tmp / 'repo2'
        (inrepo / '.git').mkdir(parents=True)
        (inrepo / 'sub').mkdir()
        lnk = tmp / 'cache7'
        os.symlink(inrepo / 'sub', lnk)
        os.environ['XDG_CACHE_HOME'] = str(lnk)
        expect_fail('缓存根链接到仓库子目录', 'git 仓库')
        print('wf cache cwd passed')
    finally:
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        shutil.rmtree(tmp, ignore_errors=True)


def test_wf_cache_cwd():  # pytest 入口；run_all.sh 直接跑脚本
    run()


if __name__ == '__main__':
    run()
