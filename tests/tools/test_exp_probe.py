import sys as _sys, pathlib as _pl
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[2]))  # 项目根，run_all 不设 PYTHONPATH
"""实验工程师卡挂只读探针 probe + 探针禁读名单 + 探针用量记账。

- EXP_ENGINEER / EXP_ENGINEER_SENIOR：mcp_tools 含 exprun + probe，probe_deny 是默认名单；
  EXP_ENGINEER_LITE（haiku）没有探针。probe_deny 类型不对 / 没挂 probe 却写名单，卡加载报错。
- llm_router.gsb_mcp / agent_mcp：有名单才传 GSB_PROBE_DENY，有名单 + cost_log 且挂
  probe/review 才传 GSB_COST_LOG；ENGINEER 卡（probe+review、无名单）即使正常入口
  传入 cost_log，挂载与改前逐项一致。
- gsb_tools_mcp：禁读模式匹配（Read/Grep/Glob 拒绝规则、Bash 读文件命令与解释器拒绝、
  Bash hook 拦重定向/glob/字面路径）、read_files / search 拒读、探针前言带名单；
  假 claude 起探针时 settings 带拒绝规则 + hook、嵌套 read_files 的 env 带名单，
  探针和审查的用量都追加写进 cost_log。
- llm_router._usage：cost_log 里的探针/审查行加总进这一步用量并在 probes 里单列。

不调真模型：假 claude 只记 argv 并回一份带 usage 的 JSON。
直接跑：python tests/tools/test_exp_probe.py
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from tools import llm_router

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "tools" / "gsb_tools_mcp.py"
DENY = ["**/holdout2/bucket_*.jsonl", "**/t240*", "**/lora/data/eval/H800*.jsonl",
        "**/*_answers.jsonl", "**/hard_test.jsonl", "**/backup_v20/hard_test.jsonl",
        "**/rclone.conf", "**/kaggle.json", "**/.kaggle/**", "**/inst_ssh.json",
        "**/*_ssh.json", "**/.env", "**/*credential*", "**/*secret*"]


def load_card(tmp, name, data=None):
    from verbs.workflow import _agents as ag
    from tools.dsl import DSLEngine
    if data is None:
        shutil.copytree(ROOT / "workflow_demo/agents" / name, tmp / "agents" / name)
    else:
        card = tmp / "agents" / name
        card.mkdir(parents=True, exist_ok=True)
        (card / "SOUL.md").write_text("# X", encoding="utf-8")
        (card / "agent.json").write_text(json.dumps(data), encoding="utf-8")
    eng = DSLEngine(workdir=tmp, verbose=False)
    eng.vars["project"] = "exp_proj"
    return ag.load_agent(eng, name)


class Cards(unittest.TestCase):
    def test_exp_cards_have_probe_and_deny(self):
        tmp = Path(tempfile.mkdtemp(prefix="exp_probe_cards_"))
        try:
            for name in ("EXP_ENGINEER", "EXP_ENGINEER_SENIOR"):
                prof = load_card(tmp, name)
                self.assertEqual(prof["agentic"]["mcp_tools"], ["exprun", "probe"], name)
                self.assertEqual(prof["agentic"]["probe_deny"], DENY, name)
                d = json.loads((ROOT / "workflow_demo/agents" / name / "agent.json")
                               .read_text(encoding="utf-8"))
                self.assertEqual(d["agentic"]["probe_deny"], DENY, name)
                self.assertNotIn("review", d["agentic"]["mcp_tools"], name)
            lite = load_card(tmp, "EXP_ENGINEER_LITE")
            self.assertEqual(lite["agentic"]["mcp_tools"], ["exprun"])
            self.assertNotIn("probe_deny", lite["agentic"])
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_probe_deny_type_errors(self):
        from tools.dsl_core import DSLError
        base = {"model": "cli:claude/sonnet", "agentic": {
            "cwd": ".", "allowed_tools": ["Read"], "mcp_tools": ["probe"]}}
        for bad in ("**/t240*", [1], [""], ["  "], {"x": 1}, 3):
            tmp = Path(tempfile.mkdtemp(prefix="exp_probe_bad_"))
            try:
                data = json.loads(json.dumps(base))
                data["agentic"]["probe_deny"] = bad
                with self.assertRaises(DSLError, msg=repr(bad)) as cm:
                    load_card(tmp, "X", data)
                self.assertIn("probe_deny", str(cm.exception))
            finally:
                shutil.rmtree(tmp, ignore_errors=True)
        # 没挂 probe 却写了名单：报错，不静默失效
        tmp = Path(tempfile.mkdtemp(prefix="exp_probe_noprobe_"))
        try:
            data = json.loads(json.dumps(base))
            data["agentic"]["mcp_tools"] = ["exprun"]
            data["agentic"]["probe_deny"] = DENY
            with self.assertRaises(DSLError) as cm:
                load_card(tmp, "X", data)
            self.assertIn("probe_deny", str(cm.exception))
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_skill_and_catalog_mention_probe(self):
        for name in ("EXP_ENGINEER", "EXP_ENGINEER_SENIOR"):
            skill = (ROOT / "workflow_demo/agents" / name / "skills/experiment_step.md") \
                .read_text(encoding="utf-8")
            self.assertIn("探针", skill, name)
            self.assertIn("EXP_ENGINEER_LITE", skill, name)
        catalog = (ROOT / "workflow_demo/agents/CATALOG.md").read_text(encoding="utf-8")
        line = next(x for x in catalog.splitlines() if "EXP_ENGINEER（" in x)
        self.assertIn("探针", line)


class RouterConfig(unittest.TestCase):
    def test_deny_and_cost_env_passed(self):
        server, names = llm_router.gsb_mcp(["exprun", "probe"], probe_deny=DENY,
                                           cost_log="/tmp/cost.jsonl")
        env = server["env"]
        self.assertEqual(json.loads(env["GSB_PROBE_DENY"]), DENY)
        self.assertEqual(env["GSB_COST_LOG"], "/tmp/cost.jsonl")
        self.assertIn("mcp__gsb__probe", names)

    def test_no_deny_no_env(self):
        # 正常入口（claude_agentic / submit_call）总会传 cost_log：无名单时不挂记账
        for tools in (["probe"], ["probe", "review"], ["exprun"]):
            env = llm_router.gsb_mcp(tools, cost_log="/tmp/c.jsonl")[0]["env"]
            self.assertNotIn("GSB_PROBE_DENY", env, tools)
            self.assertNotIn("GSB_COST_LOG", env, tools)
        # 只挂 exprun 时名单不传（只在含 probe 时有效）、cost_log 也不传
        env = llm_router.gsb_mcp(["exprun"], probe_deny=DENY, cost_log="/tmp/c.jsonl")[0]["env"]
        self.assertNotIn("GSB_PROBE_DENY", env)
        self.assertNotIn("GSB_COST_LOG", env)

    def test_engineer_mount_unchanged(self):
        d = json.loads((ROOT / "workflow_demo/agents/ENGINEER/agent.json")
                       .read_text(encoding="utf-8"))
        self.assertEqual(d["agentic"]["mcp_tools"], ["probe", "review"])
        self.assertNotIn("probe_deny", d["agentic"])
        claude = llm_router.gsb_claude_bin()
        env = {"GSB_TOOLS_ONLY": "probe,probe_wait,review,review_wait", "GSB_MAX_BLOCK": "270",
               "GSB_PROBE": "1", "GSB_PROBE_BACKEND": "claude",
               "GSB_REVIEW": "1", "GSB_REVIEW_BACKEND": "claude"}
        if claude:
            env["GSB_CLAUDE_BIN"] = claude
        want = ({"gsb": {"command": sys.executable, "args": [str(SCRIPT.resolve())], "env": env}},
                ["mcp__gsb__probe", "mcp__gsb__probe_wait",
                 "mcp__gsb__review", "mcp__gsb__review_wait"])
        # 正常入口确实传入 cost_log（claude_agentic / submit_call 都传）：无 probe_deny
        # 时 MCP 配置与允许工具列表仍须与改前逐项一致
        self.assertEqual(
            llm_router.agent_mcp(d["agentic"]["mcp_tools"], "/tmp/wf_cost_x/algo.jsonl"),
            want)
        self.assertEqual(
            llm_router.agent_mcp(d["agentic"]["mcp_tools"], "/tmp/wf_cost_x/algo.jsonl",
                                 probe_deny=None), want)
        # 清单 5 的 probe/review 记账保留：带名单 + cost_log 时两者都挂 GSB_COST_LOG
        servers, names = llm_router.agent_mcp(
            ["probe", "review"], "/tmp/wf_cost_x/algo.jsonl", probe_deny=DENY)
        self.assertEqual(servers["gsb"]["env"]["GSB_COST_LOG"], "/tmp/wf_cost_x/algo.jsonl")
        self.assertEqual(json.loads(servers["gsb"]["env"]["GSB_PROBE_DENY"]), DENY)
        self.assertEqual(names, want[1])

    def test_claude_agentic_passes_cost_log_unconditionally(self):
        # 正常入口（无 probe_deny 的 ENGINEER）也传 cost_log；是否挂 GSB_COST_LOG 由 gsb_mcp 按名单定
        import subprocess as sp
        from unittest import mock
        seen = {}
        real_agent_mcp = llm_router.agent_mcp

        def spy(tools, cost_log=None, probe_deny=None):
            seen["cost_log"], seen["deny"] = cost_log, probe_deny
            r = real_agent_mcp(tools, cost_log, probe_deny=probe_deny)
            seen["servers"], seen["allowed"] = r
            return r

        def fake_run(cmd, **kw):
            seen["cmd"] = cmd
            return sp.CompletedProcess(cmd, 0, json.dumps({"result": "ok", "usage": {}}), "")

        for deny in (None, DENY):
            seen.clear()
            with mock.patch.object(llm_router, "agent_mcp", spy), \
                    mock.patch.object(llm_router.subprocess, "run", fake_run):
                llm_router.claude_agentic("p", "s", "cli:claude/sonnet", ROOT, ["Read"],
                                          mcp_tools=["probe", "review"], probe_deny=deny)
            self.assertIsNotNone(seen["cost_log"], deny)       # 入口确实传了
            env = seen["servers"]["gsb"]["env"]
            cfg = json.loads(seen["cmd"][seen["cmd"].index("--mcp-config") + 1])
            self.assertEqual(cfg["mcpServers"]["gsb"]["env"], env)
            if deny is None:
                self.assertNotIn("GSB_COST_LOG", env)
                self.assertNotIn("GSB_PROBE_DENY", env)
            else:
                self.assertEqual(env["GSB_COST_LOG"], str(seen["cost_log"]))
            tail = seen["cmd"][seen["cmd"].index("--allowed-tools"):]
            for n in seen["allowed"]:
                self.assertIn(n, tail)

    def test_usage_probes_listed(self):
        tmp = Path(tempfile.mkdtemp(prefix="exp_probe_usage_"))
        try:
            log = tmp / "cost.jsonl"
            rows = [{"kind": "probe", "cost_usd": 0.004, "input_tokens": 100},
                    {"kind": "review", "cost_usd": 0.006, "input_tokens": 200},
                    {"kind": "algo", "cost_usd": 0.001}]
            log.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
            u = llm_router._usage({"total_cost_usd": 0.02, "num_turns": 3,
                                   "usage": {"input_tokens": 10, "output_tokens": 5}}, log, 1.0)
            self.assertEqual(u["tool_calls"], 3)
            self.assertEqual(u["tool_cost_usd"], 0.011)
            self.assertEqual(u["total_usd"], 0.031)
            self.assertEqual([r["kind"] for r in u["probes"]], ["probe", "review"])
            self.assertEqual(u["probe_cost_usd"], 0.01)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class GsbDeny(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from tools import gsb_tools_mcp as gsb
        cls.gsb = gsb

    def test_match(self):
        m = self.gsb._probe_deny_match
        for path in ("/w/exp/holdout2/bucket_3.jsonl", "/w/exp/t240/train.jsonl",
                     "lora/data/eval/H800_a.jsonl", "/w/x_answers.jsonl", "hard_test.jsonl",
                     "/w/backup_v20/hard_test.jsonl", "/home/u/.kaggle/kaggle.json",
                     "/w/.env", "/w/my_secret.txt", "/w/credentials.json", "/w/inst_ssh.json"):
            self.assertTrue(m(path, DENY, "/w/exp"), path)
        for path in ("/w/exp/train.jsonl", "/w/exp/normal.txt", "/w/exp/holdout2/readme.md",
                     "/w/exp/answers.jsonl", "/w/environment.py"):
            self.assertFalse(m(path, DENY, "/w/exp"), path)

    def test_rules(self):
        rules = self.gsb._probe_deny_rules(DENY)
        for pat in DENY:
            for tool in ("Read", "Grep", "Glob"):
                self.assertIn(f"{tool}({pat})", rules)
        # Bash 读文件命令与解释器整条拒（pattern 规则拦不住 glob/重定向/混淆路径，见 hook）
        for cmd in ("cat", "head", "tail", "grep", "rg", "sed", "awk", "jq", "dd",
                    "python3", "python", "perl", "ruby", "node"):
            self.assertIn(f"Bash({cmd} *)", rules, cmd)

    def test_bash_hook_reason(self):
        tmp = Path(tempfile.mkdtemp(prefix="exp_probe_hook_"))
        try:
            (tmp / "sub").mkdir()
            (tmp / "sub" / "x_answers.jsonl").write_text("DENIED\n", encoding="utf-8")
            (tmp / "normal.txt").write_text("OK\n", encoding="utf-8")
            f = self.gsb._bash_deny_reason
            for cmd in ("cat sub/x_answers.jsonl", "echo $(<sub/x_answers.jsonl)",
                        "while read l; do echo $l; done < sub/x_answers.jsonl",
                        "cat sub/*.jsonl", "wc -l sub/*.jsonl", "ls sub/x_answers.jsonl",
                        "xargs cat < list.txt", "find . -exec cat {} \\;",
                        "python3 -c 'print(1)'", "rg DENIED .", "grep -r DENIED ."):
                self.assertTrue(f(cmd, DENY, str(tmp)), cmd)
            for cmd in ("ls -l", "ls normal.txt", "wc -l normal.txt", "git status --short",
                        "sha256sum normal.txt"):
                self.assertFalse(f(cmd, DENY, str(tmp)), cmd)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


FAKE_CLAUDE = """#!/usr/bin/env python3
import json, os, sys
argv = sys.argv[1:]
prompt = argv[argv.index("--") + 1] if "--" in argv else ""
with open(os.environ["FAKE_CLAUDE_REC"], "a", encoding="utf-8") as f:
    f.write(json.dumps({"argv": argv, "prompt": prompt}, ensure_ascii=False) + "\\n")
result = "结论：有问题\\n问题清单：无" if "审查员" in prompt else "探针结论：normal.txt:1"
print(json.dumps({"type": "result", "result": result, "is_error": False,
                  "total_cost_usd": 0.00321, "num_turns": 2,
                  "usage": {"input_tokens": 111, "output_tokens": 22,
                            "cache_read_input_tokens": 33,
                            "cache_creation_input_tokens": 44},
                  "modelUsage": {"claude-haiku-5-5": {"inputTokens": 111,
                                                      "outputTokens": 22}}},
                 ensure_ascii=False))
"""


class Server:
    def __init__(self, env, cwd):
        clean = ("GSB_TOOLS_ONLY", "GSB_PROBE", "GSB_REVIEW", "GSB_PROBE_DENY", "GSB_COST_LOG",
                 "GSB_CMD", "GSB_SEARCH_CACHE")
        full = {k: v for k, v in os.environ.items() if k not in clean}
        full.update(env)
        self.p = subprocess.Popen([sys.executable, str(SCRIPT)], cwd=str(cwd), env=full,
                                  text=True, encoding="utf-8", stdin=subprocess.PIPE,
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.n = 0

    def req(self, method, params=None):
        self.n += 1
        self.p.stdin.write(json.dumps({"jsonrpc": "2.0", "id": self.n, "method": method,
                                       "params": params or {}}, ensure_ascii=False) + "\n")
        self.p.stdin.flush()
        while True:
            line = self.p.stdout.readline()
            if not line:
                raise RuntimeError("服务退出了：" + self.p.stderr.read())
            m = json.loads(line)
            if m.get("id") == self.n:
                return m

    def call(self, name, args):
        r = self.req("tools/call", {"name": name, "arguments": args})
        if "error" in r:
            raise RuntimeError(r["error"])
        return r["result"]["content"][0]["text"]

    def close(self):
        try:
            self.p.stdin.close()
        except OSError:
            pass
        try:
            self.p.wait(10)
        except subprocess.TimeoutExpired:
            self.p.kill()
        for f in (self.p.stdout, self.p.stderr):
            f.close()


class GsbServer(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="exp_probe_srv_"))
        (self.tmp / "sub").mkdir()
        (self.tmp / "normal.txt").write_text("NORMAL-OK unique-normal-word\n", encoding="utf-8")
        (self.tmp / "sub" / "x_answers.jsonl").write_text("DENIED-SECRET unique-denied-word\n",
                                                          encoding="utf-8")
        bindir = self.tmp / "bin"
        bindir.mkdir()
        fake = bindir / "claude"
        fake.write_text(FAKE_CLAUDE, encoding="utf-8")
        fake.chmod(0o755)
        self.rec = self.tmp / "claude_calls.jsonl"
        self.cost = self.tmp / "cost.jsonl"
        self.env = {"PATH": f"{bindir}:{os.environ.get('PATH', '')}",
                    "FAKE_CLAUDE_REC": str(self.rec),
                    "GSB_LOG_DIR": str(self.tmp / "logs"),
                    "GSB_MAX_BLOCK": "30",
                    "GSB_SEARCH_CACHE": str(self.tmp / "search_cache")}

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_probe_deny_settings_and_cost(self):
        env = dict(self.env, GSB_PROBE="1", GSB_PROBE_BACKEND="claude",
                   GSB_TOOLS_ONLY="probe,probe_wait",
                   GSB_PROBE_DENY=json.dumps(DENY), GSB_COST_LOG=str(self.cost))
        s = Server(env, self.tmp)
        try:
            out = s.call("probe", {"instructions": "读 normal.txt", "effort": "low"})
            self.assertIn("状态：done", out)
        finally:
            s.close()
        call = json.loads(self.rec.read_text(encoding="utf-8").splitlines()[-1])
        for pat in DENY:
            self.assertIn(pat, call["prompt"], "前言带禁读名单")
        argv = call["argv"]
        settings = json.loads(Path(argv[argv.index("--settings") + 1]).read_text(encoding="utf-8"))
        deny_rules = settings["permissions"]["deny"]
        self.assertIn("Read(**/*_answers.jsonl)", deny_rules)
        self.assertIn("Bash(cat *)", deny_rules)
        self.assertIn("Bash(python3 *)", deny_rules)
        hook_cmd = settings["hooks"]["PreToolUse"][0]["hooks"][0]["command"]
        self.assertIn("--probe-deny-hook", hook_cmd)
        mcp = json.loads(Path(argv[argv.index("--mcp-config") + 1]).read_text(encoding="utf-8"))
        nested = mcp["mcpServers"]["gsb_read_files"]
        self.assertEqual(json.loads(nested["env"]["GSB_PROBE_DENY"]), DENY)
        self.assertEqual(nested["args"], [str(SCRIPT.resolve())],
                         "嵌套 read_files 用当前这份 gsb_tools_mcp.py，名单才落得到它身上")
        rows = [json.loads(x) for x in self.cost.read_text(encoding="utf-8").splitlines()]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["kind"], "probe")
        self.assertEqual(rows[0]["cost_usd"], 0.00321)
        self.assertEqual(rows[0]["input_tokens"], 111)
        self.assertEqual(rows[0]["output_tokens"], 22)

    def test_review_cost_recorded_no_deny(self):
        env = dict(self.env, GSB_REVIEW="1", GSB_REVIEW_BACKEND="claude",
                   GSB_TOOLS_ONLY="review,review_wait",
                   GSB_PROBE_DENY=json.dumps(DENY), GSB_COST_LOG=str(self.cost))
        s = Server(env, self.tmp)
        try:
            out = s.call("review", {"instructions": "看 normal.txt", "effort": "low"})
            self.assertIn("状态：done", out)
        finally:
            s.close()
        call = json.loads(self.rec.read_text(encoding="utf-8").splitlines()[-1])
        self.assertNotIn("**/*_answers.jsonl", call["prompt"], "审查不带探针禁读名单")
        settings_path = call["argv"][call["argv"].index("--settings") + 1]
        self.assertTrue(settings_path.endswith("probe_claude_settings.json"), settings_path)
        rows = [json.loads(x) for x in self.cost.read_text(encoding="utf-8").splitlines()]
        self.assertEqual([r["kind"] for r in rows], ["review"])
        self.assertEqual(rows[0]["cost_usd"], 0.00321)

    def test_read_files_and_search_deny(self):
        env = dict(self.env, GSB_TOOLS_ONLY="read_files,search",
                   GSB_PROBE_DENY=json.dumps(DENY))
        s = Server(env, self.tmp)
        try:
            out = s.call("read_files", {"files": ["normal.txt", "sub/x_answers.jsonl",
                                                  "sub/*.jsonl"]})
            self.assertIn("NORMAL-OK", out)
            self.assertNotIn("DENIED-SECRET", out)
            self.assertIn("拒绝读取", out)
            out = s.call("search", {"query": "unique-denied-word", "scope": "code",
                                    "cwd": str(self.tmp)})
            self.assertNotIn("DENIED-SECRET", out)
            self.assertNotIn("x_answers", out)
        finally:
            s.close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
