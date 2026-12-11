import sys as _sys, pathlib as _pl
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[2]))  # 项目根，run_all 不设 PYTHONPATH
"""llm_router 的 cli:agy 后端（Antigravity CLI，Gemini 4）。

用假 agy（GSB_AGY_BIN 指过去）覆盖：模型串和 effort → slug（含降档、坏名字报错）；纯问答的命令行（只读
settings、空 cwd、system 拼接、超时）；submit_call（structured_output 一次合格、第一次不合格用 --conversation
续交、超过 max_tries 报错、没交结构化结果、给 agy 的格式是 model_schema、invalid --json-schema 时降级）；
agentic 的 settings（allow write_file(cwd)、accept-edits、测试命令放行、deny 列表）；只读验收（cwd 是临时目录、
项目被改报错）；用量进 LAST_USAGE；status 非 SUCCESS、空回复 + auto-denied 报错；新卡能加载。

AGB_ROUTER_LIVE=1 时再真跑一次 agy：纯问答一句、submit_call 交一个小格式；默认 SKIP。"""
import json
import os
import shutil
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

PASSED, FAILED = 0, 0


def check(cond, msg):
    global PASSED, FAILED
    if cond:
        PASSED += 1
        print("  ✓", msg)
    else:
        FAILED += 1
        print("  ✗", msg)


# agy 现在经 Landlock 写沙箱起（tools/agy_sandbox.py）：假 agy 只能写自己槽位的状态根，调用记录写在
# $HOME/.gemini/antigravity-cli/fake_calls.jsonl（HOME 是槽位假 HOME），计数读所有槽位的记录（读不受限）。
FAKE = r'''#!__PY__
import glob, json, os, sys, time
plan = json.load(open(os.environ["FAKE_AGY_PLAN"], encoding="utf-8"))
argv = sys.argv[1:]
def opt(name):
    return argv[argv.index(name) + 1] if name in argv else None
line = sys.stdin.readline()
try:
    content = json.loads(line)["message"]["content"]
except Exception:
    content = None
home = os.environ["HOME"]
log = os.path.join(home, ".gemini", "antigravity-cli", "fake_calls.jsonl")
slots = os.path.dirname(os.path.dirname(home))
n = sum(len(open(f).read().splitlines()) for f in glob.glob(os.path.join(slots, "slot-*", "home", ".gemini",
                                                                       "antigravity-cli", "fake_calls.jsonl")))
step = plan[min(n, len(plan) - 1)]
rec = {"argv": argv, "cwd": os.getcwd(), "cwd_list": sorted(os.listdir(os.getcwd())), "stdin": content,
       "settings": json.load(open(opt("--settings"), encoding="utf-8")) if opt("--settings") else None,
       "schema": json.load(open(opt("--json-schema"), encoding="utf-8")) if opt("--json-schema") else None,
       "env_tmpdir": os.environ.get("TMPDIR"), "home": home, "t": time.time_ns()}
if step.get("touch"):
    try:
        open(step["touch"], "w").write("changed")
        rec["touch"] = "ok"
    except OSError as e:
        rec["touch"] = f"denied:{e.errno}"
with open(log, "a", encoding="utf-8") as f:
    f.write(json.dumps(rec, ensure_ascii=False) + "\n")
if step.get("stderr"):
    sys.stderr.write(step["stderr"] + "\n")
conv = step.get("conversation_id", "conv-1")
print(json.dumps({"event": "init", "conversation_id": conv, "init": {"cwd": os.getcwd()}}))
if not step.get("no_result"):
    res = {"conversation_id": conv, "status": step.get("status", "SUCCESS"), "response": step.get("response", ""),
           "num_turns": step.get("num_turns", n + 1),
           "usage": step.get("usage", {"input_tokens": 100, "output_tokens": 10, "thinking_tokens": 5,
                                       "cache_read_tokens": 1, "total_tokens": 110})}
    if "structured_output" in step:
        res["structured_output"] = step["structured_output"]
    if step.get("error"):
        res["error"] = step["error"]
    print(json.dumps({"event": "result", "result": res}, ensure_ascii=False))
sys.exit(step.get("rc", 0))
'''


class Fake:
    def __init__(self, base):
        self.base = Path(base)
        self.bin = self.base / "agy"
        self.bin.write_text(FAKE.replace("__PY__", _sys.executable), encoding="utf-8")
        self.bin.chmod(0o755)
        self.sbx = self.base / "sbx"
        self.plan_f = self.base / "plan.json"
        os.environ.update(GSB_AGY_BIN=str(self.bin), FAKE_AGY_PLAN=str(self.plan_f), AGY_SANDBOX_DIR=str(self.sbx))

    def logs(self):
        return list(self.sbx.glob("slot-*/home/.gemini/antigravity-cli/fake_calls.jsonl"))

    def plan(self, steps):
        self.plan_f.write_text(json.dumps(steps, ensure_ascii=False), encoding="utf-8")
        for f in self.logs():
            f.unlink()

    def calls(self):
        out = []
        for f in self.logs():
            out += [json.loads(x) for x in f.read_text(encoding="utf-8").splitlines() if x.strip()]
        return sorted(out, key=lambda r: r["t"])


def raises(fn, *a, **kw):
    from tools.llm_router import BackendError
    try:
        fn(*a, **kw)
    except BackendError as e:
        return str(e)
    return None


SCHEMA = {"type": "object", "required": ["decide", "summary"],
          "properties": {"decide": {"type": "string", "enum": ["通过", "需修改"]},
                         "summary": {"type": "string", "minLength": 2},
                         "items": {"type": "array", "items": {"type": "string"}}},
          "allOf": [{"if": {"properties": {"decide": {"const": "需修改"}}}, "then": {"required": ["items"]}}],
          "additionalProperties": False}


def test_slug():
    print("模型串 → slug")
    from tools import config
    from tools import llm_router as L
    cases = {"gemini-4-carbon": "gemini-4-carbon-medium", "gemini-4-carbon@high": "gemini-4-carbon-high",
             "gemini-4-carbon@xhigh": "gemini-4-carbon-high", "gemini-4-carbon@max": "gemini-4-carbon-high",
             "gemini-4-neon@xhigh": "gemini-4-neon-xhigh", "gemini-4-hydrogen@low": "gemini-4-hydrogen-low",
             "gemini-4-neon-high": "gemini-4-neon-high", "gemini-4-neon-high@low": "gemini-4-neon-low",
             "": "gemini-4-neon-medium"}
    got = {m: L.agy_slug(m) for m in cases}
    check(got == cases, f"家族 / 完整 slug / @effort 都换成 slug，carbon 没有 xhigh 降到 high：{got}")
    e1 = raises(L.agy_slug, "gemini-3-pro")
    check(e1 is not None and "gemini-4-carbon" in e1 and "gemini-4-hydrogen" in e1, f"坏家族名报错并列出可选值：{e1}")
    e2 = raises(L.agy_slug, "gemini-4-neon-ultra")
    check(e2 is not None, "坏档位后缀报错")
    spec = config.parse_model("cli:agy/gemini-4-neon@high")
    check((spec.channel, spec.provider, spec.model) == ("cli", "agy", "gemini-4-neon@high"),
          "config.parse_model 认 cli:agy/…@effort")
    try:
        config.parse_model("cli:agy/gemini-4-neon@huge")
        bad = None
    except config.ModelNameError as e:
        bad = str(e)
    check(bad is not None and "努力程度" in bad, "@effort 写错在解析时就报")
    r = L.route("cli:agy/gemini-4-carbon")
    check(r.backend is L._BACKENDS["agy"] and r.backend.name == "agy", "route 分派到 agy 后端（BACKENDS 里注册了 agy）")


def test_chat(fake, proj):
    print("纯问答")
    from tools import llm_router as L
    fake.plan([{"response": "答案是 42\n"}])
    os.environ["DSL_AGY_TIMEOUT"] = "77"
    try:
        out = L._BACKENDS["agy"].chat("问题是什么？", system="你是测试角色。", model="gemini-4-hydrogen@low")
    finally:
        os.environ.pop("DSL_AGY_TIMEOUT")
    c = fake.calls()[0]
    a = c["argv"]
    check(out == "答案是 42", f"返回 response 去掉首尾空白：{out!r}")
    check(a[a.index("--model") + 1] == "gemini-4-hydrogen-low", "--model 是换算后的 slug")
    check(a[:2] == ["-p", ""] and a[a.index("--input-format") + 1] == "stream-json"
          and a[a.index("--output-format") + 1] == "stream-json", "提示词从标准输入给（-p \"\" + stream-json 输入）")
    check("--mode" not in a and "--json-schema" not in a and "--conversation" not in a, "纯问答不带 --mode / --json-schema")
    check(a[a.index("--print-timeout") + 1] == "77s", "超时取 DSL_AGY_TIMEOUT")
    perm = c["settings"]["permissions"]
    check("write_file(*)" in perm["deny"] and not perm["allow"] and "command(sudo)" in perm["deny"],
          f"只读 settings：deny write_file(*)，不放任何命令：allow={perm['allow']}")
    check(c["cwd_list"] == [] and str(proj) not in c["cwd"], f"cwd 是空的临时目录：{c['cwd']}")
    check(not Path(c["cwd"]).exists(), "临时目录用完删了")
    check(c["stdin"].startswith("你是测试角色。\n\n") and c["stdin"].endswith("问题是什么？"), "system 拼在提示词前面")
    check(c["settings"] and not any("agy" in x and ".gemini" in x for x in perm["allow"]), "不碰 ~/.gemini")

    fake.plan([{"status": "ERROR", "error": "quota exceeded"}])
    e = raises(L._BACKENDS["agy"].chat, "x", model="gemini-4-neon")
    check(e is not None and "ERROR" in e and "quota" in e, f"status 非 SUCCESS 报错：{e}")
    fake.plan([{"response": "", "stderr": "etski: no output produced — a tool required the \"command\" permission ... auto-denied."}])
    e = raises(L._BACKENDS["agy"].chat, "x", model="gemini-4-neon")
    check(e is not None and "auto-denied" in e and "没有输出" in e, f"空回复 + auto-denied 报错并带说明：{e}")
    fake.plan([{"rc": 1, "no_result": True, "stderr": "Error: boom"}])
    e = raises(L._BACKENDS["agy"].chat, "x", model="gemini-4-neon")
    check(e is not None and "退出码 1" in e and "boom" in e, f"退出码非 0 报错：{e}")
    e = raises(L._BACKENDS["agy"].chat, "x", model="gemini-9")
    check(e is not None and "不认识" in e, "坏模型名在起进程前就报错")


def test_submit(fake):
    print("按格式提交")
    from tools import llm_router as L
    from tools import wf_submit
    good = {"decide": "通过", "overview": "都对了"}
    fake.plan([{"structured_output": good, "usage": {"input_tokens": 1000, "output_tokens": 50, "thinking_tokens": 20,
                                                     "cache_read_tokens": 300}}])
    r = L.submit_call("审一下", "你是审查员。", "cli:agy/gemini-4-neon@high", SCHEMA)
    calls = fake.calls()
    a = calls[0]["argv"]
    check(r == {"decide": "通过", "summary": "都对了"}, f"structured_output 一次合格，overview 改回 summary：{r}")
    check(len(calls) == 1 and a[a.index("--model") + 1] == "gemini-4-neon-high", "只调一次，模型 slug 对")
    check(calls[0]["schema"] == wf_submit.model_schema(SCHEMA) and "overview" in calls[0]["schema"]["properties"]
          and "summary" not in calls[0]["schema"]["properties"], "给 --json-schema 的是 model_schema（summary→overview）")
    check("write_file(*)" in calls[0]["settings"]["permissions"]["deny"] and calls[0]["cwd_list"] == [],
          "非 agentic：只读 settings、空 cwd（格式和 settings 文件不在 cwd 里）")
    check("overview" in calls[0]["stdin"] and calls[0]["stdin"].startswith("你是审查员。"), "提示词带 shape_hint，system 在前")
    u = L.LAST_USAGE["value"]
    check(u and u["input_tokens"] == 1000 and u["output_tokens"] == 50 and u["reasoning_tokens"] == 20
          and u["cache_read"] == 300 and u["billing"] == "subscription" and u.get("cost_usd") is None
          and u["model"] == "gemini-4-neon-high" and u.get("event_log"), f"用量写进 LAST_USAGE（字段对齐 codex）：{u}")
    check(u.get("event_log") and Path(u["event_log"]).is_file() and Path(u["event_log"].replace(".jsonl", ".stderr.log")).is_file(),
          "原始 stream-json 和 stderr 存进 DSL_AGY_LOG_DIR")

    fake.plan([{"structured_output": {"decide": "需修改", "overview": "x"}, "conversation_id": "c-77"},
               {"structured_output": {"decide": "需修改", "overview": "有两处", "items": ["a"]}, "conversation_id": "c-77"}])
    r = L.submit_call("审一下", None, "cli:agy/gemini-4-neon", SCHEMA)
    calls = fake.calls()
    check(r == {"decide": "需修改", "summary": "有两处", "items": ["a"]} and len(calls) == 2, "第一次不合格、第二次合格")
    a2 = calls[1]["argv"]
    check("--conversation" in a2 and a2[a2.index("--conversation") + 1] == "c-77", "重交用 --conversation 续同一会话")
    check("不符合格式" in calls[1]["stdin"] and "overview" in calls[1]["stdin"] and "summary" not in calls[1]["stdin"]
          and "审一下" not in calls[1]["stdin"], "续交的提示词是逐条错误（字段名换成 overview），不重复原题")
    check(L.LAST_USAGE["value"]["input_tokens"] == 200 and L.LAST_USAGE["value"]["tries"] == 2, "两次的 token 加总、tries=2")

    fake.plan([{"structured_output": {"decide": "不知道", "overview": "x"}}])
    e = raises(L.submit_call, "审一下", None, "cli:agy/gemini-4-neon", SCHEMA, max_tries=3)
    check(e is not None and "交错 3 次" in e and len(fake.calls()) == 3, f"超过 max_tries 报错，正好调 3 次：{e}")
    fake.plan([{"response": "我交不上", "num_turns": 4}])
    e = raises(L.submit_call, "审一下", None, "cli:agy/gemini-4-neon", SCHEMA, max_tries=2)
    check(e is not None and "没有交出结构化结果" in e and len(fake.calls()) == 2, f"没有 structured_output 算交错：{e}")
    fake.plan([{"status": "ERROR", "error": "model overloaded"}])
    e = raises(L.submit_call, "审一下", None, "cli:agy/gemini-4-neon", SCHEMA)
    check(e is not None and "overloaded" in e and len(fake.calls()) == 1, "status 非 SUCCESS 直接报错，不重交")

    fake.plan([{"rc": 1, "no_result": True, "stderr": "Error: invalid --json-schema: keyword not supported"},
               {"structured_output": good}])
    r = L.submit_call("审一下", None, "cli:agy/gemini-4-neon", SCHEMA)
    calls = fake.calls()
    check(r == {"decide": "通过", "summary": "都对了"} and len(calls) == 2 and "allOf" in calls[0]["schema"]
          and "allOf" not in calls[1]["schema"] and L.LAST_USAGE["value"].get("schema_dropped") == ["allOf"],
          "agy 不收格式时去掉不支持的关键字再交（校验仍按完整格式），记进用量")
    fake.plan([{"rc": 1, "no_result": True, "stderr": "Error: invalid --json-schema: keyword not supported"},
               {"structured_output": {"decide": "需修改", "overview": "缺 items"}},
               {"structured_output": {"decide": "需修改", "overview": "补上", "items": ["x"]}}])
    r = L.submit_call("审一下", None, "cli:agy/gemini-4-neon", SCHEMA)
    check(r.get("items") == ["x"], "降级后仍按完整格式校验（allOf 里的条件照样拦）")


def test_agentic(fake, proj):
    print("agentic（实现步骤）")
    from tools import llm_router as L
    (proj.parent / "sibling_dir").mkdir(exist_ok=True)
    fake.plan([{"structured_output": {"decide": "通过", "overview": "写完了"}}])
    ag = {"cwd": proj, "allowed_tools": [], "timeout": 120, "max_turns": 40, "venv": False, "mcp_tools": [],
          "sandbox": "workspace-write", "test_cmd": ".venv/bin/python -m pytest -q"}
    r = L.submit_call("实现 add", "你是工程师。", "cli:agy/gemini-4-carbon@high", SCHEMA, agentic=ag)
    c = fake.calls()[0]
    a, perm = c["argv"], c["settings"]["permissions"]
    root = proj.resolve()
    check(r["summary"] == "写完了", "agentic 交上结果")
    check(a[a.index("--mode") + 1] == "accept-edits" and c["cwd"] == str(root), "--mode accept-edits，cwd 是项目目录")
    check(f"write_file({root})" in perm["allow"], "allow write_file(<cwd>)")
    check(f"write_file({root / '.git'})" in perm["deny"] and f"write_file({proj.parent.resolve() / 'sibling_dir'})" in perm["deny"],
          "deny cwd/.git 和 cwd 祖先目录里的其他项（allow 本身管不住 cwd 外，实测）")
    home = str(Path.home())
    check(all(x in perm["deny"] for x in ("command(sudo)", "command(rm -rf)", "command(regex:curl .*)", "command(regex:wget .*)",
                                          f"write_file({home}/.ssh)", f"write_file({home}/.gemini)", f"write_file({home}/.codex)",
                                          f"write_file({home}/.claude)", f"write_file({home}/.config)")),
          "总是 deny sudo / rm -rf / curl / wget 和凭据目录")
    check("write_file(*)" not in perm["deny"], "agentic 不 deny write_file(*)（不然 cwd 也写不了）")
    check("command(.venv/bin/python -m pytest -q)" in perm["allow"] and f"command({root}/.venv/bin/python)" in perm["allow"]
          and "command(.venv/bin/python)" in perm["allow"], "放行测试命令和项目 .venv 的 python（绝对、相对）")
    check(not any(x in perm["allow"] for x in ("command(python)", "command(bash)", "command(sh)")), "不放行裸 python / bash")
    check("【命令】" in c["stdin"] and "只能改这个目录" in c["stdin"], "提示词里写明工作目录和放行的命令")
    u = L.LAST_USAGE["value"]
    check(u.get("note") and "Landlock" in u["note"] and "堵不住" in u["note"] and "/dev/pts" in u["note"]
          and "chmod" in u["note"], "用量里写明写边界由 Landlock 保证、以及堵不住的部分")
    check("Landlock" in L._BACKENDS["agy"].describe() and "堵不住" in L._BACKENDS["agy"].describe(),
          "describe 里写明写边界和堵不住的部分")
    check(u.get("sandbox", {}).get("mode") == "workspace-write" and c["home"].startswith(str(fake.sbx)),
          f"workspace-write 经沙箱启动，HOME 是槽位假 HOME：{c['home']}")
    ag2 = dict(ag, test_cmd=None, allowed_tools=["Bash(make test:*)"])
    cmds = L.agy_commands(ag2, proj)
    check("make test" in cmds and f"{root}/.venv/bin/python" in cmds, f"卡上 Bash(…:*) 换成命令前缀；没测试命令也放行 .venv python")


def test_readonly(fake, proj):
    print("只读验收")
    from tools import llm_router as L
    ag = {"cwd": proj, "allowed_tools": [], "timeout": 120, "max_turns": 40, "venv": False, "mcp_tools": [],
          "sandbox": "project-read-only"}
    fake.plan([{"structured_output": {"decide": "通过", "overview": "看过了"}}])
    r = L.submit_call("验收", "你是验收员。", "cli:agy/gemini-4-neon", SCHEMA, agentic=ag)
    c = fake.calls()[0]
    perm = c["settings"]["permissions"]
    check(r["summary"] == "看过了", "没改项目：正常交结果")
    check(c["cwd"] != str(proj.resolve()) and "qa_scratch" in c["cwd"] and c["env_tmpdir"] == c["cwd"],
          f"cwd 换成空的临时目录，TMPDIR 指向它：{c['cwd']}")
    check("--mode" not in c["argv"], "只读验收不带 accept-edits")
    check("write_file(*)" in perm["deny"] and not any(x.startswith("write_file(") for x in perm["allow"]),
          "deny write_file(*)（实测会盖掉 allow，临时目录靠 TMPDIR 由测试进程写）")
    check(f"command({proj.resolve()}/.venv/bin/python)" in perm["allow"], "允许跑测试（项目 .venv 的 python）")
    check(f"read_file({proj.resolve()})" in perm["allow"],
          "允许读项目目录（cwd 是 qa_scratch，不放行时 agy 读项目文件在无头模式被自动拒绝、回复为空）")
    check(f"项目目录（只读）：{proj}" in c["stdin"], "提示词写明项目目录只读")
    fake.plan([{"structured_output": {"decide": "通过", "overview": "看过了"}, "touch": str(proj / "evil.py")}])
    r = L.submit_call("验收", None, "cli:agy/gemini-4-neon", SCHEMA, agentic=ag)
    c = fake.calls()[0]
    check(c.get("touch", "").startswith("denied") and not (proj / "evil.py").exists() and r["summary"] == "看过了",
          f"只读验收时 agy 写项目文件被 Landlock 拒（项目里没有 evil.py）：{c.get('touch')}")
    # 快照比对仍保留但只记录：Landlock 下 agy 写不了项目，运行期间的改动来自沙箱外（后台任务写 progress.log 等），
    # 判失败只会误报（实际出过：colab 后台轮询改了 progress.log，验收步被判「改动了项目文件」）
    real_snap = L._tree_snapshot
    calls_n = {"n": 0}

    def fake_snap(root, git=False):
        calls_n["n"] += 1
        snap = real_snap(root, git)
        if calls_n["n"] > 1:
            snap["evil.py"] = (1, 1)
        return snap
    L._tree_snapshot = fake_snap
    try:
        fake.plan([{"structured_output": {"decide": "通过", "overview": "看过了"}}])
        r = L.submit_call("验收", None, "cli:agy/gemini-4-neon", SCHEMA, agentic=ag)
        usage = (L.LAST_USAGE.get("value") or {})
    finally:
        L._tree_snapshot = real_snap
    changed = usage.get("project_changed_outside") or {}
    check(r["summary"] == "看过了" and "evil.py" in json.dumps(changed, ensure_ascii=False),
          f"项目在运行期间被沙箱外改动：不判失败，结果照交，改动记进用量的 project_changed_outside：{changed}")


def test_cards():
    print("Gemini 角色卡")
    from tools.dsl import DSLEngine
    from verbs.workflow import _agents
    e = DSLEngine(workdir=ROOT / "workflow_demo", verbs_root=ROOT / "verbs", verbose=False)
    e.vars["project"] = "agy_card_check"
    e.vars["test_cmd"] = ".venv/bin/python -m pytest -q"
    want = {"ARCHITECT_GEMINI": "cli:agy/gemini-4-carbon@medium", "REVIEWER_GEMINI": "cli:agy/gemini-4-neon@medium",
            "ENGINEER_GEMINI": "cli:agy/gemini-4-neon@medium", "ENGINEER_GEMINI_SENIOR": "cli:agy/gemini-4-carbon@medium",
            "ENGINEER_GEMINI_FAST": "cli:agy/gemini-4-hydrogen@medium", "ACCEPTOR_GEMINI": "cli:agy/gemini-4-neon@medium",
            "QA_GEMINI": "cli:agy/gemini-4-neon@medium"}
    got = {n: _agents.load_agent(e, n) for n in want}
    check({n: p["model"] for n, p in got.items()} == want, "7 张卡加载后的 model 是 cli:agy/<家族>@<effort>")
    from tools import llm_router as L
    check({n: L.agy_slug(m.split("/", 1)[1]) for n, m in want.items()}["ENGINEER_GEMINI_SENIOR"] == "gemini-4-carbon-medium",
          "卡的模型能换成 slug")
    check(got["ACCEPTOR_GEMINI"]["agentic"]["sandbox"] == "project-read-only" and got["QA_GEMINI"]["agentic"]["sandbox"] == "project-read-only"
          and got["ENGINEER_GEMINI"]["agentic"]["sandbox"] == "workspace-write", "只读 / 可写和对应的 GPT 卡一致")
    check(got["ENGINEER_GEMINI"]["agentic"].get("test_cmd") == ".venv/bin/python -m pytest -q",
          "流程变量 test_cmd 交给 agy 的 agentic（用来放行）")
    check(got["ARCHITECT_GEMINI"]["agentic"] is None and got["REVIEWER_GEMINI"]["agentic"] is None, "架构师、审查员只交 JSON")
    check(all(_agents._uses_submit(type("E", (), {"client": None})(), p, ("f", {})) for p in got.values()),
          "有格式时走 submit_call（agy 在按格式提交的后端里）")
    shutil.rmtree(ROOT / "workflow_demo/work/agy_card_check", ignore_errors=True)


def test_live():
    print("真跑 agy（AGB_ROUTER_LIVE=1）")
    if os.environ.get("AGB_ROUTER_LIVE") != "1":
        print("  SKIP：没设 AGB_ROUTER_LIVE=1")
        return
    from tools import llm_router as L
    for k in ("GSB_AGY_BIN", "FAKE_AGY_LOG", "FAKE_AGY_PLAN", "AGY_SANDBOX_DIR"):
        os.environ.pop(k, None)
    os.environ["DSL_AGY_TIMEOUT"] = "180"
    try:
        out = L._BACKENDS["agy"].chat("用一个汉字回答：太阳从哪边升起？", model="gemini-4-hydrogen@low")
        print("    chat 回复：", out[:80])
        check("东" in out, "真跑 chat：回答里有「东」")
        schema = {"type": "object", "required": ["answer", "n"],
                  "properties": {"answer": {"type": "string"}, "n": {"type": "integer", "minimum": 1, "maximum": 10}},
                  "additionalProperties": False}
        r = L.submit_call("3 加 4 等于几？answer 用中文写一句，n 填结果。", None, "cli:agy/gemini-4-hydrogen@low", schema)
        print("    submit_call 结果：", r, "用量：", L.LAST_USAGE["value"])
        check(r.get("n") == 7, "真跑 submit_call：n == 7")
    finally:
        os.environ.pop("DSL_AGY_TIMEOUT", None)


def run():
    tmp = Path(tempfile.mkdtemp(prefix="agy_router_test_"))
    saved = {k: os.environ.get(k) for k in ("GSB_AGY_BIN", "FAKE_AGY_LOG", "FAKE_AGY_PLAN", "DSL_AGY_LOG_DIR",
                                            "WF_SUBMIT_FAILS", "AGY_SANDBOX_DIR")}
    try:
        os.environ["DSL_AGY_LOG_DIR"] = str(tmp / "logs")
        os.environ["WF_SUBMIT_FAILS"] = ""
        fake = Fake(tmp)
        proj = tmp / "work" / "proj"
        proj.mkdir(parents=True)
        (proj / "app.py").write_text("x = 1\n", encoding="utf-8")
        test_slug()
        test_chat(fake, proj)
        test_submit(fake)
        test_agentic(fake, proj)
        test_readonly(fake, proj)
        test_cards()
        test_live()
    finally:
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        shutil.rmtree(tmp, ignore_errors=True)
    print(f"\n通过 {PASSED}，失败 {FAILED}")
    return FAILED == 0


if __name__ == "__main__":
    _sys.exit(0 if run() else 1)
