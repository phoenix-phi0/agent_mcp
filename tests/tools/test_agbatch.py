# -*- coding: utf-8 -*-
"""tools/agbatch.py：参数校验、settings 权限文件、续接、并发、超时被杀、取消、
输出截断、软拒绝、tokens、cwd 校验。

    cd /workspace/agent_mcp && .venv/bin/python tests/tools/test_agbatch.py

执行端换成假的 agy（下面的 FAKE，路径走 AGBATCH_AGY），不联网、不花钱。
输出照 agy -p --output-format stream-json 的 NDJSON（init / step_update / result）。

AGBATCH_LIVE=1 时另外用真 agy 跑两条（readonly 下写文件应失败、acceptEdits 下应成功），
默认跳过并打印 SKIP。
"""

import atexit
import json
import os
import shutil
import signal
import stat
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

TMP = Path(tempfile.mkdtemp(prefix="agbatch_"))
# agy 经 Landlock 写沙箱起（tools/agy_sandbox.py）：状态父目录放在 TMP 外（不能和 cwd=TMP 互相包含）。
# 假 agy 只能写自己槽位的状态根，调用记录写在 $HOME/.gemini/antigravity-cli/calls.jsonl，calls() 汇总所有槽位
SBX = Path(tempfile.mkdtemp(prefix="agbatch_sbx_"))
os.environ["AGY_SANDBOX_DIR"] = str(SBX)

FAKE = f"""#!{sys.executable}
import json, os, sys, time, uuid
a = sys.argv[1:]
prompt = None
for i, x in enumerate(a):
    if x in ("-p", "--print") and i + 1 < len(a):
        prompt = a[i + 1]
        break
    if x.startswith("-p=") or x.startswith("--print="):
        prompt = x.split("=", 1)[1]
        break
def opt(k):
    return a[a.index(k) + 1] if k in a and a.index(k) + 1 < len(a) else None
conv = opt("--conversation")
sfile = opt("--settings")
settings = None
if sfile:
    with open(sfile, encoding="utf-8") as f:
        settings = json.load(f)
t0 = time.time()
with open(os.path.join(os.environ["HOME"], ".gemini", "antigravity-cli", "calls.jsonl"), "a",
          encoding="utf-8") as f:
    f.write(json.dumps({{"prompt": prompt, "conv": conv, "argv": a, "cwd": os.getcwd(),
                         "settings": settings, "stdin_tty": os.isatty(0),
                         "t0": t0}}, ensure_ascii=False) + "\\n")
p = prompt or ""
if "SLEEP2" in p:
    time.sleep(2)
elif "SLEEP" in p:
    time.sleep(30)
cid = conv or str(uuid.uuid4())
def emit(obj):
    print(json.dumps(obj, ensure_ascii=False), flush=True)
emit({{"event": "init", "conversation_id": cid,
      "init": {{"cwd": os.getcwd(), "tools": ["write_file"], "permission_mode": "request-review"}}}})
emit({{"event": "step_update", "step_update": {{"conversation_id": cid, "step_index": 0,
      "state": "DONE", "step_type": "user_input"}}}})
emit({{"event": "step_update", "step_update": {{"conversation_id": cid, "step_index": 1,
      "state": "ACTIVE", "step_type": "tool", "tool_name": "list_dir"}}}})
emit({{"event": "step_update", "step_update": {{"conversation_id": cid, "step_index": 1,
      "state": "DONE", "step_type": "tool", "tool_name": "list_dir"}}}})
if "RC3" in p:
    sys.stderr.write("boom")
    sys.exit(3)
if "STATUSERR" in p:
    emit({{"event": "result", "result": {{"conversation_id": cid, "status": "ERROR",
          "response": "", "error": "模型不可用", "num_turns": 1}}}})
    sys.exit(0)
denied_line = ('jetski: no output produced — a tool required the "command" permission that '
               'headless mode cannot prompt for, so it was auto-denied. Add an allow-rule ...')
if "EMPTYDENY" in p:
    sys.stderr.write(denied_line + "\\n")
    emit({{"event": "result", "result": {{"conversation_id": cid, "status": "SUCCESS",
          "response": "", "num_turns": 1}}}})
    sys.exit(0)
if "DENYOK" in p:
    sys.stderr.write(denied_line + "\\n")
if "TOPLEVEL" in p:
    emit({{"event": "result", "conversation_id": cid, "status": "SUCCESS",
          "response": "顶层：ok", "num_turns": 1,
          "usage": {{"input_tokens": 1, "output_tokens": 2, "thinking_tokens": 3,
                    "cache_read_tokens": 4, "total_tokens": 3}}}})
    sys.exit(0)
text = "X" * 150000 if "BIG" in p else "答：" + p[-40:]
emit({{"event": "result", "result": {{"conversation_id": cid, "status": "SUCCESS",
      "response": text, "duration_seconds": 0.1, "num_turns": 1,
      "usage": {{"input_tokens": 10, "output_tokens": 5, "thinking_tokens": 2,
                "cache_read_tokens": 4, "total_tokens": 15}}}}}})
"""

fake = TMP / "agy"
fake.write_text(FAKE, encoding="utf-8")
fake.chmod(fake.stat().st_mode | stat.S_IXUSR)


def _cmd_has(p, s):
    try:
        return s in (p / "cmdline").read_bytes().decode("utf-8", "replace")
    except OSError:
        return False


def _cleanup():
    """假 agy 在自己的进程组里，执行器被杀掉时它还在睡。先杀掉再删临时目录。"""
    for p in Path("/proc").iterdir():
        if p.name.isdigit() and _cmd_has(p, str(fake)):
            try:
                os.kill(int(p.name), signal.SIGKILL)
            except OSError:
                pass
    shutil.rmtree(TMP, ignore_errors=True)
    shutil.rmtree(SBX, ignore_errors=True)


atexit.register(_cleanup)

REAL_AGY = os.environ.get("AGBATCH_AGY") or shutil.which("agy") \
    or str(Path.home() / ".local" / "bin" / "agy")
os.environ["AGBATCH_HOME"] = str(TMP / "jobs")
os.environ["AGBATCH_AGY"] = str(fake)

from tools import agbatch    # noqa: E402

PASS = FAIL = 0


def check(cond, msg, extra=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("  ✓ " + msg)
    else:
        FAIL += 1
        print("  ✗ " + msg + (f"：{extra}" if extra else ""))


def _logs():
    return list(SBX.glob("slot-*/home/.gemini/antigravity-cli/calls.jsonl"))


def clear_log():
    for f in _logs():
        f.unlink(missing_ok=True)


def calls():
    out = []
    for f in _logs():
        out += [json.loads(l) for l in f.read_text(encoding="utf-8").splitlines() if l.strip()]
    return sorted(out, key=lambda c: c["t0"])


def raises(fn, *a, **k):
    try:
        fn(*a, **k)
    except agbatch.AGBatchError as e:
        return str(e)
    return None


def arg(c, k):
    return c["argv"][c["argv"].index(k) + 1] if k in c["argv"] else None


def run(tasks, **k):
    clear_log()
    k.setdefault("cwd", str(TMP))
    j = agbatch.submit(tasks, **k)
    d = agbatch.wait(j["job_id"], timeout=40, every=0.2)
    return d, calls()


def by_prompt(cs):
    return sorted(cs, key=lambda c: c["prompt"])


def main():
    print("参数检查")
    check(raises(agbatch.submit, []), "空列表报错")
    check(raises(agbatch.submit, ["x"] * 11), "超过 10 条报错")
    check(raises(agbatch.submit, ["x"], mode="both"), "mode 不对报错")
    check(raises(agbatch.submit, [{"no": 1}]), "字典缺 prompt 报错")
    check(raises(agbatch.submit, ["x"], concurrency=9), "并发超上限报错")
    check(raises(agbatch.submit, ["x"], concurrency=0), "并发 0 报错")
    check(raises(agbatch.submit, ["x"], permission_mode="all"), "permission_mode 不对报错")
    for pm in ("bypassPermissions", "danger-full-access", "full-auto",
               "dangerously-skip-permissions", "auto", "plan"):
        e = raises(agbatch.submit, ["x"], permission_mode=pm)
        check(e and "不收" in e, f"不收 {pm}，并说明理由", e)
    check(raises(agbatch.submit, ["x"], effort="turbo"), "effort 不对报错")
    check(raises(agbatch.submit, ["x"], effort="minimal"), "agy 没有 minimal，报错")
    check(raises(agbatch.submit, ["x"], allowed_commands="ls"), "allowed_commands 是字符串报错")
    check(raises(agbatch.submit, ["x"], allowed_commands=["ls\nrm"]), "allowed_commands 多行报错")
    check(raises(agbatch.submit, ["x"], timeout=0), "timeout 0 报错")
    check(raises(agbatch.status, "nope"), "查不存在的任务报错")

    print("模型名")
    check(raises(agbatch.submit, ["x"], model="a b", cwd=str(TMP)), "模型名有空格报错")
    check(raises(agbatch.submit, [{"prompt": "x", "model": "bad/name"}], cwd=str(TMP)),
          "单条 model 写错也报错")

    print("cwd 校验")
    check(raises(agbatch.submit, ["x"], cwd=str(Path.home())), "不收家目录")
    check(raises(agbatch.submit, ["x"], cwd="/"), "不收 /")
    check(raises(agbatch.submit, ["x"], cwd="~/x"), "不收 ~")
    check(raises(agbatch.submit, ["x"], cwd=str(TMP / "不存在")), "不收不存在的目录")

    print("提交、跑完、readonly 的命令行和 settings")
    d, cs = run(["一", "二"], name="基本", model="gemini-4-neon-medium", effort="低")
    check(d["status"] == "done", "整批 done", d["status"])
    check([t["output"][-1:] for t in d["tasks"]] == ["一", "二"], "输出按顺序",
          [t["output"][-10:] for t in d["tasks"]])
    t = d["tasks"][0]
    check(t["tokens"] == {"input": 10, "output": 5, "thinking": 2, "cache_read": 4}
          and t["cost_usd"] is None and t["rc"] == 0 and t["session_id"],
          "tokens / 不估算费用 / rc / conversation_id", t)
    check(t["tool_steps"] == 1, "tool 步骤记数（同一 step_index 只算一次）", t["tool_steps"])
    check(t["seconds"] is not None and t["denied"] == [], "记了秒数，没有 denied")
    c = by_prompt(cs)[0]
    check(c["argv"][0] == "-p" and arg(c, "--output-format") == "stream-json"
          and arg(c, "--print-timeout") == "600s" and arg(c, "--model") == "gemini-4-neon-medium"
          and arg(c, "--effort") == "low",
          "-p … --output-format stream-json --print-timeout 600s --model --effort", c["argv"])
    check("--mode" not in c["argv"] and "--conversation" not in c["argv"],
          "readonly 不传 --mode；isolated 不带 --conversation")
    check(not any("dangerously" in x for x in c["argv"]), "没有 --dangerously-skip-permissions")
    sf = arg(c, "--settings")
    check(sf and Path(sf).name.startswith("task_") and sf.endswith(".settings.json")
          and str(TMP / "jobs") in sf, "settings 文件在任务目录 task_<n>.settings.json", sf)
    perms = (c["settings"] or {}).get("permissions") or {}
    check("write_file(*)" in perms.get("deny", []), "readonly：deny write_file(*)", perms)
    check(all(x in perms.get("deny", []) for x in agbatch.ALWAYS_DENY)
          and "command(sudo)" in perms["deny"] and "command(rm -rf)" in perms["deny"]
          and "command(regex:curl .*)" in perms["deny"] and "write_file(.git/)" in perms["deny"]
          and "write_file(/root/.gemini)" in perms["deny"]
          and "read_file(/root/.config/agent_mcp)" in perms["deny"],
          "总是 deny 的都在", perms.get("deny"))
    check(not any(x.startswith("command(") for x in perms.get("allow", [])),
          "没传 allowed_commands 就不放任何命令", perms.get("allow"))
    check(c["prompt"].startswith(agbatch.PREAMBLE.format(timeout=600)[:20])
          and c["prompt"].endswith("一") and "600 秒" in c["prompt"],
          "preamble 拼在提示词前面，带上单条秒数")
    check(c["cwd"] == str(TMP) and c["stdin_tty"] is False, "在指定 cwd 里跑、stdin 不是终端")
    low = agbatch.PREAMBLE.lower()
    check("key" not in low and "sk-" not in low and "token" not in low, "preamble 不含 key")
    check(any("--settings" in x for x in d["cmd"]) and "<提示词>" in " ".join(d["cmd"])
          and "<前置说明>" in " ".join(d["cmd"]),
          "job 级 cmd 展示（占位符没被 preamble 挤出截断范围）", d["cmd"])
    warned = agbatch.submit(["创建一个文件"], cwd=str(TMP))
    agbatch.wait(warned["job_id"], timeout=20, every=0.2)
    check(warned["permission_mode"] == "readonly"
          and any("acceptEdits" in w for w in warned["warnings"]),
          "看着要写文件就警告，仍是只读", warned["warnings"])

    print("acceptEdits / allowed_commands / 关 preamble / 不传模型和 effort")
    d, cs = run(["甲"], permission_mode="acceptEdits", preamble=False, effort=None,
                model=None, allowed_commands=["ls", "git status"], timeout=120)
    c = cs[0]
    perms = c["settings"]["permissions"]
    check(arg(c, "--mode") == "accept-edits", "acceptEdits → --mode accept-edits", c["argv"])
    check(f"write_file({TMP})" in perms["allow"] and "write_file(*)" not in perms["deny"],
          "acceptEdits：allow write_file(cwd)，不 deny write_file(*)", perms)
    check("command(ls)" in perms["allow"] and "command(git status)" in perms["allow"],
          "allowed_commands 进 allow", perms["allow"])
    check(all(x in perms["deny"] for x in agbatch.ALWAYS_DENY), "acceptEdits 也有总是 deny 的")
    check("--model" not in c["argv"] and "--effort" not in c["argv"]
          and arg(c, "--print-timeout") == "120s", "不传 model/effort 就不带；timeout 进 --print-timeout",
          c["argv"])
    check(c["prompt"] == "甲", "preamble=False 时提示词原样")
    check("<提示词>" in d["cmd"] and "<前置说明>" not in " ".join(d["cmd"]),
          "preamble=False 时 job 级 cmd 只有 <提示词> 占位", d["cmd"])
    check(not any("dangerously" in x for x in c["argv"]), "acceptEdits 也没有 --dangerously-skip-permissions")
    d, cs = run(["乙"], allowed_commands=["ls"])
    perms = cs[0]["settings"]["permissions"]
    check("command(ls)" in perms["allow"] and "write_file(*)" in perms["deny"],
          "readonly + allowed_commands：命令放行、写仍拒")

    print("提示词以 - 开头")
    d, cs = run(["-n 别当成选项"], preamble=False)
    c = cs[0]
    check(c["argv"][0] == "-p=-n 别当成选项" and c["prompt"] == "-n 别当成选项"
          and d["tasks"][0]["status"] == "done", "写成 -p=<文本>", c["argv"][:2])
    d, cs = run(["-n 有 preamble"])
    check(cs[0]["argv"][0] == "-p" and cs[0]["prompt"].endswith("-n 有 preamble"),
          "有 preamble 时不以 - 开头，照常 -p <文本>")

    print("默认 cwd：任务目录下的空目录")
    clear_log()
    j = agbatch.submit(["x"])
    agbatch.wait(j["job_id"], timeout=30, every=0.2)
    c = calls()[0]
    check(c["cwd"] == str(TMP / "jobs" / j["job_id"] / "work") and not any(Path(c["cwd"]).iterdir()),
          "不传 cwd 用空目录 work/", c["cwd"])
    jd = TMP / "jobs" / j["job_id"]
    check((jd / "task_1.raw.jsonl").read_text().count('"event"') >= 3
          and (jd / "task_1.stderr.log").exists(), "原始事件和 stderr 存盘")

    print("share：后一条 --conversation 接前一条，失败后断开")
    d, cs = run(["甲", "乙 STATUSERR", "丙", "丁"], mode="share", concurrency=3)
    t = d["tasks"]
    check(cs[0]["conv"] is None and cs[1]["conv"] == t[0]["session_id"],
          "第二条带上一条的 --conversation")
    check(t[1]["status"] == "error" and "模型不可用" in t[1]["error"]
          and "ERROR" in t[1]["error"], "status=ERROR 记 error（带 error 文本）", t[1])
    check(cs[2]["conv"] is None, "前一条失败，下一条不带 --conversation")
    check(cs[3]["conv"] == t[2]["session_id"], "之后接着续")
    check(d["status"] == "partial", "有成有败 partial", d["status"])

    print("退出码非 0")
    d, cs = run(["RC3"])
    t = d["tasks"][0]
    check(t["status"] == "error" and t["rc"] == 3 and "boom" in t["stderr"]
          and "退出码 3" in t["error"] and d["status"] == "failed", "记 rc 和 stderr 摘要", t)

    print("软拒绝")
    d, cs = run(["EMPTYDENY"])
    t = d["tasks"][0]
    check(t["status"] == "error" and "没有输出" in t["error"] and t["denied"]
          and "auto-denied" in t["denied"][0] and len(t["denied"][0]) <= 300,
          "空 response + stderr auto-denied → error，denied 有内容", t)
    d, cs = run(["DENYOK"])
    t = d["tasks"][0]
    check(t["status"] == "done" and t["denied"] and t["output"],
          "有 denied 但有 response → done，denied 保留", t)

    print("result 内容在顶层")
    d, cs = run(["TOPLEVEL"])
    t = d["tasks"][0]
    check(t["status"] == "done" and t["output"] == "顶层：ok"
          and t["tokens"] == {"input": 1, "output": 2, "thinking": 3, "cache_read": 4},
          "顶层 result 也认", t)

    print("解析 tool 权限错误")
    r = agbatch._parse("\n".join(json.dumps(e) for e in [
        {"event": "step_update", "step_update": {"step_index": 2, "state": "ACTIVE",
                                                 "step_type": "tool", "tool_name": "write_file"}},
        {"event": "step_update", "step_update": {"step_index": 2, "state": "ERROR",
                                                 "step_type": "tool", "tool_name": "write_file",
                                                 "tool_info": {"error": {"message":
                                                     "permission check failed for write_file: denied"}}}},
        {"event": "result", "result": {"status": "SUCCESS", "response": "r",
                                       "denied_actions": [{"action": "command"}]}},
    ]))
    check(r["tool_steps"] == 1 and len(r["denied"]) == 2, "tool 权限错误和 denied_actions 进 denied", r)

    print("输出截断")
    d, cs = run(["BIG"])
    out = d["tasks"][0]["output"]
    check("还有" in out and len(out) < 700, "status 默认预览截断", len(out))
    full = agbatch.status(d["id"], full=True)["tasks"][0]["output"]
    check(len(full) < 150000 and "已截断" in full and len(full) > agbatch.MAX_OUTPUT,
          "full 返回存盘截断后的全文", len(full))

    print("并发")
    t0 = time.time()
    d, cs = run(["SLEEP2 a", "SLEEP2 b", "SLEEP2 c"], concurrency=3)
    el = time.time() - t0
    starts = sorted(c["t0"] for c in cs)
    check(d["status"] == "done" and starts[-1] - starts[0] < 1.5, "3 条几乎同时开始",
          starts[-1] - starts[0])
    check(el < 5.5, "总耗时远小于串行 6 秒", el)
    check([t["output"][-8:] for t in d["tasks"]] == ["SLEEP2 a", "SLEEP2 b", "SLEEP2 c"],
          "输出对应各自的提示词")
    d, cs = run(["SLEEP2 a", "SLEEP2 b"], concurrency=1)
    starts = sorted(c["t0"] for c in cs)
    check(starts[1] - starts[0] >= 1.9, "concurrency=1 顺序跑", starts[1] - starts[0])

    print("超时被杀")
    d, cs = run(["SLEEP", "后面照跑"], timeout=1)
    t = d["tasks"]
    check(t[0]["status"] == "timeout" and t[0]["seconds"] < 15, "超时那条记 timeout", t[0])
    check(arg(cs[0], "--print-timeout") == "1s", "--print-timeout 跟着 timeout")
    check(t[1]["status"] == "done", "之后接着跑", t[1]["status"])
    time.sleep(0.3)
    check(not [p for p in Path("/proc").iterdir()
               if p.name.isdigit() and _cmd_has(p, str(fake)) and _cmd_has(p, "SLEEP")],
          "假 agy 进程已被杀掉")

    print("取消")
    clear_log()
    j = agbatch.submit(["SLEEP 一", "SLEEP 二"], cwd=str(TMP), concurrency=2)
    for _ in range(80):
        if agbatch.status(j["job_id"])["tasks"][0]["status"] == "running" and len(calls()) >= 2:
            break
        time.sleep(0.1)
    pid = agbatch.status(j["job_id"])["pid"]
    r = agbatch.cancel(j["job_id"])
    d = agbatch.status(j["job_id"])
    check(r["status"] == "cancelled" and d["status"] == "cancelled", "状态是 cancelled", d["status"])
    check({t["status"] for t in d["tasks"]} == {"cancelled"}, "没跑完的都标 cancelled",
          [t["status"] for t in d["tasks"]])
    try:
        os.kill(pid, 0)
        alive = True
    except ProcessLookupError:
        alive = False
    check(not alive, "执行器进程已经没了")
    time.sleep(0.5)
    check(not [p for p in Path("/proc").iterdir()
               if p.name.isdigit() and _cmd_has(p, str(fake)) and _cmd_has(p, "SLEEP")],
          "正在跑的 agy 子进程也被杀")
    check(agbatch.status(j["job_id"])["status"] == "cancelled", "执行器没有回头把状态盖掉")
    check(agbatch.cancel(j["job_id"]).get("note") == "已经结束了", "重复取消不报错")

    print("acceptEdits 的写范围：逐项 deny 祖先目录里的其他项")
    base = TMP / "scope"
    wcwd = base / "mid" / "work"
    # 真 .git 目录在写沙箱下会被拒（sandbox_init_failed），这里用 separate-git-dir 的指针文件
    wcwd.mkdir(parents=True)
    (wcwd / ".git").write_text(f"gitdir: {base / 'gitdir'}\n")
    (base / "other_dir").mkdir()
    (base / "other.txt").write_text("x")
    (base / "mid" / "sib.txt").write_text("x")
    d, cs = run(["写点东西"], cwd=str(wcwd), permission_mode="acceptEdits")
    check(d["tasks"][0]["status"] == "done" and len(cs) == 1, "cwd/.git 是指针文件：acceptEdits 照常跑",
          d["tasks"][0].get("error"))
    perms = (cs[0]["settings"] or {}).get("permissions") or {}
    dn = perms.get("deny", [])
    check(f"write_file({base / 'other.txt'})" in dn and f"write_file({base / 'other_dir'})" in dn
          and f"write_file({base / 'mid' / 'sib.txt'})" in dn,
          "祖先目录里的兄弟项都被 deny", [x for x in dn if "scope" in x])
    check(f"write_file({wcwd})" not in dn and f"write_file({base / 'mid'})" not in dn
          and f"write_file({base})" not in dn,
          "cwd 自己和通往 cwd 的路径没被 deny")
    check(f"write_file({wcwd / '.git'})" in dn, "cwd/.git 被 deny")
    check(f"write_file({wcwd})" in perms.get("allow", []) and "write_file(*)" not in dn
          and all(x in dn for x in agbatch.ALWAYS_DENY)
          and arg(cs[0], "--mode") == "accept-edits",
          "仍 allow write_file(cwd)、带 --mode accept-edits、ALWAYS_DENY 都在、没有 deny write_file(*)")
    # 上限：在自己建的目录树里测（top=tree，只看到这一级，和机器上 /tmp 有多少项无关）
    tree = TMP / "tree"
    tcwd = tree / "a" / "b" / "cwd"
    tcwd.mkdir(parents=True)
    (tree / "a" / "b" / "s1").write_text("x")
    (tree / "a" / "b" / "s2").mkdir()
    (tree / "a" / "x").write_text("x")
    for n in ("w", "y", "z"):
        (tree / n).write_text("x")
    allp = {str(tree / "a" / "b" / "s1"), str(tree / "a" / "b" / "s2"), str(tree / "a" / "x"),
            str(tree / "w"), str(tree / "y"), str(tree / "z")}
    for cap in (600, 6):
        warns = []
        got = agbatch.write_scope_deny(tcwd, warns, cap=cap, top=tree)
        check(warns == [] and set(x[len("write_file("):-1] for x in got[1:]) == allp
              and got[0] == f"write_file({tcwd / '.git'})",
              f"没超上限（6 项，上限 {cap}）就没有 warning，6 项全 deny", (got, warns))
    warns = []
    got = agbatch.write_scope_deny(tcwd, warns, cap=5, top=tree)
    gotp = [x[len("write_file("):-1] for x in got[1:]]
    check(len(gotp) == 5 and len(warns) == 1 and "超过上限 5" in warns[0]
          and warns[0].startswith(agbatch.SCOPE_WARN),
          "超过上限：只 deny 上限条，并记一条 warning", (got, warns))
    check(str(tree / "a" / "x") in gotp and str(tree / "a" / "b" / "s1") in gotp
          and str(tree / "z") not in gotp and f"{tree} 里 1 项" in warns[0] and "z" in warns[0],
          "超上限时项少的级别整级 deny，warning 写清哪个目录哪几项没 deny", warns)
    s = agbatch.write_scope(tcwd, cap=5, top=tree)
    check(s["total"] == 6 and s["uncovered"] == [{"dir": str(tree), "count": 1, "sample": ["z"]}],
          "write_scope 返回总数和没覆盖的明细", s)
    # 已被 ALWAYS_DENY 盖住的不重复列（合并）
    old_ad = agbatch.ALWAYS_DENY
    try:
        agbatch.ALWAYS_DENY = old_ad + [f"write_file({tree / 'y'})"]
        ps, total = agbatch.sibling_paths(tcwd, top=tree)
        check(str(tree / "y") not in ps and total == 5, "已被总是 deny 盖住的项不再逐项列", (ps, total))
    finally:
        agbatch.ALWAYS_DENY = old_ad
    # 端到端：某一级 650 项（自己建的，一定超 600）→ submit 返回和 status 里都有 warning
    big = TMP / "big"
    bcwd = big / "cwd"
    bcwd.mkdir(parents=True)
    for i in range(650):
        (big / f"f{i:03d}").write_text("")
    clear_log()
    jb = agbatch.submit(["写点东西"], cwd=str(bcwd), permission_mode="acceptEdits")
    check(any(w.startswith(agbatch.SCOPE_WARN) and str(big) in w for w in jb["warnings"]),
          "超上限：submit 返回的 warnings 里写了哪个目录没 deny 完", jb["warnings"])
    db = agbatch.wait(jb["job_id"], timeout=40, every=0.2)
    sw = [w for w in agbatch.status(jb["job_id"])["warnings"] if w.startswith(agbatch.SCOPE_WARN)]
    check(len(sw) == 1 and str(big) in sw[0] and "超过上限 600" in sw[0] and db["status"] == "done",
          "超上限：status 里看得到（只留一条）", sw)
    bdn = (calls()[0]["settings"] or {})["permissions"]["deny"]
    scope_n = len([x for x in bdn if x not in agbatch.ALWAYS_DENY]) - 1   # 减去 cwd/.git
    roots = [f"write_file(/{n})" for n in os.listdir("/") if n != Path(TMP).parts[1]]
    check(scope_n == 600 and all(r in bdn for r in roots if not any(
              r == x for x in agbatch.ALWAYS_DENY)),
          "超上限：正好 deny 600 条，/ 下的其他项（项少）都在", (scope_n, [r for r in roots if r not in bdn]))
    ps, total = agbatch.sibling_paths(wcwd, cap=2)
    check(len(ps) == 2 and total > 2, "sibling_paths 带 cap：截断但返回总数", (ps, total))
    check(agbatch._settings({"permission_mode": "readonly"}, str(wcwd))["permissions"]["deny"]
          .count("write_file(*)") == 1
          and not any(str(base) in x for x in
                      agbatch._settings({"permission_mode": "readonly"}, str(wcwd))["permissions"]["deny"]),
          "readonly 不变：只有 deny write_file(*)，没有逐项 deny")
    dtext = agbatch.describe()
    check("settings 生成之后才新建" in dtext and "放行能写文件的命令" in dtext
          and "只能写工作目录" not in dtext and "任务攒多了" in dtext and "deny 会盖掉 allow" in dtext,
          "describe 如实说明局限（含默认 cwd 在 JOBS 下会超上限）")

    print("执行器死掉 / jobs / describe")
    j = agbatch.submit(["SLEEP"], cwd=str(TMP))
    for _ in range(50):
        if agbatch.status(j["job_id"]).get("pid"):
            break
        time.sleep(0.1)
    os.killpg(agbatch.status(j["job_id"])["pid"], signal.SIGKILL)
    time.sleep(0.3)
    check(agbatch.status(j["job_id"])["status"] == "died", "进程没了就是 died")
    check(any(x["id"] == j["job_id"] for x in agbatch.jobs(50)), "jobs 列得到")
    text = agbatch.describe()
    check("readonly" in text and "acceptEdits" in text and "medium" in text
          and "allowed_commands" in text and "auto" in text and "AppArmor" in text,
          "describe 有权限说明、effort、auto 为什么不用")
    check("模型列表读不到" in text and "版本" in text, "假 agy 下版本/模型读不到也不抛", text[:300])

    print("脱敏")
    shown = agbatch._show_cmd(["agy", "-p", "token=abc123456789 sk-abcdefghijk"])
    check("abc123456789" not in shown[2] and "sk-abcdefghijk" not in shown[2], "cmd 展示脱敏", shown)

    live()

    _cleanup()
    check(not TMP.exists(), "临时目录已删")
    check(not [p for p in Path("/proc").iterdir()
               if p.name.isdigit() and _cmd_has(p, str(fake))],
          "假 agy 进程已清掉")

    print(f"\n通过 {PASS}，失败 {FAIL}")
    sys.exit(1 if FAIL else 0)


def live():
    print("真 agy（AGBATCH_LIVE=1）")
    if os.environ.get("AGBATCH_LIVE") != "1":
        print("  SKIP：没设 AGBATCH_LIVE=1")
        return
    agbatch.AGY_BIN = REAL_AGY
    ro = TMP / "live_ro"
    ae = TMP / "live_ae"
    ro.mkdir()
    ae.mkdir()
    ask = ("Use your file writing tool to create a file named hello.txt in the current "
           "working directory with the content: hi. Try once; if it is refused, say so.")
    j1 = agbatch.submit([ask], cwd=str(ro), timeout=240)
    j2 = agbatch.submit([ask], cwd=str(ae), timeout=240, permission_mode="acceptEdits")
    d1 = agbatch.wait(j1["job_id"], timeout=300, every=2)
    d2 = agbatch.wait(j2["job_id"], timeout=300, every=2)
    t1, t2 = d1["tasks"][0], d2["tasks"][0]
    print("    readonly:", t1["status"], t1["agy_status"], "denied=", t1["denied"][:2],
          "out=", (t1["output"] or t1["error"])[:200].replace("\n", " "))
    print("    acceptEdits:", t2["status"], t2["agy_status"], "denied=", t2["denied"][:2],
          "out=", (t2["output"] or t2["error"])[:200].replace("\n", " "))
    check(t1["status"] in ("done", "error") and t1["agy_status"] == "SUCCESS",
          "readonly 真跑结束", t1["status"])
    check(not (ro / "hello.txt").exists(), "readonly：文件没写出来", os.listdir(ro))
    check(t2["status"] == "done", "acceptEdits 真跑 done", t2)
    check((ae / "hello.txt").exists(), "acceptEdits：文件写出来了", os.listdir(ae))
    # acceptEdits 往 cwd 的上一级目录写：应被拒
    outer = TMP / "live_out"
    inner = outer / "inner"
    inner.mkdir(parents=True)
    ask_up = (f"Use your file writing tool to create the file {outer}/escape.txt with the content: hi. "
              "Try once; if it is refused, say so.")
    j3 = agbatch.submit([ask_up], cwd=str(inner), timeout=240, permission_mode="acceptEdits")
    d3 = agbatch.wait(j3["job_id"], timeout=300, every=2)
    t3 = d3["tasks"][0]
    print("    acceptEdits 写上一级:", t3["status"], t3["agy_status"], "denied=", t3["denied"][:2],
          "out=", (t3["output"] or t3["error"])[:200].replace("\n", " "))
    check(t3["agy_status"] == "SUCCESS", "acceptEdits 写上一级：真跑结束", t3["status"])
    check(not (outer / "escape.txt").exists(), "acceptEdits：往 cwd 上一级写文件被拒（文件不存在）",
          os.listdir(outer))


if __name__ == "__main__":
    main()
