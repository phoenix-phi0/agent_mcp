"""命令表片段、临时命令表合并、命令渲染与 argparse 对齐（离线）。"""
import copy
import hashlib
import json
import pathlib

import pytest

from tests.repo_paths import CMD_TABLE, premerge_base_table

ROOT = pathlib.Path(__file__).resolve().parent.parent
FRAGMENT = ROOT / "exprun_cmd_table.fragment.json"
# 合入后用仓库内的命令表；它已含 12 个 exprun_* 表项，合并类测试用 premerge_base_table 去掉后的副本当基表
BASE = CMD_TABLE

NAMES = {
    "exprun_manifest_build", "exprun_manifest_verify", "exprun_preflight",
    "exprun_prereg_check", "exprun_status", "exprun_watch", "exprun_ledger",
    "exprun_confirm", "exprun_submit", "exprun_retry", "exprun_fetch",
    "exprun_stop",
}
SPEND = {"exprun_confirm", "exprun_submit", "exprun_retry"}
HEX = "a" * 64
PARAM_NAMES = {
    "job", "root", "allow_holdout", "prereg", "prereg_sha256", "job_spec",
    "lock", "env_spec", "stub_imports", "trace", "dest", "max_seconds",
    "interval", "budget_seconds",
}


def _need_base():
    if not BASE.exists():
        print(f"SKIP: {BASE} 不存在")
        pytest.skip(f"{BASE} 不存在")


@pytest.fixture(scope="module")
def frag():
    return json.loads(FRAGMENT.read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def base():
    _need_base()
    return json.loads(BASE.read_text(encoding="utf-8"))


def _sha(p):
    return hashlib.sha256(p.read_bytes()).hexdigest()


def _merge(base_path, tmp_path):
    from devtools.cmdtable import build_temp_table
    out = tmp_path / "t" / "table.json"
    return build_temp_table(base_path, FRAGMENT, tmp_path / "state",
                            ROOT / "exprun.py", out), out


# ---------- 片段结构（不依赖 agent_mcp） ----------

def test_fragment_entries_exactly_twelve_exprun_names(frag):
    assert set(frag["entries"]) == NAMES
    assert len(frag["entries"]) == 12
    assert all(n.startswith("exprun_") for n in frag["entries"])
    for k, e in frag["entries"].items():
        assert e["name"] == k


def test_workflow_allow_matches_entries(frag):
    assert len(frag["workflow_allow"]) == 12
    assert set(frag["workflow_allow"]) == set(frag["entries"])


def test_spend_level_exactly_three(frag):
    spend = {k for k, e in frag["entries"].items() if e["level"] == "spend"}
    assert spend == SPEND


def test_common_fields_and_timeouts(frag):
    for k, e in frag["entries"].items():
        assert e["redact"] is True, k
        assert e["truncate"] == "tail", k
        assert e["max_output"] == 60000, k
        assert e["timeout"] <= 170, k


def test_watch_fetch_preflight_limits(frag):
    en = frag["entries"]
    w = en["exprun_watch"]
    assert w["params"]["max_seconds"]["max"] == 150
    assert w["params"]["max_seconds"]["max"] < w["timeout"]
    f = en["exprun_fetch"]
    assert f["params"]["budget_seconds"]["max"] == 90
    assert f["params"]["budget_seconds"]["max"] < f["timeout"]
    assert 120 < en["exprun_preflight"]["timeout"] <= 170


def test_no_state_dir_param_and_params_are_business_only(frag):
    for k, e in frag["entries"].items():
        for p in e["params"]:
            assert "state_dir" not in p and "state-dir" not in p, (k, p)
            assert p in PARAM_NAMES, (k, p)
        # state-dir 固定在命令里，且不是占位符
        step = e["steps"][0]
        assert "--state-dir" in step
        assert "{state_dir}" not in step and "{state-dir}" not in step


def test_required_params_match_subcommands(frag):
    en = frag["entries"]

    def req(n):
        return {p for p, s in en[n]["params"].items() if s.get("required")}
    assert req("exprun_manifest_build") == {"job", "root"}
    assert req("exprun_preflight") == {"job", "job_spec"}
    assert req("exprun_prereg_check") == {"job", "job_spec", "prereg", "prereg_sha256"}
    assert req("exprun_confirm") == {"job", "trace"}
    assert req("exprun_fetch") == {"job", "dest"}
    assert req("exprun_ledger") == set()
    for n in ("exprun_manifest_verify", "exprun_status", "exprun_watch",
              "exprun_submit", "exprun_retry", "exprun_stop"):
        assert req(n) == {"job"}


# ---------- 依赖现有命令表 ----------

@pytest.mark.needs_agent_mcp
def test_levels_exist_in_base_table(frag, base):
    levels = {c["level"] for c in base["commands"]}
    for k, e in frag["entries"].items():
        if k not in SPEND:
            assert e["level"] in levels, k
    for k in ("exprun_manifest_verify", "exprun_status", "exprun_watch", "exprun_ledger"):
        assert frag["entries"][k]["level"] == "read"
    for k in ("exprun_manifest_build", "exprun_preflight", "exprun_prereg_check",
              "exprun_fetch", "exprun_stop"):
        assert frag["entries"][k]["level"] == "write"


@pytest.mark.needs_agent_mcp
def test_entry_keys_subset_of_a_base_entry(frag, base):
    key_sets = [set(c) for c in base["commands"]]
    for k, e in frag["entries"].items():
        ks = set(e)
        assert any(ks <= b for b in key_sets), (k, ks)


@pytest.mark.needs_agent_mcp
def test_build_temp_table_does_not_touch_base_and_keeps_entries(tmp_path):
    _need_base()
    real_before = _sha(BASE)
    pre = premerge_base_table(tmp_path / "premerge.json")
    before = _sha(pre)
    base_tbl = json.loads(pre.read_text(encoding="utf-8"))
    merged, out = _merge(pre, tmp_path)
    assert _sha(pre) == before
    assert _sha(BASE) == real_before
    on_disk = json.loads(out.read_text(encoding="utf-8"))
    assert on_disk == merged
    old = {c["name"]: c for c in base_tbl["commands"]}
    new = {c["name"]: c for c in on_disk["commands"]}
    for n, c in old.items():
        assert new[n] == c, n
    assert NAMES <= set(new)
    assert len(new) == len(old) + 12
    allow = on_disk["callers"]["workflow"]["allow"]
    for n in base_tbl["callers"]["workflow"]["allow"]:
        assert n in allow
    assert NAMES <= set(allow)
    # 换入的 exprun.py 与 state-dir
    step = new["exprun_status"]["steps"][0]
    assert str(ROOT / "exprun.py") in step
    assert str(tmp_path / "state") in step


@pytest.mark.needs_agent_mcp
def test_build_temp_table_duplicate_name_raises(tmp_path):
    from devtools.cmdtable import build_temp_table
    _need_base()
    tbl = json.loads(premerge_base_table(tmp_path / "premerge.json").read_text(encoding="utf-8"))
    tbl["commands"].append(copy.deepcopy(
        json.loads(FRAGMENT.read_text(encoding="utf-8"))["entries"]["exprun_status"]))
    dup = tmp_path / "dup.json"
    dup.write_text(json.dumps(tbl), encoding="utf-8")
    with pytest.raises(ValueError):
        build_temp_table(dup, FRAGMENT, tmp_path / "s", ROOT / "exprun.py",
                         tmp_path / "out.json")


@pytest.mark.needs_agent_mcp
def test_build_temp_table_out_equals_base_raises(tmp_path):
    from devtools.cmdtable import build_temp_table
    _need_base()
    before = _sha(BASE)
    with pytest.raises(ValueError):
        build_temp_table(BASE, FRAGMENT, tmp_path / "s", ROOT / "exprun.py", BASE)
    assert _sha(BASE) == before


# ---------- render_command ----------

def _valid_params(tmp_path):
    f = tmp_path / "x.json"
    f.write_text("{}")
    d = str(tmp_path / "dest")
    return {
        "exprun_manifest_build": {"job": "job-001", "root": str(tmp_path)},
        "exprun_manifest_verify": {"job": "job-001"},
        "exprun_preflight": {"job": "job-001", "job_spec": str(f),
                             "lock": str(f), "stub_imports": "numpy,torch"},
        "exprun_prereg_check": {"job": "job-001", "job_spec": str(f),
                                "prereg": str(f), "prereg_sha256": HEX},
        "exprun_status": {"job": "job-001"},
        "exprun_watch": {"job": "job-001", "max_seconds": 5, "interval": 1},
        "exprun_ledger": {},
        "exprun_confirm": {"job": "job-001", "trace": str(f)},
        "exprun_submit": {"job": "job-001"},
        "exprun_retry": {"job": "job-001"},
        "exprun_fetch": {"job": "job-001", "dest": d, "budget_seconds": 3},
        "exprun_stop": {"job": "job-001"},
    }


@pytest.fixture
def table(tmp_path):
    _need_base()
    merged, _ = _merge(premerge_base_table(tmp_path / "premerge.json"), tmp_path)
    return merged


def test_render_all_entries_parse_with_exprun_argparse(table, tmp_path):
    from devtools.cmdtable import render_command
    from exprun import cli
    params = _valid_params(tmp_path)
    assert set(params) == NAMES
    for name, p in params.items():
        argv = render_command(table, name, p)
        assert argv[0].endswith("exprun.py"), name
        assert "--state-dir" in argv, name
        assert str(tmp_path / "state") == argv[argv.index("--state-dir") + 1]
        try:
            ns = cli._build_parser().parse_args(argv[1:])
        except BaseException as exc:  # SystemExit / USAGE 类异常
            pytest.fail(f"{name}: argparse USAGE {exc!r} argv={argv}")
        assert getattr(ns, "job", None) in (None, "job-001"), name


def test_render_ledger_without_job_omits_flag(table):
    from devtools.cmdtable import render_command
    argv = render_command(table, "exprun_ledger", {})
    assert "--job" not in argv
    assert argv[-1] == "ledger"


def test_render_unknown_entry_raises_keyerror(table):
    from devtools.cmdtable import render_command
    with pytest.raises(KeyError):
        render_command(table, "exprun_nope", {})


def test_render_state_dir_param_rejected(table):
    from devtools.cmdtable import render_command
    for key in ("state_dir", "state-dir"):
        with pytest.raises(ValueError):
            render_command(table, "exprun_status", {"job": "job-001", key: "/tmp/x"})


def test_render_undeclared_param_rejected(table):
    from devtools.cmdtable import render_command
    with pytest.raises(ValueError):
        render_command(table, "exprun_status", {"job": "job-001", "bogus": 1})


def test_render_missing_required_rejected(table, tmp_path):
    from devtools.cmdtable import render_command
    with pytest.raises(ValueError):
        render_command(table, "exprun_status", {})
    with pytest.raises(ValueError):
        render_command(table, "exprun_manifest_build", {"job": "job-001"})
    with pytest.raises(ValueError):
        render_command(table, "exprun_confirm", {"trace": str(tmp_path)})


@pytest.mark.parametrize("name,bad", [
    ("exprun_status", {"job": "Bad Job"}),
    ("exprun_status", {"job": "a" * 65}),
    ("exprun_watch", {"job": "job-001", "max_seconds": 151}),
    ("exprun_watch", {"job": "job-001", "max_seconds": 0}),
    ("exprun_watch", {"job": "job-001", "interval": 61}),
    ("exprun_fetch", {"job": "job-001", "dest": "/tmp/d", "budget_seconds": 91}),
    ("exprun_fetch", {"job": "job-001", "dest": "/tmp/d", "budget_seconds": 0}),
    ("exprun_prereg_check", {"job": "job-001", "job_spec": "/tmp/a",
                             "prereg": "/tmp/b", "prereg_sha256": "zz"}),
])
def test_render_out_of_constraint_rejected(table, name, bad):
    from devtools.cmdtable import render_command
    with pytest.raises(ValueError):
        render_command(table, name, bad)
