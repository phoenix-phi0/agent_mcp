"""exprun.platforms 基础测试：占位适配器、get_platform 工厂、静态约束。

依据 platform 模块约定（provides / acceptance / errors）编写。
'stub' 分支依赖 exprun.platforms.stub（第2项），本文件不测。
"""

import ast
import hashlib
import json
import pathlib

import pytest

from exprun.errors import ExprunError
from exprun.platforms import get_platform
from exprun.platforms.autodl import AutoDLPlatform
from exprun.platforms.base import Platform
from exprun.platforms.colab import ColabPlatform
from exprun.platforms.kaggle import KagglePlatform
from exprun.platforms.stub import HOOKS, StubPlatform

# colab、kaggle 已是真实适配器（调本项目现有工具），测试见 tests/test_colab_platform.py、
# tests/test_kaggle_platform.py；只有 autodl 仍是占位。
PLACEHOLDER_NAMES = ["autodl"]
PLACEHOLDER_CLASSES = {
    "autodl": AutoDLPlatform,
}

PLATFORM_DIR = pathlib.Path(__file__).resolve().parent.parent / "exprun" / "platforms"

# 每个方法及一组合法实参，用于验证其抛出 PLATFORM_UNSUPPORTED。
OPS = [
    ("find", ("job-001", 0)),
    ("submit", ("job-001", 0, {}, {}, False)),
    ("poll", ("remote-1",)),
    ("list_outputs", ("remote-1",)),
    ("read_output", ("remote-1", "out/a.txt", 0, 16)),
    ("stop", ("remote-1",)),
]


def test_get_platform_returns_colab_adapter(tmp_path):
    platform = get_platform("colab", tmp_path)
    assert isinstance(platform, ColabPlatform)
    assert platform.name == "colab"


def test_get_platform_returns_kaggle_adapter(tmp_path):
    platform = get_platform("kaggle", tmp_path)
    assert isinstance(platform, KagglePlatform)
    assert platform.name == "kaggle"
    assert platform.capabilities() == {"self_stop": True}


@pytest.mark.parametrize("name", PLACEHOLDER_NAMES)
def test_get_platform_returns_placeholder_adapter(name, tmp_path):
    platform = get_platform(name, tmp_path)

    assert isinstance(platform, Platform)
    assert isinstance(platform, PLACEHOLDER_CLASSES[name])
    assert platform.name == name


@pytest.mark.parametrize("name", PLACEHOLDER_NAMES)
def test_placeholder_capabilities_declares_no_self_stop(name, tmp_path):
    platform = get_platform(name, tmp_path)

    assert platform.capabilities() == {"self_stop": False}


@pytest.mark.parametrize("name", PLACEHOLDER_NAMES)
@pytest.mark.parametrize("op, args", OPS, ids=[op for op, _ in OPS])
def test_placeholder_operations_raise_platform_unsupported(name, op, args, tmp_path):
    platform = get_platform(name, tmp_path)

    with pytest.raises(ExprunError) as excinfo:
        getattr(platform, op)(*args)

    assert excinfo.value.code == "PLATFORM_UNSUPPORTED"
    assert excinfo.value.detail == {"platform": name, "op": op}


def test_unknown_platform_name_raises_platform_unsupported(tmp_path):
    with pytest.raises(ExprunError) as excinfo:
        get_platform("unknown", tmp_path)

    assert excinfo.value.code == "PLATFORM_UNSUPPORTED"
    assert excinfo.value.detail == {"platform": "unknown"}


def test_get_platform_does_not_write_state_dir(tmp_path):
    state_dir = tmp_path / "state"
    state_dir.mkdir()

    for name in PLACEHOLDER_NAMES:
        platform = get_platform(name, state_dir)
        platform.capabilities()
        with pytest.raises(ExprunError):
            platform.poll("remote-1")

    assert list(state_dir.iterdir()) == []


FORBIDDEN_MODULES = {"socket", "urllib", "http", "requests", "subprocess"}


@pytest.mark.parametrize("name", PLACEHOLDER_NAMES)
def test_placeholder_source_has_no_network_or_process_imports(name):
    source_path = PLATFORM_DIR / f"{name}.py"
    tree = ast.parse(source_path.read_text(encoding="utf-8"))

    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module.split(".")[0])

    assert imported.isdisjoint(FORBIDDEN_MODULES), sorted(imported & FORBIDDEN_MODULES)


@pytest.mark.parametrize("name", PLACEHOLDER_NAMES)
def test_placeholder_source_has_no_open_call(name):
    source = (PLATFORM_DIR / f"{name}.py").read_text(encoding="utf-8")

    assert "open(" not in source


# ---------------------------------------------------------------------------
# StubPlatform 测试
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _clear_stub_hooks():
    HOOKS.clear()
    yield
    HOOKS.clear()


def _write_control(state_dir: pathlib.Path, data: dict) -> None:
    remote_dir = state_dir / "stub_remote"
    remote_dir.mkdir(parents=True, exist_ok=True)
    (remote_dir / "control.json").write_text(json.dumps(data), encoding="utf-8")


def _read_calls(state_dir: pathlib.Path) -> list[dict]:
    calls_path = state_dir / "stub_remote" / "calls.jsonl"
    if not calls_path.exists():
        return []
    lines = [line for line in calls_path.read_text(encoding="utf-8").splitlines() if line]
    return [json.loads(line) for line in lines]


def _tree_digest(root: pathlib.Path) -> str:
    h = hashlib.sha256()
    if not root.exists():
        return h.hexdigest()
    for p in sorted(root.rglob("*"), key=lambda x: x.relative_to(root).as_posix()):
        rel = p.relative_to(root).as_posix().encode("utf-8")
        h.update(rel)
        if p.is_file():
            h.update(b"F")
            h.update(p.read_bytes())
        elif p.is_dir():
            h.update(b"D")
    return h.hexdigest()


def test_get_platform_stub_returns_stub_platform(state_dir):
    platform = get_platform("stub", state_dir)

    assert isinstance(platform, Platform)
    assert isinstance(platform, StubPlatform)
    assert platform.name == "stub"
    assert platform.capabilities() == {"self_stop": True}


def test_stub_submit_idempotent_and_attempt_distinct(state_dir):
    platform = get_platform("stub", state_dir)

    first = platform.submit("job-001", 1, {"job": "job-001"}, {"files": []}, True)
    second = platform.submit("job-001", 1, {"job": "job-001"}, {"files": []}, True)
    other = platform.submit("job-001", 2, {"job": "job-001"}, {"files": []}, True)

    assert first == {"remote_id": "stub-job-001-1", "self_stop": True}
    assert second == first
    assert other == {"remote_id": "stub-job-001-2", "self_stop": True}

    calls = _read_calls(state_dir)
    submit_calls = [c for c in calls if c["op"] == "submit"]
    assert submit_calls == [
        {"op": "submit", "job": "job-001", "attempt": 1, "remote_id": "stub-job-001-1"},
        {"op": "submit", "job": "job-001", "attempt": 2, "remote_id": "stub-job-001-2"},
    ]


def test_stub_submit_error_before_and_after_create(state_dir):
    platform = get_platform("stub", state_dir)

    _write_control(state_dir, {"submit_error": "before_create"})
    with pytest.raises(ExprunError) as exc_before:
        platform.submit("job-err", 1, {}, {}, False)
    assert exc_before.value.code == "PLATFORM_ERROR"
    assert exc_before.value.detail["op"] == "submit"
    assert platform.find("job-err", 1) is None
    assert _read_calls(state_dir) == []

    _write_control(state_dir, {"submit_error": "after_create"})
    with pytest.raises(ExprunError) as exc_after:
        platform.submit("job-err", 2, {}, {}, False)
    assert exc_after.value.code == "PLATFORM_ERROR"
    assert exc_after.value.detail["op"] == "submit"
    assert platform.find("job-err", 2) == "stub-job-err-2"
    assert len(_read_calls(state_dir)) == 1


def test_stub_self_stop_disabled_by_control(state_dir):
    _write_control(state_dir, {"self_stop": False})
    platform = get_platform("stub", state_dir)

    assert platform.capabilities() == {"self_stop": False}
    res = platform.submit("job-ss", 1, {}, {}, True)
    assert res == {"remote_id": "stub-job-ss-1", "self_stop": False}

    run_json = json.loads(
        (state_dir / "stub_remote" / "runs" / "stub-job-ss-1" / "run.json").read_text(
            encoding="utf-8"
        )
    )
    assert run_json["self_stop"] is False


def test_stub_readonly_ops_and_outputs(state_dir):
    _write_control(state_dir, {"cost_cny": 12.5})
    platform = get_platform("stub", state_dir)
    res = platform.submit("job-ro", 1, {}, {}, True)
    rid = res["remote_id"]

    run_dir = state_dir / "stub_remote" / "runs" / rid
    outputs_dir = run_dir / "outputs"
    (outputs_dir / "sub").mkdir(parents=True, exist_ok=True)
    (outputs_dir / "b.bin").write_bytes(b"0123456789")
    (outputs_dir / "sub" / "a.txt").write_bytes(b"hello")

    # 模拟远端推进 phase
    run_data = json.loads((run_dir / "run.json").read_text(encoding="utf-8"))
    run_data["phase"] = "DONE"
    (run_dir / "run.json").write_text(json.dumps(run_data), encoding="utf-8")

    before_digest = _tree_digest(state_dir)

    assert platform.find("job-ro", 1) == rid
    assert platform.find("job-ro", 99) is None
    assert platform.capabilities() == {"self_stop": True}

    polled = platform.poll(rid)
    assert polled == {
        "phase": "DONE",
        "instance_alive": True,
        "cost_cny": 12.5,
        "message": "",
    }

    listed = platform.list_outputs(rid)
    assert [item["path"] for item in listed] == ["b.bin", "sub/a.txt"]
    assert listed[0]["size"] == 10
    assert listed[0]["sha256"] == hashlib.sha256(b"0123456789").hexdigest()
    assert listed[1]["size"] == 5

    assert platform.read_output(rid, "b.bin", 2, 4) == b"2345"
    assert platform.read_output(rid, "b.bin", 8, 10) == b"89"
    assert platform.read_output(rid, "b.bin", 100, 5) == b""
    assert platform.read_output(rid, "b.bin", 0, 0) == b""
    assert platform.read_output(rid, "sub/a.txt", 1, 3) == b"ell"

    after_digest = _tree_digest(state_dir)
    assert after_digest == before_digest


@pytest.mark.parametrize(
    "op, args",
    [
        ("poll", ("missing-id",)),
        ("list_outputs", ("missing-id",)),
        ("read_output", ("missing-id", "a.txt", 0, 10)),
        ("stop", ("missing-id",)),
    ],
)
def test_stub_missing_remote_id_raises_platform_error(state_dir, op, args):
    platform = get_platform("stub", state_dir)

    with pytest.raises(ExprunError) as excinfo:
        getattr(platform, op)(*args)
    assert excinfo.value.code == "PLATFORM_ERROR"
    assert excinfo.value.detail["op"] == op


@pytest.mark.parametrize("bad_path", ["nope.txt", "../run.json", "/etc/passwd", "a\\b", "\ud800"])
def test_stub_read_output_invalid_or_missing_path_raises_platform_error(state_dir, bad_path):
    platform = get_platform("stub", state_dir)
    rid = platform.submit("job-path", 1, {}, {}, False)["remote_id"]

    with pytest.raises(ExprunError) as excinfo:
        platform.read_output(rid, bad_path, 0, 10)
    assert excinfo.value.code == "PLATFORM_ERROR"
    assert excinfo.value.detail["op"] == "read_output"


def test_stub_stop_idempotent_and_stop_error(state_dir):
    _write_control(state_dir, {"stop_error": True, "cost_cny": 3.0})
    platform = get_platform("stub", state_dir)
    rid = platform.submit("job-stop", 1, {}, {}, False)["remote_id"]
    run_path = state_dir / "stub_remote" / "runs" / rid / "run.json"

    with pytest.raises(ExprunError) as excinfo:
        platform.stop(rid)
    assert excinfo.value.code == "PLATFORM_ERROR"
    assert excinfo.value.detail["op"] == "stop"
    assert json.loads(run_path.read_text(encoding="utf-8"))["instance_alive"] is True

    _write_control(state_dir, {"stop_error": False, "cost_cny": 3.5})
    first = platform.stop(rid)
    second = platform.stop(rid)

    assert first == {"stopped": True, "cost_cny": 3.5}
    assert second == {"stopped": True, "cost_cny": 3.5}
    assert json.loads(run_path.read_text(encoding="utf-8"))["instance_alive"] is False

    stop_calls = [c for c in _read_calls(state_dir) if c["op"] == "stop"]
    assert stop_calls == [
        {"op": "stop", "job": "job-stop", "attempt": 1, "remote_id": rid},
    ]


def test_stub_hooks_invoked_at_expected_points(state_dir):
    platform = get_platform("stub", state_dir)
    events: list[tuple[str, str | None]] = []

    HOOKS["before_submit"] = lambda: events.append(
        ("before_submit", platform.find("job-hook", 1))
    )
    HOOKS["after_submit"] = lambda: events.append(
        ("after_submit", platform.find("job-hook", 1))
    )
    HOOKS["before_stop"] = lambda: events.append(
        ("before_stop", platform.find("job-hook", 1))
    )

    rid = platform.submit("job-hook", 1, {}, {}, False)["remote_id"]
    # 幂等二次 submit 不再触发 submit hooks
    platform.submit("job-hook", 1, {}, {}, False)
    platform.stop(rid)

    assert events == [
        ("before_submit", None),
        ("after_submit", rid),
        ("before_stop", rid),
    ]


def test_stub_unpaired_surrogate_job_raises_input_invalid(state_dir):
    platform = get_platform("stub", state_dir)

    with pytest.raises(ExprunError) as excinfo:
        platform.submit("bad-\ud800", 1, {}, {}, False)
    assert excinfo.value.code == "INPUT_INVALID"


# ---------------------------------------------------------------------------
# 第3项补充：边界、不变量、HOOKS 生命周期
# ---------------------------------------------------------------------------


def _submit_with_outputs(state_dir, files, job="job-x", attempt=1):
    platform = get_platform("stub", state_dir)
    rid = platform.submit(job, attempt, {}, {}, False)["remote_id"]
    out = state_dir / "stub_remote" / "runs" / rid / "outputs"
    for rel, data in files.items():
        p = out / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
    return platform, rid


def _run_json(state_dir, rid):
    p = state_dir / "stub_remote" / "runs" / rid / "run.json"
    return json.loads(p.read_text(encoding="utf-8"))


def test_hooks_empty_at_test_start_a():
    HOOKS["before_submit"] = lambda: None
    assert set(HOOKS) == {"before_submit"}


def test_hooks_empty_at_test_start_b():
    # 上一个测试设置的回调必须已被 fixture 清掉
    assert HOOKS == {}


def test_hooks_fire_counts_and_order(state_dir):
    platform = get_platform("stub", state_dir)
    events = []

    def exists():
        return (state_dir / "stub_remote" / "runs" / "stub-job-cnt-1" / "run.json").exists()

    for key in ("before_submit", "after_submit", "before_stop"):
        HOOKS[key] = (lambda k: lambda: events.append((k, exists())))(key)

    assert events == []
    rid = platform.submit("job-cnt", 1, {}, {}, False)["remote_id"]
    assert events == [("before_submit", False), ("after_submit", True)]
    platform.stop(rid)
    assert events[-1] == ("before_stop", True)
    platform.submit("job-cnt", 1, {}, {}, False)
    names = [e[0] for e in events]
    assert names.count("before_submit") == 1
    assert names.count("after_submit") == 1
    assert names.count("before_stop") == 1


def test_before_submit_hook_exception_prevents_creation(state_dir):
    platform = get_platform("stub", state_dir)

    def boom():
        raise RuntimeError("hook")

    HOOKS["before_submit"] = boom
    with pytest.raises(RuntimeError):
        platform.submit("job-boom", 1, {}, {}, False)
    assert platform.find("job-boom", 1) is None
    assert _read_calls(state_dir) == []


def test_self_stop_false_control_run_json_consistent(state_dir):
    _write_control(state_dir, {"self_stop": False})
    platform = get_platform("stub", state_dir)
    res = platform.submit("job-ss", 1, {}, {}, True)
    assert res == {"remote_id": "stub-job-ss-1", "self_stop": False}
    assert _run_json(state_dir, res["remote_id"])["self_stop"] is False
    assert platform.capabilities() == {"self_stop": False}


def test_self_stop_request_matrix_with_default_control(state_dir):
    platform = get_platform("stub", state_dir)
    on = platform.submit("job-on", 1, {}, {}, True)
    off = platform.submit("job-off", 1, {}, {}, False)
    assert on["self_stop"] is True
    assert off["self_stop"] is False
    assert _run_json(state_dir, on["remote_id"])["self_stop"] is True
    assert _run_json(state_dir, off["remote_id"])["self_stop"] is False


def test_list_outputs_empty_dir_returns_empty_list(state_dir):
    platform, rid = _submit_with_outputs(state_dir, {})
    assert platform.list_outputs(rid) == []


def test_list_outputs_nested_posix_paths_size_sha(state_dir):
    files = {"a/b/c/deep.txt": b"deep", "top.bin": b"", "a/x.txt": b"xx"}
    platform, rid = _submit_with_outputs(state_dir, files)
    listed = platform.list_outputs(rid)
    assert [i["path"] for i in listed] == ["a/b/c/deep.txt", "a/x.txt", "top.bin"]
    for item in listed:
        data = files[item["path"]]
        assert item["size"] == len(data)
        assert item["sha256"] == hashlib.sha256(data).hexdigest()


def test_list_outputs_unknown_remote_id_detail_op(state_dir):
    platform = get_platform("stub", state_dir)
    with pytest.raises(ExprunError) as ei:
        platform.list_outputs("stub-nope-1")
    assert ei.value.code == "PLATFORM_ERROR"
    assert ei.value.detail["op"] == "list_outputs"


def test_read_output_boundaries(state_dir):
    platform, rid = _submit_with_outputs(state_dir, {"d/f.bin": b"0123456789"})
    p = "d/f.bin"
    assert platform.read_output(rid, p, 0, 3) == b"012"
    assert platform.read_output(rid, p, 4, 3) == b"456"
    assert platform.read_output(rid, p, 0, 100) == b"0123456789"
    assert platform.read_output(rid, p, 10, 5) == b""
    assert platform.read_output(rid, p, 11, 5) == b""
    assert platform.read_output(rid, p, 9, 5) == b"9"
    assert platform.read_output(rid, p, 3, 0) == b""


@pytest.mark.parametrize("bad", ["d/../../run.json", "..", "d/../../../x", "missing/f.bin", "d"])
def test_read_output_bad_paths_platform_error(state_dir, bad):
    platform, rid = _submit_with_outputs(state_dir, {"d/f.bin": b"abc"})
    with pytest.raises(ExprunError) as ei:
        platform.read_output(rid, bad, 0, 5)
    assert ei.value.code == "PLATFORM_ERROR"
    assert ei.value.detail["op"] == "read_output"


def test_read_output_unknown_remote_id_detail_op(state_dir):
    platform = get_platform("stub", state_dir)
    with pytest.raises(ExprunError) as ei:
        platform.read_output("stub-nope-1", "a", 0, 1)
    assert ei.value.code == "PLATFORM_ERROR"
    assert ei.value.detail["op"] == "read_output"


@pytest.mark.parametrize("op", ["find", "poll", "list_outputs", "read_output"])
def test_each_readonly_op_leaves_tree_hash_unchanged(state_dir, op):
    platform, rid = _submit_with_outputs(state_dir, {"s/a.txt": b"hello", "b": b"x"})
    before = _tree_digest(state_dir)
    if op == "find":
        platform.find("job-x", 1)
        platform.find("job-x", 7)
    elif op == "poll":
        platform.poll(rid)
    elif op == "list_outputs":
        platform.list_outputs(rid)
    else:
        platform.read_output(rid, "s/a.txt", 1, 3)
        platform.read_output(rid, "s/a.txt", 99, 3)
        with pytest.raises(ExprunError):
            platform.read_output(rid, "../run.json", 0, 3)
    assert _tree_digest(state_dir) == before


def test_find_does_not_create_stub_remote_dir(state_dir):
    platform = get_platform("stub", state_dir)
    assert platform.find("job-none", 1) is None
    assert not (state_dir / "stub_remote").exists()


def test_submit_error_after_create_leaves_single_call_line(state_dir):
    _write_control(state_dir, {"submit_error": "after_create"})
    platform = get_platform("stub", state_dir)
    with pytest.raises(ExprunError) as ei:
        platform.submit("job-ac", 1, {}, {}, False)
    assert ei.value.code == "PLATFORM_ERROR"
    assert ei.value.detail["op"] == "submit"
    assert platform.find("job-ac", 1) == "stub-job-ac-1"
    assert len(_read_calls(state_dir)) == 1


@pytest.mark.parametrize("name", PLACEHOLDER_NAMES)
def test_placeholder_source_no_forbidden_import_lines(name):
    import re

    source = (PLATFORM_DIR / f"{name}.py").read_text(encoding="utf-8")
    pat = r"^\s*(import|from)\s+(socket|urllib|http|requests|subprocess)\b"
    assert re.search(pat, source, re.M) is None
