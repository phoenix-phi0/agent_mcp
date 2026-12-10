"""经临时命令表的端到端功能测试（全部离线）。"""

from __future__ import annotations

import json
import os
import pathlib

import pytest

from devtools.cmdtable import build_temp_table
from tests.e2e.conftest import EXPRUN_PY, FRAGMENT, REAL_BASE_TABLE
from tests.repo_paths import premerge_base_table


def test_e2e_full_lifecycle_via_cmdtable(
    tmp_path: pathlib.Path,
    e2e_state_dir: pathlib.Path,
    e2e_job_id: str,
    e2e_project: pathlib.Path,
    e2e_job_spec: pathlib.Path,
    e2e_lock: pathlib.Path,
    e2e_prereg: tuple[pathlib.Path, str],
    e2e_trace: pathlib.Path,
    run_cmdtable,
):
    prereg_path, prereg_sha = e2e_prereg
    dest_dir = tmp_path / "fetched_outputs"

    rc, _, _, res = run_cmdtable(
        "exprun_manifest_build",
        {"job": e2e_job_id, "root": str(e2e_project)},
    )
    assert rc == 0 and res["code"] == "OK"

    rc, _, _, res = run_cmdtable("exprun_manifest_verify", {"job": e2e_job_id})
    assert rc == 0 and res["code"] == "OK"

    rc, _, _, res = run_cmdtable(
        "exprun_preflight",
        {"job": e2e_job_id, "job_spec": str(e2e_job_spec), "lock": str(e2e_lock)},
    )
    assert rc == 0 and res["code"] == "OK"

    rc, _, _, res = run_cmdtable(
        "exprun_prereg_check",
        {
            "job": e2e_job_id,
            "job_spec": str(e2e_job_spec),
            "prereg": str(prereg_path),
            "prereg_sha256": prereg_sha,
        },
    )
    assert rc == 0 and res["code"] == "OK"

    rc, _, _, res = run_cmdtable(
        "exprun_confirm",
        {"job": e2e_job_id, "trace": str(e2e_trace)},
    )
    assert rc == 0 and res["code"] == "OK"
    assert res["detail"]["state"] == "CONFIRMED"

    rc, _, _, res = run_cmdtable("exprun_submit", {"job": e2e_job_id})
    assert rc == 0 and res["code"] == "OK"
    assert res["detail"]["state"] == "RUNNING"
    remote_id = res["detail"]["remote_id"]
    assert remote_id == f"stub-{e2e_job_id}-1"

    # 按 StubPlatform 约定直接改 stub_remote 下的 run.json 与 outputs/ 推进远端
    run_dir = e2e_state_dir / "stub_remote" / "runs" / remote_id
    run_json = run_dir / "run.json"
    run_data = json.loads(run_json.read_text(encoding="utf-8"))
    run_data["phase"] = "DONE"
    run_json.write_text(json.dumps(run_data, ensure_ascii=False, indent=2), encoding="utf-8")

    outputs_dir = run_dir / "outputs"
    outputs_dir.mkdir(parents=True, exist_ok=True)
    (outputs_dir / "metrics.json").write_text('{"acc": 0.95}\n', encoding="utf-8")

    rc, _, _, res = run_cmdtable(
        "exprun_watch",
        {"job": e2e_job_id, "max_seconds": 5, "interval": 1},
    )
    assert rc == 0 and res["code"] == "OK"
    assert res["detail"]["phase"] == "DONE"
    assert res["detail"]["timed_out"] is False

    rc, _, _, res = run_cmdtable("exprun_status", {"job": e2e_job_id})
    assert rc == 0 and res["code"] == "OK"
    assert res["detail"]["state"] == "DONE"
    assert res["detail"]["phase"] == "DONE"

    rc, _, _, res = run_cmdtable(
        "exprun_fetch",
        {"job": e2e_job_id, "dest": str(dest_dir)},
    )
    assert rc == 0 and res["code"] == "OK"
    assert res["detail"]["done_files"] == 1
    assert res["detail"]["total_files"] == 1
    assert (dest_dir / "metrics.json").read_text(encoding="utf-8") == '{"acc": 0.95}\n'

    rc, _, _, res = run_cmdtable("exprun_stop", {"job": e2e_job_id})
    assert rc == 0 and res["code"] == "OK"
    assert res["detail"]["state"] == "STOPPED"
    assert res["detail"]["fetched"] is True

    rc, _, _, res = run_cmdtable("exprun_ledger", {"job": e2e_job_id})
    assert rc == 0 and res["code"] == "OK"
    entries = res["detail"]["entries"]
    assert len(entries) == 1
    assert entries[0]["state"] == "SETTLED"

    job_record = json.loads(
        (e2e_state_dir / "jobs" / e2e_job_id / "job.json").read_text(encoding="utf-8")
    )
    assert job_record["state"] == "STOPPED"
    assert job_record["fetched"] is True


def test_e2e_submit_without_confirm_rejected(
    e2e_state_dir: pathlib.Path,
    e2e_job_id: str,
    e2e_project: pathlib.Path,
    e2e_job_spec: pathlib.Path,
    e2e_lock: pathlib.Path,
    e2e_prereg: tuple[pathlib.Path, str],
    run_cmdtable,
):
    prereg_path, prereg_sha = e2e_prereg

    run_cmdtable("exprun_manifest_build", {"job": e2e_job_id, "root": str(e2e_project)})
    run_cmdtable(
        "exprun_preflight",
        {"job": e2e_job_id, "job_spec": str(e2e_job_spec), "lock": str(e2e_lock)},
    )
    run_cmdtable(
        "exprun_prereg_check",
        {
            "job": e2e_job_id,
            "job_spec": str(e2e_job_spec),
            "prereg": str(prereg_path),
            "prereg_sha256": prereg_sha,
        },
    )

    rc, _, _, res = run_cmdtable("exprun_submit", {"job": e2e_job_id})
    assert rc == 1
    assert res["ok"] is False
    assert res["code"] == "JOB_STATE_CONFLICT"
    assert not (e2e_state_dir / "stub_remote").exists()


def test_e2e_manifest_forbidden_answers_file(
    e2e_job_id: str,
    e2e_project: pathlib.Path,
    run_cmdtable,
):
    (e2e_project / "x_answers.jsonl").write_text("{}\n", encoding="utf-8")

    rc, _, _, res = run_cmdtable(
        "exprun_manifest_build",
        {"job": e2e_job_id, "root": str(e2e_project)},
    )
    assert rc == 1
    assert res["ok"] is False
    assert res["code"] == "MANIFEST_FORBIDDEN"
    assert any("x_answers.jsonl" in h["path"] for h in res["detail"]["hits"])


def test_e2e_long_output_truncated_with_valid_last_line(
    e2e_job_id: str,
    e2e_project: pathlib.Path,
    run_cmdtable,
):
    for i in range(60):
        long_dir = e2e_project / f"dir_{i:02d}_{'a' * 160}"
        long_dir.mkdir()
        (long_dir / "x_answers.jsonl").write_text("{}\n", encoding="utf-8")

    rc, stdout, _, res = run_cmdtable(
        "exprun_manifest_build",
        {"job": e2e_job_id, "root": str(e2e_project)},
    )
    last_line = stdout.splitlines()[-1]
    assert rc == 1
    assert res["ok"] is False
    assert res["code"] == "MANIFEST_FORBIDDEN"
    assert res["detail"]["truncated"] is True
    assert len(last_line) <= 8000
    assert len(stdout) <= 60000


def test_e2e_env_var_does_not_override_state_dir(
    tmp_path: pathlib.Path,
    e2e_state_dir: pathlib.Path,
    e2e_job_id: str,
    e2e_project: pathlib.Path,
    run_cmdtable,
):
    other_state = tmp_path / "other_env_state"
    other_state.mkdir()

    env = os.environ.copy()
    env["EXPRUN_STATE_DIR"] = str(other_state)
    env["STATE_DIR"] = str(other_state)

    rc, _, _, res = run_cmdtable(
        "exprun_manifest_build",
        {"job": e2e_job_id, "root": str(e2e_project)},
        env=env,
    )
    assert rc == 0
    assert res["ok"] is True
    assert (e2e_state_dir / "jobs" / e2e_job_id / "job.json").is_file()
    assert (e2e_state_dir / "jobs" / e2e_job_id / "manifest.json").is_file()
    assert list(other_state.iterdir()) == []


@pytest.mark.needs_agent_mcp
def test_e2e_with_real_base_table(
    tmp_path: pathlib.Path,
    e2e_state_dir: pathlib.Path,
    e2e_job_id: str,
    e2e_project: pathlib.Path,
    run_cmdtable,
):
    if not REAL_BASE_TABLE.exists():
        print(f"SKIP: {REAL_BASE_TABLE} 不存在")
        pytest.skip(f"{REAL_BASE_TABLE} 不存在")

    merged = build_temp_table(
        premerge_base_table(tmp_path / "premerge_base_table.json"),
        FRAGMENT,
        e2e_state_dir,
        EXPRUN_PY,
        tmp_path / "real_merged_table.json",
    )
    rc, _, _, res = run_cmdtable(
        "exprun_manifest_build",
        {"job": e2e_job_id, "root": str(e2e_project)},
        table=merged,
    )
    assert rc == 0 and res["code"] == "OK"
    assert (e2e_state_dir / "jobs" / e2e_job_id / "manifest.json").is_file()
