"""`.wf` 流程文件静态解析与 v4 流程/README 静态检查测试。"""

from collections import deque
import json
import pathlib
import re

import pytest

from devtools.wfcheck import load_wf
from tests.repo_paths import V3_WF, V4_WF

ROOT = pathlib.Path(__file__).resolve().parent.parent
FRAGMENT_PATH = ROOT / "exprun_cmd_table.fragment.json"
README_PATH = ROOT / "README.md"


def _write_wf(tmp_path: pathlib.Path, content: str, name: str = "sample.wf") -> pathlib.Path:
    p = tmp_path / name
    p.write_text(content, encoding="utf-8")
    return p


def test_load_wf_valid_sample_returns_cfg(tmp_path):
    wf = _write_wf(
        tmp_path,
        """# sample workflow
清空 done
规划
    任务 制定计划
    角色 EXP_PLANNER
    格式 exp_plan
    记录 plan
标记:loop
如果 plan.ok == 是
    花钱确认
        任务 确认花钱
        角色 HUMAN
        格式 exp_spend_v4
        记录 sp
    提交
        指令 exprun_submit job=j1
        格式 exp_check
        记录 sub
    跳转 loop 最大 10
收尾
    任务 汇总结果
    角色 SCRIBE
    记录 report
""",
    )
    cfg = load_wf(wf)
    nodes = cfg["nodes"]
    assert len(nodes) == 4

    by_name = {nid.split(":", 1)[1]: (nid, info) for nid, info in nodes.items()}
    plan_id, plan = by_name["规划"]
    confirm_id, confirm = by_name["花钱确认"]
    submit_id, submit = by_name["提交"]
    end_id, end = by_name["收尾"]

    assert cfg["start"] == plan_id
    assert plan["kind"] == "agent"
    assert plan["command"] is None
    assert plan["format"] == "exp_plan"
    assert set(plan["next"]) == {confirm_id, end_id}

    assert confirm["kind"] == "human"
    assert confirm["command"] is None
    assert confirm["format"] == "exp_spend_v4"
    assert confirm["next"] == [submit_id]

    assert submit["kind"] == "command"
    assert submit["command"] == "exprun_submit"
    assert submit["format"] == "exp_check"
    assert set(submit["next"]) == {confirm_id, end_id}

    assert end["kind"] == "agent"
    assert end["command"] is None
    assert end["format"] is None
    assert end["next"] == []


@pytest.mark.parametrize(
    "bad_content",
    [
        "",
        "    规划\n        角色 A\n        记录 r\n",
        "规划\n\t角色 A\n\t记录 r\n",
        "如果 x == 1\n    规划\n        角色 A\n        记录 r\n  坏缩进\n",
        "未知语句没有子块\n",
        "缺记录\n    角色 EXP_PLANNER\n",
        "指令冲突\n    指令 exprun_status job=j1\n    角色 EXP_ENGINEER\n    记录 r\n",
        "重复标记\n    角色 A\n    记录 r\n标记:dup\n标记:dup\n",
        "跳转超限\n    角色 A\n    记录 r\n标记:loop\n跳转 loop 最大 1001\n",
    ],
)
def test_load_wf_invalid_syntax_raises_value_error(tmp_path, bad_content):
    wf = _write_wf(tmp_path, bad_content, "bad.wf")
    with pytest.raises(ValueError):
        load_wf(wf)


def test_load_wf_invalid_utf8_raises_value_error(tmp_path):
    wf = tmp_path / "binary.wf"
    wf.write_bytes(b"\xff\xfe\x00\x80")
    with pytest.raises(ValueError):
        load_wf(wf)


def test_load_wf_jump_to_missing_label_raises_value_error(tmp_path):
    wf = _write_wf(
        tmp_path,
        """规划
    角色 EXP_PLANNER
    记录 plan
跳转 nonexistent 最大 5
""",
    )
    with pytest.raises(ValueError):
        load_wf(wf)


def test_load_wf_jump_into_inner_block_raises_value_error(tmp_path):
    wf = _write_wf(
        tmp_path,
        """如果 flag == 1
    标记:inner
    内部节点
        角色 EXP_PLANNER
        记录 x
跳转 inner 最大 3
""",
    )
    with pytest.raises(ValueError):
        load_wf(wf)


@pytest.mark.needs_agent_mcp
def test_load_wf_parses_exp_task_v3():
    if not V3_WF.exists():
        print(f"SKIP: {V3_WF} 不存在")
        pytest.skip(f"{V3_WF} 不存在")
    cfg = load_wf(V3_WF)
    assert cfg["start"] in cfg["nodes"]
    nodes = cfg["nodes"]
    assert any(n["kind"] == "human" and n["format"] == "exp_spend" for n in nodes.values())
    assert any(n["kind"] == "command" and n["command"] == "exp_check" for n in nodes.values())
    assert any(n["kind"] == "agent" and n["format"] == "exp_next" for n in nodes.values())
    assert any(n["next"] == [] for n in nodes.values())


def _reachable(
    nodes: dict[str, dict],
    starts: list[str],
    blocked: set[str] | None = None,
) -> set[str]:
    blocked = blocked or set()
    visited: set[str] = set()
    queue: deque[str] = deque()
    for s in starts:
        if s not in blocked and s not in visited:
            visited.add(s)
            queue.append(s)
    while queue:
        cur = queue.popleft()
        for nxt in nodes[cur]["next"]:
            if nxt not in blocked and nxt not in visited:
                visited.add(nxt)
                queue.append(nxt)
    return visited


def _nodes_on_paths_to_targets(
    nodes: dict[str, dict],
    starts: list[str],
    targets: set[str],
) -> set[str]:
    """各起点到终点上可能出现的全部节点（路径是简单路径、不穿过其他终点）。
    对每个起点 s：从 s 正向可达（终点只收不展开、不回到 s）与能反向到达某终点（不穿过终点、不经过 s）
    的节点取交集，再并上 s。两次 BFS，多项式时间。
    不枚举简单路径：「过某节点的简单路径是否存在」在一般有向图上是 NP 难，这里按「s 不能重入」
    这一最主要的环约束剪枝，仍是保守的（可能多报，不会漏报：任何简单路径上的节点都在结果里）。"""
    preds: dict[str, list[str]] = {nid: [] for nid in nodes}
    for nid, info in nodes.items():
        for nxt in info["next"]:
            preds[nxt].append(nid)

    result: set[str] = set()
    for s in dict.fromkeys(starts):
        if s in targets:
            result.add(s)
            continue
        forward = {s}
        queue: deque[str] = deque([s])
        while queue:
            cur = queue.popleft()
            if cur in targets:
                continue
            for nxt in nodes[cur]["next"]:
                if nxt != s and nxt not in forward:
                    forward.add(nxt)
                    queue.append(nxt)

        backward = {t for t in targets if t in nodes}
        queue = deque(backward)
        while queue:
            cur = queue.popleft()
            for prev in preds[cur]:
                if prev == s or prev in backward or prev in targets:
                    continue
                backward.add(prev)
                queue.append(prev)

        both = forward & backward
        if both & targets:
            result |= both | {s}
    return result


def _nodes_with_command(nodes: dict[str, dict], cmd: str) -> list[str]:
    return [nid for nid, info in nodes.items() if info["command"] == cmd]


def _line_no(nid: str) -> int:
    head, _ = nid.split(":", 1)
    assert head.startswith("L")
    return int(head[1:])


@pytest.fixture(scope="module")
def v4_cfg() -> dict:
    assert V4_WF.is_file(), f"缺少流程文件：{V4_WF}"
    return load_wf(V4_WF)


def test_load_wf_parses_exp_task_v4(v4_cfg):
    nodes = v4_cfg["nodes"]
    assert v4_cfg["start"] in nodes
    assert any(n["next"] == [] for n in nodes.values())


def test_v4_main_path_command_order(v4_cfg):
    expected_order = [
        "exprun_manifest_build",
        "exprun_manifest_verify",
        "exprun_preflight",
        "exprun_prereg_check",
        "exprun_confirm",
        "exprun_submit",
        "exprun_watch",
        "exprun_status",
        "exprun_fetch",
        "exprun_stop",
    ]
    nodes = v4_cfg["nodes"]
    cmd_nodes = {}
    for cmd in expected_order:
        matches = _nodes_with_command(nodes, cmd)
        assert matches, f"v4 缺少指令节点：{cmd}"
        cmd_nodes[cmd] = min(matches, key=_line_no)

    # 1) 沿主路径（源码顺序）第一次出现的位置严格递增
    line_positions = [_line_no(cmd_nodes[cmd]) for cmd in expected_order]
    assert line_positions == sorted(line_positions)
    assert len(set(line_positions)) == len(expected_order)

    # 2) 在控制流图中存在从 start 依次经过这 10 个指令节点的主路径
    cur_starts = [v4_cfg["start"]]
    for cmd in expected_order:
        target = cmd_nodes[cmd]
        reach = _reachable(nodes, cur_starts)
        assert target in reach, f"无法从前置节点到达 {cmd}"
        cur_starts = [target]

    # 且从 exprun_submit 可经 exprun_watch -> exprun_status -> exprun_fetch -> exprun_stop 顺序到达
    for a, b in zip(expected_order, expected_order[1:]):
        assert cmd_nodes[b] in _reachable(nodes, [cmd_nodes[a]]), f"{a} 后不可达 {b}"


def test_v4_submit_and_retry_require_confirm(v4_cfg):
    nodes = v4_cfg["nodes"]
    start = v4_cfg["start"]
    confirms = set(_nodes_with_command(nodes, "exprun_confirm"))
    submits = set(_nodes_with_command(nodes, "exprun_submit"))
    retries = set(_nodes_with_command(nodes, "exprun_retry"))
    assert confirms and submits and retries

    full_reach = _reachable(nodes, [start])
    assert submits <= full_reach
    assert retries <= full_reach

    without_confirm = _reachable(nodes, [start], blocked=confirms)
    assert not (submits & without_confirm)
    assert not (retries & without_confirm)


def test_v4_confirm_requires_human_exp_spend_v4(v4_cfg):
    nodes = v4_cfg["nodes"]
    start = v4_cfg["start"]
    confirms = set(_nodes_with_command(nodes, "exprun_confirm"))
    spend_humans = {
        nid
        for nid, info in nodes.items()
        if info["kind"] == "human" and info["format"] == "exp_spend_v4"
    }
    assert confirms and spend_humans
    assert confirms <= _reachable(nodes, [start])

    without_human = _reachable(nodes, [start], blocked=spend_humans)
    assert not (confirms & without_human)


def test_v4_submit_to_terminal_requires_stop(v4_cfg):
    nodes = v4_cfg["nodes"]
    submits = _nodes_with_command(nodes, "exprun_submit")
    stops = set(_nodes_with_command(nodes, "exprun_stop"))
    terminals = {nid for nid, info in nodes.items() if info["next"] == []}
    assert submits and stops and terminals

    full_reach = _reachable(nodes, submits)
    assert terminals & full_reach, "从 exprun_submit 出发应可达至少一个终点"

    without_stop = _reachable(nodes, submits, blocked=stops)
    assert not (terminals & without_stop)


def test_v4_submit_to_fetch_simple_paths_are_commands_only(v4_cfg):
    nodes = v4_cfg["nodes"]
    submits = _nodes_with_command(nodes, "exprun_submit")
    fetches = set(_nodes_with_command(nodes, "exprun_fetch"))
    assert submits and fetches

    on_paths = _nodes_on_paths_to_targets(nodes, submits, fetches)
    assert on_paths & fetches, "从 exprun_submit 到 exprun_fetch 至少应有一条路径"
    non_cmd = sorted(nid for nid in on_paths if nodes[nid]["kind"] != "command")
    assert not non_cmd, f"submit 到 fetch 路径存在非指令节点：{non_cmd}"


def test_nodes_on_paths_to_targets_catches_model_node_between_submit_and_fetch():
    # 反例：submit -> 模型节点 -> fetch，另有一条纯指令分支；检查必须报出模型节点
    nodes = {
        "s": {"kind": "command", "next": ["a", "m", "d"]},
        "a": {"kind": "command", "next": ["f"]},
        "m": {"kind": "task", "next": ["f"]},
        "f": {"kind": "command", "next": ["x"]},
        "x": {"kind": "task", "next": []},  # fetch 之后的节点不在路径上
        "d": {"kind": "task", "next": []},  # 不通往 fetch 的分支
    }
    on_paths = _nodes_on_paths_to_targets(nodes, ["s"], {"f"})
    assert on_paths == {"s", "a", "m", "f"}
    assert [n for n in on_paths if nodes[n]["kind"] != "command"] == ["m"]


def test_nodes_on_paths_to_targets_handles_cycles_and_stops_at_other_fetch():
    nodes = {
        "s": {"kind": "command", "next": ["a"]},
        "a": {"kind": "command", "next": ["s", "f1"]},  # 环 a -> s
        "f1": {"kind": "command", "next": ["m"]},
        "m": {"kind": "task", "next": ["f2"]},  # 经过 f1 之后才到 f2，不算 submit 到 fetch 的路径
        "f2": {"kind": "command", "next": []},
    }
    assert _nodes_on_paths_to_targets(nodes, ["s"], {"f1", "f2"}) == {"s", "a", "f1"}
    assert _nodes_on_paths_to_targets(nodes, ["s"], {"zz"}) == set()


def test_v4_exprun_commands_in_workflow_allow_and_v4_formats_only(v4_cfg):
    frag = json.loads(FRAGMENT_PATH.read_text(encoding="utf-8"))
    allow = set(frag["workflow_allow"])
    nodes = v4_cfg["nodes"]

    exprun_cmds = {
        info["command"]
        for info in nodes.values()
        if info["command"] and info["command"].startswith("exprun_")
    }
    assert exprun_cmds, "v4 中未引用任何 exprun_ 指令"
    assert exprun_cmds <= allow, f"未在 workflow_allow 中的指令：{exprun_cmds - allow}"

    formats = {info["format"] for info in nodes.values() if info["format"] is not None}
    assert "exp_spend_v4" in formats
    assert "exp_next_v4" in formats
    assert "exp_spend" not in formats
    assert "exp_next" not in formats


def test_v4_exprun_command_params_match_fragment():
    frag = json.loads(FRAGMENT_PATH.read_text(encoding="utf-8"))
    entries = frag["entries"]
    cmd_re = re.compile(r"^\s*指令\s+(exprun_[a-z0-9_]+)((?:\s+[A-Za-z_]\w*=\S+)*)\s*$")
    found = 0
    for line in V4_WF.read_text(encoding="utf-8").splitlines():
        m = cmd_re.match(line)
        if not m:
            continue
        found += 1
        cmd_name = m.group(1)
        assert cmd_name in entries, f"未知 exprun_ 指令：{cmd_name}"
        passed = {pair.partition("=")[0] for pair in m.group(2).split()}
        declared = entries[cmd_name]["params"]
        assert passed <= set(declared), f"{cmd_name} 传入未声明参数：{passed - set(declared)}"
        required = {p for p, spec in declared.items() if spec.get("required")}
        assert required <= passed, f"{cmd_name} 缺少必填参数：{required - passed}"
    assert found >= 12


# v5（exp_task_v5.wf）只改上下文，exprun 指令节点和 v4 的结构约束要原样保留：复用上面 v4 的检查，换成 v5 的图。
V5_WF = V4_WF.with_name("exp_task_v5.wf")


@pytest.fixture(scope="module")
def v5_cfg() -> dict:
    assert V5_WF.is_file(), f"缺少流程文件：{V5_WF}"
    return load_wf(V5_WF)


def test_load_wf_parses_exp_task_v5(v5_cfg):
    test_load_wf_parses_exp_task_v4(v5_cfg)


def test_v5_main_path_command_order(v5_cfg):
    test_v4_main_path_command_order(v5_cfg)


def test_v5_submit_and_retry_require_confirm(v5_cfg):
    test_v4_submit_and_retry_require_confirm(v5_cfg)


def test_v5_confirm_requires_human_exp_spend_v4(v5_cfg):
    test_v4_confirm_requires_human_exp_spend_v4(v5_cfg)


def test_v5_submit_to_terminal_requires_stop(v5_cfg):
    test_v4_submit_to_terminal_requires_stop(v5_cfg)


def test_v5_submit_to_fetch_simple_paths_are_commands_only(v5_cfg):
    test_v4_submit_to_fetch_simple_paths_are_commands_only(v5_cfg)


def test_v5_exprun_commands_in_workflow_allow_and_v4_formats_only(v5_cfg):
    test_v4_exprun_commands_in_workflow_allow_and_v4_formats_only(v5_cfg)


def test_v5_exprun_command_lines_same_as_v4():
    """v5 的 exprun 指令行（命令名和参数）和 v4 逐行一致：参数与 fragment 的核对由 v4 的用例负责。"""
    cmd_re = re.compile(r"^\s*指令\s+exprun_[a-z0-9_]+.*$")

    def lines(path):
        return [ln.strip() for ln in path.read_text(encoding="utf-8").splitlines() if cmd_re.match(ln)]

    assert len(lines(V5_WF)) >= 12
    assert lines(V5_WF) == lines(V4_WF)


def test_v5_done_snapshots_are_slim():
    """v5 的 done / subdone 只存标量和投影：不存整份 step、bad、可变列表 sub；验收、执行不拿 done。"""
    text = V5_WF.read_text(encoding="utf-8")
    stores = [ln.strip() for ln in text.splitlines() if re.match(r"^\s*存储 (done|subdone) ", ln)]
    assert len(stores) >= 9
    for ln in stores:
        pairs = ln.split()[2:]
        assert all("=" in p for p in pairs), ln
        keys = {p.partition("=")[0] for p in pairs}
        refs = {p.partition("=")[2] for p in pairs}
        assert not keys & {"step", "bad", "parent"}, ln
        assert not refs & {"sub", "cur.0", "nx", "acc", "r", "bad", "pacc", "sub.0"}, ln
    texts = re.findall(r"^(\s*)(执行|验收|升档验收)\n((?:\1    .*\n)+)", text, re.MULTILINE)
    assert len(texts) == 3
    for _, name, body in texts:
        ctx = re.search(r"^\s*文本 (.*)$", body, re.MULTILINE).group(1).split()
        assert "done" not in ctx and not any(t.startswith("next=") for t in ctx), (name, ctx)


def test_readme_section5_table_covers_one_to_ten():
    text = README_PATH.read_text(encoding="utf-8")
    m = re.search(
        r"^##\s+决议第五节对照表\s*\n(.*?)(?=^##\s+|\Z)",
        text,
        re.MULTILINE | re.DOTALL,
    )
    assert m is not None, "README.md 缺少「决议第五节对照表」"
    section = m.group(1)
    markers = ("①", "②", "③", "④", "⑤", "⑥", "⑦", "⑧", "⑨", "⑩")
    for mark in markers:
        row_lines = [
            ln for ln in section.splitlines()
            if ln.strip().startswith("|") and mark in ln
        ]
        assert len(row_lines) == 1, f"对照表应恰有一行包含 {mark}"
        cols = [c.strip() for c in row_lines[0].strip().strip("|").split("|")]
        assert len(cols) >= 3 and cols[2], f"{mark} 缺少第三列对应落点"
        has_test_ref = "::test_" in cols[2]
        has_defer_reason = "依赖合并，本批不测" in cols[2] and len(cols[2]) > len("依赖合并，本批不测")
        assert has_test_ref or has_defer_reason, (
            f"{mark} 第三列须写明 测试文件::测试名 或「依赖合并，本批不测」及原因：{cols[2]}"
        )
