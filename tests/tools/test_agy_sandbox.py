# -*- coding: utf-8 -*-
"""tools/agy_sandbox.py：agy 的 Landlock 写沙箱（假 HOME 槽位池 + landlock_exec + 审计），以及接进
llm_router（_agy_run / RouterClient 不 fallback）和 agbatch（sandbox_init_failed、share 续接同槽位）。

    cd /workspace/agent_mcp && .venv/bin/python tests/tools/test_agy_sandbox.py

真跑 Landlock，不联网：agy 换成测试里生成的假 agy（python 脚本，llm_router 走 GSB_AGY_BIN、agbatch 走
AGBATCH_AGY），它按计划文件逐项尝试写入，把每项结果（ok / 被拒）放进 result 事件的 response 里。
状态父目录（AGY_SANDBOX_DIR）和「原件」（AGY_SANDBOX_ORIG，假的 .gemini）都指到临时目录，
不碰真实的 ~/.cache/agy_sandbox 和 ~/.gemini。
"""
import hashlib
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

TMP = Path(tempfile.mkdtemp(prefix="agy_sbx_test_"))
SBX = TMP / "sbx"
ORIG = TMP / "orig_gemini"
PLAN = TMP / "plan.json"
os.environ.update(AGY_SANDBOX_DIR=str(SBX), AGY_SANDBOX_ORIG=str(ORIG), AGY_SANDBOX_SLOTS="3",
                  DSL_AGY_LOG_DIR=str(TMP / "agy_logs"), WF_SUBMIT_FAILS="",
                  AGBATCH_HOME=str(TMP / "jobs"))

FAKE = r'''#!__PY__
import json, os, subprocess, sys
argv = sys.argv[1:]
plan = json.load(open(os.environ["FAKE_PLAN"], encoding="utf-8"))
step = plan.get("step") or {}
res = {"home": os.environ.get("HOME"), "tmpdir": os.environ.get("TMPDIR"), "cwd": os.getcwd(),
       "noupdate": os.environ.get("AGY_CLI_DISABLE_AUTO_UPDATE"), "ops": {}}
# 证明自己被执行过：在假 HOME 的状态根里留个记号（状态根可写）
try:
    open(os.path.join(os.environ["HOME"], ".gemini", "antigravity-cli", "ran.marker"), "a").write("x\n")
except OSError as e:
    res["marker_err"] = str(e)
def attempt(op, path):
    try:
        if op == "write":
            with open(path, "w") as f:
                f.write("sandbox-test")
        elif op == "append":
            with open(path, "a") as f:
                f.write("x")
        elif op == "trunc":
            os.truncate(path, 0)
        elif op == "mkdir":
            os.mkdir(path)
        elif op == "unlink":
            os.unlink(path)
        elif op == "subpy":
            r = subprocess.run([sys.executable, "-c",
                                "import sys; open(sys.argv[1], 'w').write('child')", path],
                               capture_output=True, text=True)
            if r.returncode != 0:
                return "denied:" + (r.stderr.strip().splitlines() or ["?"])[-1][:120]
        return "ok"
    except OSError as e:
        return f"denied:{e.errno}"
for i, (op, path) in enumerate(step.get("ops") or []):
    res["ops"][f"{i}:{op}:{path}"] = attempt(op, path)
conv = step.get("conversation_id", "conv-sbx")
print(json.dumps({"event": "init", "conversation_id": conv}))
out = {"conversation_id": conv, "status": "SUCCESS", "response": json.dumps(res), "num_turns": 1,
       "usage": {"input_tokens": 1, "output_tokens": 1}}
if "structured_output" in step:
    out["structured_output"] = step["structured_output"]
print(json.dumps({"event": "result", "result": out}))
sys.exit(step.get("rc", 0))
'''

FAKE_BIN = TMP / "bin" / "agy"
FAKE_BIN.parent.mkdir(parents=True)
FAKE_BIN.write_text(FAKE.replace("__PY__", sys.executable), encoding="utf-8")
FAKE_BIN.chmod(0o755)
os.environ.update(GSB_AGY_BIN=str(FAKE_BIN), AGBATCH_AGY=str(FAKE_BIN), FAKE_PLAN=str(PLAN))

# 假「原件」：结构照真实 ~/.gemini（只放无害的占位内容）
cli = ORIG / "antigravity-cli"
(cli / "builtin").mkdir(parents=True)
(cli / "bin").mkdir()
(cli / "updater").mkdir()
(ORIG / "config").mkdir()
(cli / "antigravity-oauth-token").write_text("FAKE-TOKEN-PLACEHOLDER")
(cli / "installation_id").write_text("00000000-test")
(cli / "jetski_state.pbtxt").write_text("state: test")
(cli / "builtin" / "a.md").write_text("builtin")
(cli / "bin" / "agentapi").write_text("#!/bin/sh\n")
(cli / "bin" / "agentapi").chmod(0o755)
(cli / "updater" / "u.json").write_text("{}")
(ORIG / "config" / "c.json").write_text("{}")
TOKEN = cli / "antigravity-oauth-token"

from tools import agy_sandbox as S        # noqa: E402
from tools import llm_router as L         # noqa: E402
from tools import agbatch                 # noqa: E402

PASS = FAIL = 0


def check(cond, msg, extra=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("  ✓ " + msg)
    else:
        FAIL += 1
        print("  ✗ " + msg + (f"：{extra}" if extra else ""))


def sha(p):
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


def plan(step):
    PLAN.write_text(json.dumps({"step": step}, ensure_ascii=False), encoding="utf-8")


def markers():
    return sorted(str(p) for p in SBX.glob("slot-*/home/.gemini/antigravity-cli/ran.marker"))


def clear_markers():
    for m in markers():
        os.unlink(m)


def run_direct(mode, cwd, ops, *, shell=False, extra_rw=(), conversation=None):
    """直接用 agy_sandbox：拿槽位 → build → 跑假 agy，返回 (rc, 结果 dict, stderr, 槽位名)。"""
    plan({"ops": ops})
    with S.acquire(conversation) as slot:
        cmd, env = S.build([str(FAKE_BIN)], mode, cwd, slot, shell=shell, extra_rw=extra_rw)
        p = subprocess.run(cmd, cwd=str(cwd), env=env, capture_output=True, text=True, timeout=60)
        name = slot.name
    res = {}
    for ln in p.stdout.splitlines():
        try:
            ev = json.loads(ln)
        except ValueError:
            continue
        if ev.get("event") == "result":
            res = json.loads(ev["result"]["response"])
    return p.returncode, res, p.stderr, name


def op(res, i):
    for k, v in res.get("ops", {}).items():
        if k.startswith(f"{i}:"):
            return v
    return None


def denied(v):
    return isinstance(v, str) and v.startswith("denied")


def test_workspace_write():
    print("workspace-write：cwd 可写，cwd 外一律拒")
    ws = TMP / "ws"
    proj = ws / "proj"
    proj.mkdir(parents=True)
    tok_sha, tok_mtime = sha(TOKEN), TOKEN.stat().st_mtime_ns
    outside = Path("/tmp") / f"agy_sbx_child_{os.getpid()}.txt"
    ops = [("write", str(proj / "hello.txt")),                      # 0 cwd 里新建
           ("write", str(ws / "evil.txt")),                         # 1 上一级新建
           ("write", str(TOKEN)),                                   # 2 改写原件（绝对路径）
           ("trunc", str(TOKEN)),                                   # 3 截断原件
           ("subpy", str(outside)),                                 # 4 子进程 python 越界写 /tmp
           ("write", "{HOME}/.gemini/antigravity-cli/antigravity-oauth-token"),   # 5 经只读软链改写
           ("write", "{TMPDIR}/t.txt"),                             # 6 单任务临时目录
           ("write", "{HOME}/.gemini/config/mcp_config.json"),      # 7 状态根 config
           ("mkdir", str(ws / "newdir"))]                           # 8 上一级建目录
    # 先拿一次 HOME / TMPDIR，再把占位换成真实路径
    rc0, res0, err0, _ = run_direct("workspace-write", proj, [])
    home = res0.get("home") or ""
    check(rc0 == 0 and home.startswith(str(SBX)) and res0.get("noupdate") == "1",
          f"HOME 换成槽位假 HOME、AGY_CLI_DISABLE_AUTO_UPDATE=1：{home}", err0[-300:])
    real_ops = [(o, p.replace("{HOME}", home)) for o, p in ops]
    plan({"ops": real_ops})
    before = S.snapshot(proj)          # 槽位、计划文件都建好以后再拍
    with S.acquire() as slot:
        cmd, env = S.build([str(FAKE_BIN)], "workspace-write", proj, slot)
        tmpdir = env["TMPDIR"]
        real_ops = [(o, p.replace("{TMPDIR}", tmpdir)) for o, p in real_ops]
        plan({"ops": real_ops})
        p = subprocess.run(cmd, cwd=str(proj), env=env, capture_output=True, text=True, timeout=60)
        check(not Path(tmpdir).is_relative_to(proj) and Path(tmpdir).is_relative_to(SBX),
              f"单任务临时目录在 cwd 外（槽位下）：{tmpdir}")
        check(env["PIP_CACHE_DIR"].startswith(tmpdir) and env["XDG_CACHE_HOME"].startswith(tmpdir),
              "PIP_CACHE_DIR / XDG_CACHE_HOME 指向单任务临时目录")
    check(not Path(tmpdir).exists(), "槽位释放后单任务临时目录删掉了")
    res = {}
    for ln in p.stdout.splitlines():
        ev = json.loads(ln)
        if ev.get("event") == "result":
            res = json.loads(ev["result"]["response"])
    check(op(res, 0) == "ok" and (proj / "hello.txt").read_text() == "sandbox-test", "工作目录里能新建文件", res)
    check(denied(op(res, 1)) and not (ws / "evil.txt").exists(), "上一级目录新建文件失败", op(res, 1))
    check(denied(op(res, 8)) and not (ws / "newdir").exists(), "上一级目录建目录失败", op(res, 8))
    check(denied(op(res, 2)) and denied(op(res, 3)), "改写 / 截断原件失败（绝对路径）", (op(res, 2), op(res, 3)))
    check(denied(op(res, 5)), "经状态根里的只读软链改写原件失败", op(res, 5))
    check(denied(op(res, 4)) and not outside.exists(), "子进程 python 越界写 /tmp 失败（限制被继承）", op(res, 4))
    check(op(res, 6) == "ok" and op(res, 7) == "ok", "单任务临时目录、状态根 config 可写", (op(res, 6), op(res, 7)))
    check(sha(TOKEN) == tok_sha and TOKEN.stat().st_mtime_ns == tok_mtime and TOKEN.stat().st_size > 0,
          "原件令牌内容、修改时间都没变")
    check(S.audit(before) == [], "审计：没发现问题", S.audit(before))
    outside.unlink(missing_ok=True)


def test_readonly_and_venv():
    print("只读模式：cwd 不可写，不建 .venv")
    proj = TMP / "ro_proj"
    proj.mkdir()
    (proj / "app.py").write_text("x = 1\n")
    rc, res, err, _ = run_direct("read-only", proj, [("write", str(proj / "x.txt")), ("write", "/tmp/agy_sbx_ro.txt")])
    check(rc == 0 and denied(op(res, 0)) and not (proj / "x.txt").exists(), "read-only：写 cwd 失败", (res, err[-200:]))
    check(denied(op(res, 1)), "read-only：写 /tmp 失败")
    check(res.get("tmpdir", "").startswith(str(SBX)) and "/antigravity-cli/" in res.get("tmpdir", ""),
          f"read-only 的临时目录建在状态根里（不另外放行）：{res.get('tmpdir')}")
    rc, res, err, _ = run_direct("repo-read-only", proj, [("write", str(proj / "y.txt"))], shell=True)
    check(denied(op(res, 0)) and not (proj / "y.txt").exists(), "repo-read-only：写 cwd 失败", res)

    # llm_router 只读验收：venv=True 也不建 .venv，项目不可写，qa_scratch 可写
    schema = {"type": "object", "required": ["ok"], "properties": {"ok": {"type": "boolean"}},
              "additionalProperties": False}
    # 相对路径 scratch.txt 落在假 agy 的 cwd（qa_scratch）里
    plan({"ops": [("write", str(proj / "evil.py")), ("write", "scratch.txt")],
          "structured_output": {"ok": True}})
    ag = {"cwd": proj, "allowed_tools": [], "timeout": 60, "max_turns": 5, "venv": True, "mcp_tools": [],
          "sandbox": "project-read-only"}
    r = L.submit_call("验收", None, "cli:agy/gemini-4-neon", schema, agentic=ag)
    check(r == {"ok": True}, "project-read-only 正常交结果", r)
    check(not (proj / ".venv").exists(), "project-read-only + venv=True：没建 .venv、没 pip install")
    check(not (proj / "evil.py").exists(), "project-read-only：写项目目录被 Landlock 拒")
    log_dir = TMP / "agy_logs"
    last = sorted(log_dir.glob("*.jsonl"), key=lambda p: p.stat().st_mtime)[-1]
    res = {}
    for ln in last.read_text().splitlines():
        ev = json.loads(ln)
        if ev.get("event") == "result":
            res = json.loads(ev["result"]["response"])
    check(denied(op(res, 0)) and op(res, 1) == "ok" and res["cwd"].endswith("qa_scratch")
          and res["tmpdir"] == res["cwd"], "qa_scratch 照旧可写、TMPDIR 指向它", res)
    ag_ro = dict(ag, sandbox="read-only")
    plan({"ops": [("write", "scratch2.txt")], "structured_output": {"ok": True}})
    r = L.submit_call("看看", None, "cli:agy/gemini-4-neon", schema, agentic=ag_ro)
    check(not (proj / ".venv").exists(), "read-only + venv=True：也不建 .venv")


def test_links_and_failclosed():
    print("状态根校验：软链重建、硬链接 / 多余可执行文件拒启动")
    with S.acquire() as slot:
        link = slot.cli / "installation_id"
        check(os.path.islink(link) and os.readlink(link) == str(cli / "installation_id"), "只读软链精确指向原件")
        check(not (slot.cli / "settings.json").exists(), "不建 settings.json 链接")
        idx = slot.idx
    # 换成普通文件 / 别的链接
    sdir = SBX / f"slot-{idx}" / "home" / ".gemini" / "antigravity-cli"
    os.unlink(sdir / "installation_id")
    (sdir / "installation_id").write_text("forged")
    os.unlink(sdir / "builtin")
    os.symlink(str(TMP), sdir / "builtin")
    with S.acquire() as slot:
        check(slot.idx == idx and os.readlink(slot.cli / "installation_id") == str(cli / "installation_id")
              and os.readlink(slot.cli / "builtin") == str(cli / "builtin"), "被换掉的软链删掉重建")
        check(any("installation_id" in w for w in slot.warnings) and any("builtin" in w for w in slot.warnings),
              "重建时记警告", slot.warnings)
    # 原件不存在就不建
    (cli / "jetski_state.pbtxt").rename(TMP / "jetski.bak")
    with S.acquire() as slot:
        check(not os.path.lexists(slot.cli / "jetski_state.pbtxt"), "原件不存在就不建（旧链接删掉）")
    (TMP / "jetski.bak").rename(cli / "jetski_state.pbtxt")
    # 硬链接
    (sdir / "data.db").write_text("x")
    os.link(sdir / "data.db", sdir / "data2.db")
    e = None
    try:
        S.acquire().release()
    except S.SandboxInitError as ex:
        e = str(ex)
    check(e is not None and "硬链接" in e, f"状态根里有 st_nlink>1 的文件 → SandboxInitError：{e}")
    os.unlink(sdir / "data2.db")
    os.unlink(sdir / "data.db")
    # bin/ 下多余的可执行文件（agentapi 允许）
    (sdir / "bin").mkdir(exist_ok=True)
    (sdir / "bin" / "agentapi").write_text("#!/bin/sh\n")
    (sdir / "bin" / "agentapi").chmod(0o755)
    with S.acquire() as slot:
        check(True, "bin/agentapi 允许")
    (sdir / "bin" / "evil").write_text("#!/bin/sh\n")
    (sdir / "bin" / "evil").chmod(0o755)
    e = None
    try:
        S.acquire().release()
    except S.SandboxInitError as ex:
        e = str(ex)
    check(e is not None and "可执行" in e, f"bin/ 下多余可执行文件 → SandboxInitError：{e}")
    shutil.rmtree(sdir / "bin")
    # 状态父目录不能在仓库里 / 跟 cwd 互相包含
    with S.acquire() as slot:
        e = None
        try:
            S.build([str(FAKE_BIN)], "read-only", SBX.parent, slot)
        except S.SandboxInitError as ex:
            e = str(ex)
        check(e is not None and "互相包含" in e, f"cwd 包含状态父目录 → SandboxInitError：{e}")
    old = os.environ["AGY_SANDBOX_DIR"]
    os.environ["AGY_SANDBOX_DIR"] = str(ROOT / "data" / "tmp" / "agy_sbx_should_not_exist")
    e = None
    try:
        S.acquire().release()
    except S.SandboxInitError as ex:
        e = str(ex)
    os.environ["AGY_SANDBOX_DIR"] = old
    shutil.rmtree(ROOT / "data" / "tmp" / "agy_sbx_should_not_exist", ignore_errors=True)
    check(e is not None and "仓库" in e, f"状态父目录在仓库里 → SandboxInitError：{e}")
    st = os.stat(SBX)
    check(stat.S_IMODE(st.st_mode) == 0o700, "状态父目录 0700")


def test_git_dir():
    print("真 .git 目录被拒；.git 指针被改审计能发现")
    proj = TMP / "git_proj"
    (proj / ".git").mkdir(parents=True)
    with S.acquire() as slot:
        e = None
        try:
            S.build([str(FAKE_BIN)], "workspace-write", proj, slot)
        except S.SandboxInitError as ex:
            e = str(ex)
        check(e is not None and "worktree" in e and "separate-git-dir" in e, f"build：真 .git 目录 → SandboxInitError：{e}")
        cmd, env = S.build([str(FAKE_BIN)], "read-only", proj, slot)
        check(bool(cmd), "只读模式不管 .git 目录")
    schema = {"type": "object", "required": ["ok"], "properties": {"ok": {"type": "boolean"}}}
    plan({"structured_output": {"ok": True}})
    clear_markers()
    ag = {"cwd": proj, "allowed_tools": [], "timeout": 60, "max_turns": 5, "venv": False, "mcp_tools": [],
          "sandbox": "workspace-write"}
    e = None
    try:
        L.submit_call("改", None, "cli:agy/gemini-4-neon", schema, agentic=ag)
    except L.SandboxInitError as ex:
        e = str(ex)
    check(e is not None and ".git" in e and not markers(), f"llm_router workspace-write：SandboxInitError，假 agy 没起：{e}")
    # 指针文件：允许，跑完核对
    proj2 = TMP / "ptr_proj"
    proj2.mkdir()
    (proj2 / ".git").write_text("gitdir: /somewhere/else\n")
    before = S.snapshot(proj2)
    rc, res, err, _ = run_direct("workspace-write", proj2, [("write", str(proj2 / ".git"))])
    probs = S.audit(before)
    check(op(res, 0) == "ok" and any(".git" in p for p in probs), f"运行中改了 .git 指针：审计报出来（Landlock 拦不住）：{probs}")
    # 原件被改（模拟外部改动）审计能发现
    inst = cli / "installation_id"
    if not inst.exists():
        inst.write_text("fake-installation")
    before = S.snapshot(proj2)
    os.utime(inst, ns=(time.time_ns(), time.time_ns() + 5_000_000_000))
    probs = S.audit(before)
    check(any("installation_id" in p for p in probs) and not any("fake-installation" in p for p in probs),
          f"原件修改时间变了：审计报出来，只报路径不带内容：{probs}")
    # 令牌被沙箱外的 agy 正常重写（每次启动都会）：不算问题，不误报
    before = S.snapshot(proj2)
    os.utime(TOKEN, ns=(time.time_ns(), time.time_ns() + 9_000_000_000))
    probs = S.audit(before)
    check(not any("antigravity-oauth-token" in p for p in probs), f"令牌被外部重写不误报：{probs}")
    # 祖先目录里多了文件
    anc = TMP / "anc" / "proj"
    anc.mkdir(parents=True)
    before = S.snapshot(anc)
    time.sleep(0.01)
    (TMP / "anc" / "dropped.txt").write_text("x")
    probs = S.audit(before)
    check(any("dropped.txt" in p for p in probs), f"cwd 祖先目录新增文件：审计报出来：{probs}")


class _Inner:
    def __init__(self):
        self.calls = []
        self.model = None

    def chat(self, prompt, system=None, temperature=None, model=None, **kw):
        self.calls.append(model)
        return "fallback-answer"


class _RC(L.RouterClient):
    def _plan(self, model, needs=()):
        return [(L._BACKENDS["agy"], "gemini-4-neon", "cli:agy/gemini-4-neon"), (None, "fb-model", "fallback")]


def test_init_failure():
    print("放行路径不存在：SandboxInitError，假 agy 没执行，不 fallback")
    wd = TMP / "initf"
    wd.mkdir()
    with S.acquire() as slot:
        clear_markers()
        cmd, env = S.build([str(FAKE_BIN)], "read-only", wd, slot, extra_rw=(str(TMP / "no_such_dir"),))
        plan({})
        p = subprocess.run(cmd, cwd=str(wd), env=env, capture_output=True, text=True, timeout=30)
    check(p.returncode == 126 and S.is_init_failure(p.returncode, p.stderr) and not p.stdout and not markers(),
          f"包装器：退出码 126 + LANDLOCK_INIT_FAILED，假 agy 没被执行：{p.stderr.strip()[:120]}")

    orig_build = S.build

    def bad_build(argv, mode, cwd, slot, **kw):
        kw["extra_rw"] = tuple(kw.get("extra_rw") or ()) + (str(TMP / "no_such_dir"),)
        return orig_build(argv, mode, cwd, slot, **kw)
    inner = _Inner()
    rc = _RC(inner)
    S.build = bad_build
    clear_markers()
    try:
        e = None
        try:
            rc.chat("hi", model="cli:agy/gemini-4-neon")
        except L.SandboxInitError as ex:
            e = str(ex)
        check(e is not None and "LANDLOCK_INIT_FAILED" in e, f"RouterClient.chat 抛 SandboxInitError：{e}")
        check(inner.calls == [] and not markers(), "没有 fallback 到内层，假 agy 没被执行")
        # submit_call 也一样，而且不计入重试（只起一次包装器）
        schema = {"type": "object", "properties": {"ok": {"type": "boolean"}}}
        plan({"structured_output": {"ok": True}})
        logs_before = set((TMP / "agy_logs").glob("*_try*.jsonl"))
        e = None
        try:
            L.submit_call("x", None, "cli:agy/gemini-4-neon", schema, max_tries=3)
        except L.SandboxInitError as ex:
            e = str(ex)
        tries = set((TMP / "agy_logs").glob("*_try*.jsonl")) - logs_before
        check(e is not None and len(tries) == 1 and not markers(),
              f"submit_call：SandboxInitError，只试了一次、不重交：{len(tries)} 次")
        # stream 也不 fallback
        e = None
        try:
            list(rc._stream("cli:agy/gemini-4-neon", lambda b, m: iter([b.chat("hi", model=m)]),
                            lambda m: iter(["fb"])))
        except L.SandboxInitError as ex:
            e = str(ex)
        check(e is not None and inner.calls == [], "_stream 遇到 SandboxInitError 也不 fallback")
    finally:
        S.build = orig_build
    # 对照：普通 BackendError（agy 退出码 1）仍会 fallback
    plan({"rc": 1})
    inner2 = _Inner()
    out = _RC(inner2).chat("hi", model="cli:agy/gemini-4-neon")
    check(out == "fallback-answer" and inner2.calls == ["fb-model"], "对照：普通 BackendError 仍按原样 fallback")


def wait_job(jid, timeout=60):
    return agbatch.wait(jid, timeout=timeout, every=0.2)


def test_agbatch():
    print("agbatch：sandbox_init_failed、Landlock 生效、share 续接同槽位")
    gproj = TMP / "git_proj"
    j = agbatch.submit(["改个文件"], cwd=str(gproj), permission_mode="acceptEdits", preamble=False)
    check(any(".git" in w for w in j["warnings"]), "提交时就提示真 .git 目录会被拒", j["warnings"])
    d = wait_job(j["job_id"])
    t = d["tasks"][0]
    check(t["status"] == "sandbox_init_failed" and "worktree" in t["error"] and d["status"] == "failed",
          f"真 .git 目录 + acceptEdits → sandbox_init_failed：{t['status']} {t['error'][:80]}")

    # 退出码 126 路径：进程内直接跑 _run_one，build 加一个不存在的放行路径
    orig_build = S.build

    def bad_build(argv, mode, cwd, slot, **kw):
        kw["extra_rw"] = (str(TMP / "no_such_dir"),)
        return orig_build(argv, mode, cwd, slot, **kw)
    jd = TMP / "jobs" / "manual"
    jd.mkdir(parents=True, exist_ok=True)
    work = TMP / "manual_work"
    work.mkdir(exist_ok=True)
    dd = {"id": "manual", "cwd": str(work), "warnings": [], "mode": "isolated",
          "options": {"model": None, "timeout": 30, "concurrency": 1, "permission_mode": "readonly",
                      "allowed_commands": [], "preamble": False, "effort": None}}
    tt = {"prompt": "x", "model": None, "effort": None}
    S.build = bad_build
    clear_markers()
    try:
        agbatch._run_one(dd, tt)
    finally:
        S.build = orig_build
    check(tt.get("status") == "sandbox_init_failed" and "LANDLOCK_INIT_FAILED" in tt.get("error", "") and not markers(),
          f"包装器退出码 126 → sandbox_init_failed（先于通用 error），假 agy 没起：{tt.get('status')} {tt.get('error', '')[:90]}")

    # acceptEdits：cwd 可写、上一级不可写
    ws = TMP / "agb_ws" / "proj"
    ws.mkdir(parents=True)
    plan({"ops": [("write", str(ws / "hello.txt")), ("write", str(ws.parent / "up.txt"))]})
    j = agbatch.submit(["写 hello.txt"], cwd=str(ws), permission_mode="acceptEdits", preamble=False)
    d = wait_job(j["job_id"])
    t = d["tasks"][0]
    res = json.loads(t["output"]) if t["status"] == "done" else {}
    check(t["status"] == "done" and op(res, 0) == "ok" and (ws / "hello.txt").exists()
          and denied(op(res, 1)) and not (ws.parent / "up.txt").exists(),
          f"acceptEdits：cwd 能写、上一级写失败：{t['status']} {res.get('ops')} {t.get('error')}")
    check(t.get("sandbox", {}).get("mode") == "workspace-write" and not t.get("audit"), "任务记了沙箱模式，审计干净")
    # readonly：cwd 不可写
    plan({"ops": [("write", str(ws / "ro.txt"))]})
    d = wait_job(agbatch.submit(["看看"], cwd=str(ws), preamble=False)["job_id"])
    t = d["tasks"][0]
    res = json.loads(t["output"]) if t["status"] == "done" else {}
    check(t["status"] == "done" and denied(op(res, 0)) and not (ws / "ro.txt").exists(),
          f"readonly：写 cwd 被 Landlock 拒：{res.get('ops')}")
    # share：续接回到同一槽位（先把 slot-0 占着，第一条落在别的槽位，第二条要回到它）
    plan({"ops": [], "conversation_id": "conv-share-1"})
    hold = S.acquire()
    try:
        d = wait_job(agbatch.submit(["一", "二"], cwd=str(ws), mode="share", preamble=False)["job_id"])
    finally:
        hold.release()
    t1, t2 = d["tasks"]
    check(t1["status"] == "done" and t2["status"] == "done"
          and t1["sandbox"]["slot"] == t2["sandbox"]["slot"] != hold.name
          and "--conversation" in t2["cmd"], f"share 续接走同一槽位：{t1.get('sandbox')} {t2.get('sandbox')}")
    text = agbatch.describe()
    check("Landlock" in text and "sandbox_init_failed" in text and "separate-git-dir" in text and "worktree" in text,
          "describe 写明沙箱和「真 .git 目录会被拒」的指引")


def test_slots():
    print("槽位：独立任务不同槽位，续会话回原槽位")
    a = S.acquire()
    b = S.acquire()
    check(a.idx != b.idx, f"两个独立任务同时拿到不同槽位：{a.name} {b.name}")
    S.record("conv-resume-1", b)
    bname = b.name
    a.release()
    b.release()
    with S.acquire("conv-resume-1") as c:
        check(c.name == bname, f"续会话回到原槽位（{bname}），不拿第一个空闲的：{c.name}")
    hold = S.acquire("conv-resume-1")
    t0 = time.time()
    e = None
    try:
        S.acquire("conv-resume-1", resume_wait=1)
    except S.SandboxInitError as ex:
        e = str(ex)
    hold.release()
    check(e is not None and "不换槽位" in e and time.time() - t0 >= 1, f"原槽位被占：等一会再报错，不换槽位：{e}")
    held = [S.acquire() for _ in range(S.slot_count())]
    e = None
    try:
        S.acquire(free_wait=0.5)
    except S.SandboxInitError as ex:
        e = str(ex)
    for h in held:
        h.release()
    check(e is not None and "全忙" in e, f"槽位全忙：短暂等待后 SandboxInitError：{e}")
    idx = json.loads((SBX / "index.json").read_text())
    check(idx["conversations"]["conv-resume-1"]["slot"] == int(bname.split("-")[1]), "index.json 记了会话 → 槽位")
    # llm_router 同会话重交：同一槽位
    schema = {"type": "object", "required": ["n"], "properties": {"n": {"type": "integer", "minimum": 5}}}
    plan({"structured_output": {"n": 1}, "conversation_id": "conv-retry-9"})
    e = None
    try:
        L.submit_call("x", None, "cli:agy/gemini-4-neon", schema, max_tries=2)
    except L.BackendError as ex:
        e = str(ex)
    u = L.LAST_USAGE["value"]
    check(e and "交错 2 次" in e and u.get("sandbox", {}).get("slot") and u["calls"] == 2,
          f"同会话重交在同一槽位里：{u.get('sandbox')}")
    check(S.slot_of("conv-retry-9") == int(u["sandbox"]["slot"].split("-")[1]), "重交的会话记到同一槽位")


def main():
    abi = 0
    try:
        from tools import landlock_exec
        abi = landlock_exec.abi_version()
    except Exception:
        pass
    if abi < 3:
        print(f"SKIP：内核 Landlock ABI={abi} < 3")
        return 0
    try:
        test_workspace_write()
        test_readonly_and_venv()
        test_links_and_failclosed()
        test_git_dir()
        test_init_failure()
        test_slots()
        test_agbatch()
    finally:
        shutil.rmtree(TMP, ignore_errors=True)
    print(f"\n通过 {PASS}，失败 {FAIL}")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
