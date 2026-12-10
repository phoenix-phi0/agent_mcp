"""配置常量测试（错误码部分待决议冲突裁决后补）。"""

from exprun import config


def test_config_constants_values_and_types():
    import pathlib

    expected_state_dir = pathlib.Path(__file__).resolve().parent.parent / ".exprun_state"
    assert config.HARD_CAP_CNY == 1000 and type(config.HARD_CAP_CNY) is int
    assert config.DEFAULT_COST_CAP_CNY == 10 and type(config.DEFAULT_COST_CAP_CNY) is int
    assert config.DEFAULT_COST_CAP_CNY <= config.HARD_CAP_CNY
    assert config.DEFAULT_STATE_DIR == expected_state_dir
    assert isinstance(config.DEFAULT_STATE_DIR, pathlib.Path)
    assert config.FETCH_SEGMENT_SECONDS == 90 and type(config.FETCH_SEGMENT_SECONDS) is int
    assert config.SYNC_TIMEOUT_MAX == 170 and type(config.SYNC_TIMEOUT_MAX) is int
    assert config.LOCK_TIMEOUT_SECONDS == 10.0 and type(config.LOCK_TIMEOUT_SECONDS) is float


def test_config_has_no_env_override(monkeypatch):
    import importlib
    import pathlib

    expected_state_dir = pathlib.Path(__file__).resolve().parent.parent / ".exprun_state"
    monkeypatch.setenv("EXPRUN_HARD_CAP_CNY", "5")
    monkeypatch.setenv("HARD_CAP_CNY", "5")
    monkeypatch.setenv("EXPRUN_STATE_DIR", "/tmp/override_state")
    monkeypatch.setenv("DEFAULT_STATE_DIR", "/tmp/override_state")

    reloaded = importlib.reload(config)
    assert reloaded.HARD_CAP_CNY == 1000
    assert reloaded.DEFAULT_STATE_DIR == expected_state_dir


# ---- make_result 与 no_network ----
# 注：exprun.result 依赖 exprun.errors（第1项）。为避免 errors 未就绪时连带
# 破坏上面的配置测试的收集，这里在各用例内部导入。


def test_make_result_ok_defaults():
    from exprun.result import make_result

    r = make_result("OK")
    assert set(r) == {"ok", "code", "retryable", "action", "detail"}
    assert r == {"ok": True, "code": "OK", "retryable": False, "action": "none", "detail": {}}


def test_make_result_failure_defaults_follow_codes():
    from exprun.result import make_result

    r = make_result("USAGE")
    assert r["ok"] is False
    assert r["retryable"] is False
    assert r["action"] == "fix_input"
    assert r["detail"] == {}


def test_make_result_explicit_values_override_defaults():
    from exprun.result import make_result

    r = make_result("PARTIAL", {"n": 1}, retryable=False, action="stop")
    assert r == {"ok": True, "code": "PARTIAL", "retryable": False, "action": "stop", "detail": {"n": 1}}


def test_make_result_unknown_code_raises():
    import pytest

    from exprun.result import make_result

    with pytest.raises(ValueError):
        make_result("NO_SUCH_CODE")


def test_make_result_invalid_action_raises():
    import pytest

    from exprun.result import make_result

    with pytest.raises(ValueError):
        make_result("OK", action="nosuch")


def test_no_network_blocks_socket_creation():
    import socket

    import pytest

    with pytest.raises(RuntimeError):
        socket.socket()


# ---- CLI 分发、参数校验、state-dir 与超长裁剪 ----


def _register_fake_cmd(monkeypatch, name: str, handler, add_args=None):
    import sys
    import types

    from exprun import cli

    mod = types.ModuleType(f"_fake_cmd_{name}")

    def add_parser(subparsers):
        p = subparsers.add_parser(name)
        if add_args is not None:
            add_args(p)
        p.set_defaults(handler=handler)

    mod.add_parser = add_parser
    mod_name = f"_fake_cmd_{name}"
    monkeypatch.setitem(sys.modules, mod_name, mod)
    monkeypatch.setattr(cli, "COMMAND_MODULES", [mod_name])
    return cli


def test_cli_handler_exception_returns_internal_only_type(monkeypatch, run_cli):
    def boom(args):
        raise RuntimeError("secret_stack_info_should_not_leak")

    _register_fake_cmd(monkeypatch, "boom", boom)
    exit_code, res = run_cli(["boom"])
    assert exit_code == 1
    assert res["ok"] is False
    assert res["code"] == "INTERNAL"
    assert res["detail"] == {"type": "RuntimeError"}


def test_cli_lone_surrogate_returns_input_invalid(monkeypatch, run_cli, capsys):
    from exprun.result import make_result

    def echo(args):
        return make_result("OK", {"msg": args.msg})

    def add_args(p):
        p.add_argument("--msg", required=True)

    _register_fake_cmd(monkeypatch, "echo", echo, add_args=add_args)
    exit_code, res = run_cli(["echo", "--msg", "bad\ud800text"])
    assert exit_code == 1
    assert res["ok"] is False
    assert res["code"] == "INPUT_INVALID"
    assert res["detail"].get("field") == "msg"
    captured = capsys.readouterr()
    import json

    assert json.loads(captured.out.strip().splitlines()[-1]) == res


def test_cli_invalid_job_returns_input_invalid(monkeypatch, run_cli):
    from exprun.result import make_result

    def job_cmd(args):
        return make_result("OK", {"job": args.job})

    def add_args(p):
        p.add_argument("--job", default=None)

    _register_fake_cmd(monkeypatch, "jobcmd", job_cmd, add_args=add_args)

    for bad_job in ["ab", "InvalidJob", "-leading", "a" * 65, "bad/job"]:
        exit_code, res = run_cli(["jobcmd", f"--job={bad_job}"])
        assert exit_code == 1
        assert res["code"] == "INPUT_INVALID"
        assert res["detail"].get("field") == "job"

    exit_code_ok, res_ok = run_cli(["jobcmd", "--job", "job_1-a"])
    assert exit_code_ok == 0
    assert res_ok["code"] == "OK"


def test_cli_state_dir_regular_file_returns_state_dir_invalid(monkeypatch, tmp_path):
    from exprun.result import make_result

    regular_file = tmp_path / "not_a_dir"
    regular_file.write_text("hello", encoding="utf-8")

    cli = _register_fake_cmd(monkeypatch, "okcmd", lambda args: make_result("OK"))
    exit_code, res = cli.run(["--state-dir", str(regular_file), "okcmd"])
    assert exit_code == 1
    assert res["ok"] is False
    assert res["code"] == "STATE_DIR_INVALID"
    assert res["action"] == "ask_human"


def test_cli_state_dir_unwritable_parent_returns_state_dir_invalid(monkeypatch, tmp_path):
    import os

    import pytest

    from exprun.result import make_result

    if hasattr(os, "geteuid") and os.geteuid() == 0:
        pytest.skip("root 用户下只读目录仍可写，跳过不可创建子目录用例")

    ro_dir = tmp_path / "ro_parent"
    ro_dir.mkdir()
    ro_dir.chmod(0o555)
    try:
        cli = _register_fake_cmd(monkeypatch, "okcmd", lambda args: make_result("OK"))
        exit_code, res = cli.run(["--state-dir", str(ro_dir / "child"), "okcmd"])
        assert exit_code == 1
        assert res["ok"] is False
        assert res["code"] == "STATE_DIR_INVALID"
        assert res["action"] == "ask_human"
    finally:
        ro_dir.chmod(0o755)


def test_cli_env_var_does_not_override_state_dir(monkeypatch, tmp_path):
    from exprun import config
    from exprun.result import make_result

    observed = {}

    def capture_state(args):
        observed["state_dir"] = args.state_dir
        return make_result("OK")

    env_dir = tmp_path / "env_state"
    monkeypatch.setenv("EXPRUN_STATE_DIR", str(env_dir))
    cli = _register_fake_cmd(monkeypatch, "cap", capture_state)

    try:
        exit_code, res = cli.run(["cap"])
        assert exit_code == 0
        assert res["ok"] is True
        assert observed["state_dir"] == config.DEFAULT_STATE_DIR.resolve()
        assert not env_dir.exists()
    finally:
        # 清理默认目录（如果是本次测试新建的空目录）
        if config.DEFAULT_STATE_DIR.exists():
            try:
                config.DEFAULT_STATE_DIR.rmdir()
            except OSError:
                pass


def test_cli_truncation_hits_list_deterministic(monkeypatch, run_cli, capsys):
    import json

    from exprun.result import make_result

    original_hits = [{"idx": i, "payload": "a" * 300} for i in range(60)]

    def big_hits(args):
        return make_result("OK", {"hits": list(original_hits)})

    _register_fake_cmd(monkeypatch, "bighits", big_hits)

    code1, res1 = run_cli(["bighits"])
    out1 = capsys.readouterr().out.strip().splitlines()[-1]
    assert code1 == 0
    assert len(out1) <= 8000
    assert json.loads(out1) == res1
    assert res1["detail"]["truncated"] is True
    hits1 = res1["detail"]["hits"]
    assert len(hits1) < 60
    assert hits1 == original_hits[: len(hits1)]

    code2, res2 = run_cli(["bighits"])
    out2 = capsys.readouterr().out.strip().splitlines()[-1]
    assert code2 == 0
    assert out1 == out2
    assert res1 == res2


def test_cli_truncation_no_list_replaces_detail(monkeypatch, run_cli, capsys):
    import json

    from exprun.result import make_result

    def big_text(args):
        return make_result("OK", {"blob": "x" * 9000})

    _register_fake_cmd(monkeypatch, "bigtext", big_text)
    code, res = run_cli(["bigtext"])
    out = capsys.readouterr().out.strip().splitlines()[-1]
    assert code == 0
    assert len(out) <= 8000
    assert json.loads(out) == res
    assert res["detail"] == {"truncated": True}


def test_cli_concurrent_runs_thread_safe(monkeypatch, state_dir):
    from concurrent.futures import ThreadPoolExecutor

    from exprun.result import make_result

    def worker_cmd(args):
        return make_result("OK", {"job": args.job})

    def add_args(p):
        p.add_argument("--job", required=True)

    cli = _register_fake_cmd(monkeypatch, "wcmd", worker_cmd, add_args=add_args)

    def _call(i: int):
        return cli.run(["--state-dir", str(state_dir), "wcmd", "--job", f"job-{i:03d}"])

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(_call, range(16)))

    for i, (code, res) in enumerate(results):
        assert code == 0
        assert res["ok"] is True
        assert res["detail"] == {"job": f"job-{i:03d}"}


# ---- errors.py: ACTIONS, CODES, ExprunError ----


def test_errors_actions_and_codes_invariants():
    from exprun.errors import ACTIONS, CODES

    assert isinstance(ACTIONS, tuple)
    assert len(ACTIONS) == 14
    assert "prereg_check" in ACTIONS
    # 27 个原有错误码 + 费用兜底新增 PRICE_UNKNOWN、COST_LIMIT_EXCEEDED
    assert len(CODES) == 29
    assert CODES["PRICE_UNKNOWN"] == {"ok": False, "retryable": False, "action": "fix_input"}
    assert CODES["COST_LIMIT_EXCEEDED"] == {"ok": False, "retryable": False, "action": "stop"}

    ok_codes = {code for code, spec in CODES.items() if spec["ok"] is True}
    assert ok_codes == {"OK", "PARTIAL"}

    for code, spec in CODES.items():
        assert set(spec) == {"ok", "retryable", "action"}
        assert isinstance(spec["ok"], bool)
        assert isinstance(spec["retryable"], bool)
        assert spec["action"] in ACTIONS, f"{code} default action {spec['action']!r} not in ACTIONS"


def test_exprun_error_rejects_ok_partial_and_unknown():
    import pytest

    from exprun.errors import ExprunError

    for ok_code in ("OK", "PARTIAL"):
        with pytest.raises(ValueError):
            ExprunError(ok_code)

    with pytest.raises(ValueError):
        ExprunError("NO_SUCH_CODE")

    with pytest.raises(ValueError):
        ExprunError("USAGE", action="nosuch_action")


def test_exprun_error_attributes_and_overrides():
    from exprun.errors import ExprunError

    err = ExprunError("LOCK_BUSY")
    assert err.code == "LOCK_BUSY"
    assert err.detail == {}
    assert err.retryable is True
    assert err.action == "retry_same"

    err2 = ExprunError(
        "PREREG_REQUIRED",
        detail={"reason": "missing"},
        retryable=True,
        action="prereg_check",
    )
    assert err2.code == "PREREG_REQUIRED"
    assert err2.detail == {"reason": "missing"}
    assert err2.retryable is True
    assert err2.action == "prereg_check"
