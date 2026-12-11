import sys as _sys, pathlib as _pl
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[2]))  # 项目根，run_all 不设 PYTHONPATH
"""实验类角色卡挂 exprun 只读指令：agentic.mcp_tools 写 exprun 时挂 gsb_tools 的 cmd_list / cmd_run
（调用方 small_model），GSB_CMD_ONLY 只留 exprun_status / exprun_watch / exprun_ledger / exprun_manifest_verify。

- llm_router.agent_mcp / gsb_mcp：只写 exprun、和 probe 同写时的服务配置与放行名；只写 probe / review 与改动前一致。
- gsb_tools_mcp：GSB_CMD_ONLY 下 cmd_list 只列 4 条、cmd_run 调白名单外的直接拒（不调 cmd，不执行、不进审计），
  调 exprun_ledger 走到 cmd；白名单写了 exprun_submit 也照样被 cmd.py 拒；不设 GSB_CMD_ONLY 行为不变。
- 四张实验卡的 agent.json 都挂了 exprun，且能被编排加载。

用临时 CMD_TABLE 把指令的 steps 换成 printf 桩、cwd 换成临时目录，不跑真实 exprun、不碰 data/tmp/exprun_state。
直接跑：python tests/tools/test_exprun_card_tools.py
"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from tools import llm_router

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "tools" / "gsb_tools_mcp.py"
READ4 = {"exprun_status", "exprun_watch", "exprun_ledger", "exprun_manifest_verify"}
CARDS = ("EXP_ENGINEER", "EXP_ENGINEER_LITE", "EXP_ENGINEER_SENIOR", "EXP_FETCHER")
# 起服务前从继承的环境里去掉、免得外面设过的值干扰
_CLEAN = ("GSB_TOOLS_ONLY", "GSB_CMD", "GSB_CMD_CALLER", "GSB_CMD_ONLY", "GSB_PROBE", "GSB_REVIEW",
          "GSB_VERIFY", "GSB_PROBE_BACKEND", "GSB_REVIEW_BACKEND", "CMD_TABLE", "CMD_HOME")


class Server:
    """一问一答地跟 gsb_tools_mcp 说 stdio JSON-RPC。"""

    def __init__(self, env, cwd):
        full = {k: v for k, v in os.environ.items() if k not in _CLEAN}
        full.update(env)
        self.p = subprocess.Popen([sys.executable, str(SCRIPT)], cwd=str(cwd), env=full, text=True,
                                  encoding="utf-8", stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  stderr=subprocess.PIPE)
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

    def names(self):
        return [t["name"] for t in self.req("tools/list")["result"]["tools"]]

    def tool(self, name):
        return next(t for t in self.req("tools/list")["result"]["tools"] if t["name"] == name)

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


def listed(text, known):
    """从指令短列表里取出列出的指令名（行首「名字(」，名字得是指令表里有的）。"""
    return {m.group(1) for m in re.finditer(r"^([A-Za-z0-9_]+)\(", text, re.M) if m.group(1) in known}


class RouterConfig(unittest.TestCase):
    def test_agent_tools_values(self):
        self.assertEqual(llm_router.GSB_AGENT_TOOLS, ("probe", "review", "exprun"))
        self.assertEqual(set(llm_router.EXPRUN_READ_CMDS), READ4)

    def test_exprun_only(self):
        servers, allowed = llm_router.agent_mcp(["exprun"])
        self.assertEqual(list(servers), ["gsb"])
        self.assertEqual(allowed, ["mcp__gsb__cmd_list", "mcp__gsb__cmd_run"])
        env = servers["gsb"]["env"]
        self.assertEqual(env["GSB_TOOLS_ONLY"], "cmd_list,cmd_run")
        self.assertEqual(env["GSB_CMD"], "1")
        self.assertEqual(env["GSB_CMD_CALLER"], "small_model")
        self.assertEqual(set(env["GSB_CMD_ONLY"].split(",")), READ4)
        self.assertEqual(len(env["GSB_CMD_ONLY"].split(",")), 4)
        for k in ("GSB_PROBE", "GSB_REVIEW", "GSB_CLAUDE_BIN"):
            self.assertNotIn(k, env, "只写 exprun 不开探针 / 审查")
        self.assertEqual(servers["gsb"]["args"], [str(SCRIPT.resolve())])
        self.assertEqual(servers["gsb"]["command"], sys.executable)

    def test_probe_and_exprun_merged(self):
        servers, allowed = llm_router.agent_mcp(["probe", "exprun"])
        self.assertEqual(list(servers), ["gsb"], "合并到同一个 gsb 服务")
        self.assertEqual(allowed, ["mcp__gsb__probe", "mcp__gsb__probe_wait",
                                   "mcp__gsb__cmd_list", "mcp__gsb__cmd_run"])
        env = servers["gsb"]["env"]
        self.assertEqual(env["GSB_TOOLS_ONLY"], "probe,probe_wait,cmd_list,cmd_run")
        self.assertEqual((env["GSB_PROBE"], env["GSB_PROBE_BACKEND"]), ("1", "claude"))
        self.assertEqual((env["GSB_CMD"], env["GSB_CMD_CALLER"]), ("1", "small_model"))
        self.assertEqual(set(env["GSB_CMD_ONLY"].split(",")), READ4)
        self.assertNotIn("GSB_REVIEW", env)
        # 顺序反过来、重复写：去重，按写的顺序
        _, allowed2 = llm_router.agent_mcp(["exprun", "review", "exprun"])
        self.assertEqual(allowed2, ["mcp__gsb__cmd_list", "mcp__gsb__cmd_run",
                                    "mcp__gsb__review", "mcp__gsb__review_wait"])

    def test_probe_review_unchanged(self):
        """只写 probe / review：配置和改动前逐项一致，没有任何 GSB_CMD* 键。"""
        claude = llm_router.gsb_claude_bin()
        for tools, names, extra in (
                (["probe"], ["probe", "probe_wait"], {"GSB_PROBE": "1", "GSB_PROBE_BACKEND": "claude"}),
                (["review"], ["review", "review_wait"], {"GSB_REVIEW": "1", "GSB_REVIEW_BACKEND": "claude"}),
                (["probe", "review"], ["probe", "probe_wait", "review", "review_wait"],
                 {"GSB_PROBE": "1", "GSB_PROBE_BACKEND": "claude",
                  "GSB_REVIEW": "1", "GSB_REVIEW_BACKEND": "claude"})):
            env = {"GSB_TOOLS_ONLY": ",".join(names), "GSB_MAX_BLOCK": "270", **extra}
            if claude:
                env["GSB_CLAUDE_BIN"] = claude
            want = ({"gsb": {"command": sys.executable, "args": [str(SCRIPT.resolve())], "env": env}},
                    [f"mcp__gsb__{n}" for n in names])
            self.assertEqual(llm_router.agent_mcp(tools), want, tools)
        self.assertEqual(llm_router.agent_mcp([]), ({}, []))
        self.assertEqual(llm_router.agent_mcp(None), ({}, []))
        self.assertEqual(llm_router.agent_mcp(["run_wait", "cmd_run"]), ({}, []), "白名单外的照样不挂")

    def test_server_tools_list(self):
        """按 gsb_mcp 给的配置真起服务：tools/list 正好是放行的那几个。"""
        tmp = Path(tempfile.mkdtemp(prefix="exprun_card_"))
        try:
            for tools, want in ((["exprun"], ["cmd_list", "cmd_run"]),
                                (["probe", "exprun"], ["probe", "probe_wait", "cmd_list", "cmd_run"])):
                server, _ = llm_router.gsb_mcp(tools)
                s = Server(dict(server["env"], GSB_LOG_DIR=str(tmp / "logs")), tmp)
                try:
                    self.assertEqual(s.names(), want, tools)
                    listing = s.tool("cmd_run")["description"]
                    known = {c["name"] for c in json.loads((ROOT / "tools/cmd_table.json").read_text())["commands"]}
                    self.assertEqual(listed(listing, known), READ4, "cmd_run 说明里的短列表只有 4 条")
                finally:
                    s.close()
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class CmdWhitelist(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="exprun_cmd_"))
        table = json.loads((ROOT / "tools/cmd_table.json").read_text(encoding="utf-8"))
        cls.known = {c["name"] for c in table["commands"]}
        for c in table["commands"]:
            c["cwd"] = str(cls.tmp)
            if c["name"].startswith("exprun_") or c["name"] == "show":
                # 桩：留个标记文件证明真执行了，再打印一行；不碰真实 exprun / state-dir
                c["steps"] = [f"touch ran_{c['name']}; printf {c['name']}-stub"]
        ledger = next(c for c in table["commands"] if c["name"] == "exprun_ledger")
        ledger["steps"] = ["touch ran_exprun_ledger; printf ledger-%s {job}"]
        cls.table = cls.tmp / "cmd_table.json"
        cls.table.write_text(json.dumps(table, ensure_ascii=False), encoding="utf-8")
        cls.home = cls.tmp / "cmd_home"

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def setUp(self):
        for f in self.tmp.glob("ran_*"):
            f.unlink()
        shutil.rmtree(self.home, ignore_errors=True)

    def server(self, **extra):
        env = {"CMD_TABLE": str(self.table), "CMD_HOME": str(self.home), "GSB_CMD": "1",
               "GSB_TOOLS_ONLY": "cmd_list,cmd_run", "GSB_LOG_DIR": str(self.tmp / "logs")}
        env.update({k: v for k, v in extra.items() if v is not None})
        return Server(env, self.tmp)

    def audit(self):
        p = self.home / "audit.jsonl"
        return [json.loads(x)["name"] for x in p.read_text().splitlines()] if p.is_file() else []

    def run_cmd(self, s, name, args=None):
        return json.loads(s.call("cmd_run", {"name": name, "args": args or {}}))

    def test_whitelist_lists_only_four(self):
        s = self.server(GSB_CMD_ONLY=",".join(sorted(READ4)))
        try:
            self.assertEqual(listed(s.call("cmd_list", {}), self.known), READ4)
            self.assertEqual(listed(s.tool("cmd_run")["description"], self.known), READ4)
            self.assertIn("exprun_ledger [read]", s.call("cmd_list", {"name": "exprun_ledger"}))
            for name in ("show", "exprun_fetch", "exprun_submit", "job", "run_test"):
                self.assertEqual(s.call("cmd_list", {"name": name}), "指令不存在或无权限。", name)
            instr = s.req("initialize")["result"]["instructions"]
            self.assertIn("exprun_ledger", instr)
            self.assertIn("只有流程能做", instr)
        finally:
            s.close()

    def test_whitelist_rejects_without_calling_cmd(self):
        s = self.server(GSB_CMD_ONLY=",".join(sorted(READ4)))
        try:
            for name, args in (("exprun_fetch", {}), ("exprun_submit", {"job": "abc1"}),
                               ("show", {"path": "x.txt"}), ("job", {"action": "list"}), (123, {})):
                r = self.run_cmd(s, name, args)
                self.assertEqual(r["status"], "rejected", name)
                self.assertIn("只能用这些指令", r["reason"], name)
                self.assertEqual(set(r), {"status", "exit_code", "output", "job", "reason"})
            self.assertEqual(list(self.tmp.glob("ran_*")), [], "白名单外的一条都没执行")
            self.assertEqual(self.audit(), [], "没调 cmd（cmd.run_as 会写审计）")
            r = self.run_cmd(s, "exprun_ledger", {"job": "abc1"})
            self.assertEqual((r["status"], r["output"]), ("ok", "ledger-abc1"), r)
            self.assertTrue((self.tmp / "ran_exprun_ledger").exists())
            self.assertEqual(self.audit(), ["exprun_ledger"], "白名单里的走到 cmd")
        finally:
            s.close()

    def test_whitelist_cannot_loosen_cmd_policy(self):
        """白名单写了 spend / write 指令：cmd.py 照样按调用方拒，列表里也没有。"""
        for caller in (None, "small_model", "tool_call"):
            s = self.server(GSB_CMD_ONLY="exprun_ledger,exprun_submit,exprun_confirm", GSB_CMD_CALLER=caller)
            try:
                for name in ("exprun_submit", "exprun_confirm"):
                    r = self.run_cmd(s, name, {"job": "abc1"})
                    self.assertEqual(r["status"], "rejected", (caller, name))
                    self.assertIn("caller: not permitted", r["reason"], (caller, name))
                self.assertFalse((self.tmp / "ran_exprun_submit").exists())
                self.assertFalse((self.tmp / "ran_exprun_confirm").exists())
                self.assertEqual(listed(s.call("cmd_list", {}), self.known), {"exprun_ledger"}, caller)
                self.assertEqual(s.call("cmd_list", {"name": "exprun_submit"}), "指令不存在或无权限。")
            finally:
                s.close()

    def test_empty_whitelist_rejects_all(self):
        s = self.server(GSB_CMD_ONLY="")
        try:
            self.assertEqual(listed(s.call("cmd_list", {}), self.known), set())
            self.assertEqual(self.run_cmd(s, "exprun_ledger")["status"], "rejected")
            self.assertEqual(self.audit(), [])
        finally:
            s.close()

    def test_no_whitelist_unchanged(self):
        """不设 GSB_CMD_ONLY：small_model 能看到的 read 指令照旧都列出，权限仍由 cmd.py 判。"""
        s = self.server()
        try:
            names = listed(s.call("cmd_list", {}), self.known)
            self.assertTrue(READ4 | {"show", "job", "run_test"} <= names, names)
            self.assertNotIn("exprun_submit", names)
            self.assertIn("show [read]", s.call("cmd_list", {"name": "show"}))
            r = self.run_cmd(s, "exprun_fetch", {})
            self.assertEqual(r["status"], "rejected")
            self.assertIn("caller: not permitted", r["reason"], "白名单没设：拒绝来自 cmd.py")
            r = self.run_cmd(s, "exprun_ledger", {"job": "abc1"})
            self.assertEqual((r["status"], r["output"]), ("ok", "ledger-abc1"))
            self.assertNotIn("只有流程能做", s.req("initialize")["result"]["instructions"])
        finally:
            s.close()


class Cards(unittest.TestCase):
    def test_cards_have_exprun(self):
        for name in CARDS:
            d = json.loads((ROOT / "workflow_demo/agents" / name / "agent.json").read_text(encoding="utf-8"))
            self.assertIn("exprun", d["agentic"].get("mcp_tools", []), name)
            self.assertNotIn("mcp__gsb__cmd_run", d["agentic"]["allowed_tools"], "放行名由 agent_mcp 加，不写进卡")

    def test_cards_load(self):
        """编排按 GSB_AGENT_TOOLS 校验 mcp_tools：四张卡都能加载，mcp_tools 带进调用参数。"""
        from verbs.workflow import _agents as ag
        from tools.dsl import DSLEngine
        tmp = Path(tempfile.mkdtemp(prefix="exprun_cards_"))
        try:
            # 拷到临时目录再加载：load_agent 会建 agentic.cwd（work/{project}）
            for name in CARDS:
                shutil.copytree(ROOT / "workflow_demo/agents" / name, tmp / "agents" / name)
            eng = DSLEngine(workdir=tmp, verbose=False)
            eng.vars["project"] = "exp_proj"
            for name in CARDS:
                prof = ag.load_agent(eng, name)
                self.assertIn("exprun", prof["agentic"]["mcp_tools"], name)
                servers, allowed = llm_router.agent_mcp(prof["agentic"]["mcp_tools"])
                want = ["mcp__gsb__cmd_list", "mcp__gsb__cmd_run"]
                if name in ("EXP_ENGINEER", "EXP_ENGINEER_SENIOR"):
                    want += ["mcp__gsb__probe", "mcp__gsb__probe_wait"]
                self.assertEqual(allowed, want, name)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
