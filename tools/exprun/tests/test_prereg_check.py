"""prereg-check 子命令的离线测试（按约定的 provides / acceptance / errors 编写）。"""

from __future__ import annotations

import hashlib
import json
import pathlib

from exprun.state import atomic_write_json, load_job

JOB = "exp-001"


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _write_bytes(path: pathlib.Path, data: bytes) -> pathlib.Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def _spec_dict(runs, job: str = JOB) -> dict:
    return {
        "job": job,
        "platform": "stub",
        "entry": "train.py",
        "runs": runs,
        "max_hours": 2,
    }


def _project(tmp_path, run_cli, job: str = JOB) -> pathlib.Path:
    """建一个最小工程并 manifest build，使 jobs/<job>/job.json 存在且 state=NEW。"""
    root = tmp_path / "proj"
    _write_bytes(root / "train.py", b"import json\n")
    rc, res = run_cli(["manifest", "build", "--job", job, "--root", str(root)])
    assert rc == 0, res
    return root


def _write_spec(tmp_path, spec: dict, name: str = "job_spec.json") -> pathlib.Path:
    data = json.dumps(spec, ensure_ascii=True, indent=2).encode("utf-8")
    return _write_bytes(tmp_path / name, data)


def _write_prereg(tmp_path, content: object, name: str = "prereg.json") -> tuple[pathlib.Path, str]:
    data = json.dumps(content, ensure_ascii=True).encode("utf-8")
    path = _write_bytes(tmp_path / name, data)
    return path, _sha256_bytes(data)


def _scope(by_set: dict) -> dict:
    return {"eval_scope": {"by_set": by_set}}


def _call(run_cli, state_dir, job, spec_path, prereg_path, sha):
    return run_cli(
        [
            "prereg-check",
            "--job", job,
            "--job-spec", str(spec_path),
            "--prereg", str(prereg_path),
            "--prereg-sha256", sha,
        ]
    )


def _record_path(state_dir: pathlib.Path, job: str = JOB) -> pathlib.Path:
    return state_dir / "jobs" / job / "prereg_check.json"


# ---------------------------------------------------------------------------
# 验收 1：范围内 OK 与 checked；范围外 / 评测集缺失 → PREREG_SCOPE_VIOLATION
# ---------------------------------------------------------------------------


def test_in_scope_combination_returns_ok_with_checked_count(tmp_path, state_dir, run_cli):
    _project(tmp_path, run_cli)
    spec_path = _write_spec(
        tmp_path,
        _spec_dict([{"arm": "a", "seed": 1, "eval_sets": ["dev"]}]),
    )
    prereg_path, sha = _write_prereg(tmp_path, _scope({"dev": ["a@1", "b@2"]}))

    rc, res = _call(run_cli, state_dir, JOB, spec_path, prereg_path, sha)

    assert rc == 0, res
    assert res["ok"] is True
    assert res["code"] == "OK"
    assert res["detail"]["checked"] == 1
    assert res["detail"]["prereg_sha256"] == sha


def test_checked_counts_every_run_and_eval_set_pair(tmp_path, state_dir, run_cli):
    _project(tmp_path, run_cli)
    spec_path = _write_spec(
        tmp_path,
        _spec_dict(
            [
                {"arm": "a", "seed": 1, "eval_sets": ["dev", "test"]},
                {"arm": "b", "seed": 2, "eval_sets": ["dev"]},
            ]
        ),
    )
    prereg_path, sha = _write_prereg(
        tmp_path, _scope({"dev": ["a@1", "b@2"], "test": ["a@1"]})
    )

    rc, res = _call(run_cli, state_dir, JOB, spec_path, prereg_path, sha)

    assert rc == 0, res
    assert res["detail"]["checked"] == 3


def test_combination_not_listed_is_scope_violation(tmp_path, state_dir, run_cli):
    _project(tmp_path, run_cli)
    spec_path = _write_spec(
        tmp_path,
        _spec_dict([{"arm": "a", "seed": 2, "eval_sets": ["dev"]}]),
    )
    prereg_path, sha = _write_prereg(tmp_path, _scope({"dev": ["a@1", "b@2"]}))

    rc, res = _call(run_cli, state_dir, JOB, spec_path, prereg_path, sha)

    assert rc == 1
    assert res["code"] == "PREREG_SCOPE_VIOLATION"
    assert res["action"] == "ask_human"
    assert res["detail"]["violations"] == [{"set": "dev", "run": "a@2"}]
    assert not _record_path(state_dir).exists()


def test_eval_set_missing_from_by_set_is_violation(tmp_path, state_dir, run_cli):
    _project(tmp_path, run_cli)
    spec_path = _write_spec(
        tmp_path,
        _spec_dict([{"arm": "a", "seed": 1, "eval_sets": ["test"]}]),
    )
    prereg_path, sha = _write_prereg(tmp_path, _scope({"dev": ["a@1"]}))

    rc, res = _call(run_cli, state_dir, JOB, spec_path, prereg_path, sha)

    assert rc == 1
    assert res["code"] == "PREREG_SCOPE_VIOLATION"
    assert res["detail"]["violations"] == [{"set": "test", "run": "a@1"}]


def test_scope_violations_are_capped_at_fifty(tmp_path, state_dir, run_cli):
    _project(tmp_path, run_cli)
    runs = [{"arm": "x", "seed": i, "eval_sets": ["dev"]} for i in range(60)]
    spec_path = _write_spec(tmp_path, _spec_dict(runs))
    prereg_path, sha = _write_prereg(tmp_path, _scope({"dev": []}))

    rc, res = _call(run_cli, state_dir, JOB, spec_path, prereg_path, sha)

    assert rc == 1
    assert res["code"] == "PREREG_SCOPE_VIOLATION"
    assert len(res["detail"]["violations"]) == 50
    assert res["detail"]["truncated"] is True


# ---------------------------------------------------------------------------
# 验收 2：哈希不符 / 文件缺失 → PREREG_SHA_MISMATCH；缺 eval_scope → SPEC_INVALID；
#         RUNNING → JOB_STATE_CONFLICT
# ---------------------------------------------------------------------------


def test_sha_mismatch_returns_prereg_sha_mismatch(tmp_path, state_dir, run_cli):
    _project(tmp_path, run_cli)
    spec_path = _write_spec(
        tmp_path, _spec_dict([{"arm": "a", "seed": 1, "eval_sets": ["dev"]}])
    )
    prereg_path, _ = _write_prereg(tmp_path, _scope({"dev": ["a@1"]}))

    rc, res = _call(run_cli, state_dir, JOB, spec_path, prereg_path, "0" * 64)

    assert rc == 1
    assert res["code"] == "PREREG_SHA_MISMATCH"
    assert res["action"] == "ask_human"


def test_missing_prereg_file_returns_sha_mismatch_not_input_invalid(
    tmp_path, state_dir, run_cli
):
    _project(tmp_path, run_cli)
    spec_path = _write_spec(
        tmp_path, _spec_dict([{"arm": "a", "seed": 1, "eval_sets": ["dev"]}])
    )
    missing = tmp_path / "no_such_prereg.json"

    rc, res = _call(run_cli, state_dir, JOB, spec_path, missing, "a" * 64)

    assert rc == 1
    assert res["code"] == "PREREG_SHA_MISMATCH"


def test_missing_eval_scope_returns_spec_invalid(tmp_path, state_dir, run_cli):
    _project(tmp_path, run_cli)
    spec_path = _write_spec(
        tmp_path, _spec_dict([{"arm": "a", "seed": 1, "eval_sets": ["dev"]}])
    )
    prereg_path, sha = _write_prereg(tmp_path, {"title": "no scope here"})

    rc, res = _call(run_cli, state_dir, JOB, spec_path, prereg_path, sha)

    assert rc == 1
    assert res["code"] == "SPEC_INVALID"


def test_by_set_with_wrong_shape_returns_spec_invalid(tmp_path, state_dir, run_cli):
    _project(tmp_path, run_cli)
    spec_path = _write_spec(
        tmp_path, _spec_dict([{"arm": "a", "seed": 1, "eval_sets": ["dev"]}])
    )
    prereg_path, sha = _write_prereg(tmp_path, _scope({"dev": "a@1"}))

    rc, res = _call(run_cli, state_dir, JOB, spec_path, prereg_path, sha)

    assert rc == 1
    assert res["code"] == "SPEC_INVALID"


def test_prereg_not_json_object_returns_spec_invalid(tmp_path, state_dir, run_cli):
    _project(tmp_path, run_cli)
    spec_path = _write_spec(
        tmp_path, _spec_dict([{"arm": "a", "seed": 1, "eval_sets": ["dev"]}])
    )
    prereg_path = _write_bytes(tmp_path / "prereg.json", b"[1, 2, 3]")
    sha = _sha256_bytes(b"[1, 2, 3]")

    rc, res = _call(run_cli, state_dir, JOB, spec_path, prereg_path, sha)

    assert rc == 1
    assert res["code"] == "SPEC_INVALID"


def test_running_job_returns_job_state_conflict(tmp_path, state_dir, run_cli):
    _project(tmp_path, run_cli)
    record = load_job(state_dir, JOB)
    record["state"] = "RUNNING"
    atomic_write_json(state_dir / "jobs" / JOB / "job.json", record)

    spec_path = _write_spec(
        tmp_path, _spec_dict([{"arm": "a", "seed": 1, "eval_sets": ["dev"]}])
    )
    prereg_path, sha = _write_prereg(tmp_path, _scope({"dev": ["a@1"]}))

    rc, res = _call(run_cli, state_dir, JOB, spec_path, prereg_path, sha)

    assert rc == 1
    assert res["code"] == "JOB_STATE_CONFLICT"
    assert not _record_path(state_dir).exists()


# ---------------------------------------------------------------------------
# 错误顺序与输入校验
# ---------------------------------------------------------------------------


def test_malformed_prereg_sha256_returns_input_invalid(tmp_path, state_dir, run_cli):
    _project(tmp_path, run_cli)
    spec_path = _write_spec(
        tmp_path, _spec_dict([{"arm": "a", "seed": 1, "eval_sets": ["dev"]}])
    )
    prereg_path, _ = _write_prereg(tmp_path, _scope({"dev": ["a@1"]}))

    for bad in ("abc", "g" * 64, "a" * 63, "a" * 65):
        rc, res = _call(run_cli, state_dir, JOB, spec_path, prereg_path, bad)
        assert rc == 1, bad
        assert res["code"] == "INPUT_INVALID", bad


def test_unknown_job_returns_job_not_found(tmp_path, state_dir, run_cli):
    spec_path = _write_spec(
        tmp_path, _spec_dict([{"arm": "a", "seed": 1, "eval_sets": ["dev"]}], job="exp-009")
    )
    prereg_path, sha = _write_prereg(tmp_path, _scope({"dev": ["a@1"]}))

    rc, res = _call(run_cli, state_dir, "exp-009", spec_path, prereg_path, sha)

    assert rc == 1
    assert res["code"] == "JOB_NOT_FOUND"


def test_job_spec_job_mismatch_returns_spec_invalid(tmp_path, state_dir, run_cli):
    _project(tmp_path, run_cli)
    spec_path = _write_spec(
        tmp_path,
        _spec_dict([{"arm": "a", "seed": 1, "eval_sets": ["dev"]}], job="exp-002"),
    )
    prereg_path, sha = _write_prereg(tmp_path, _scope({"dev": ["a@1"]}))

    rc, res = _call(run_cli, state_dir, JOB, spec_path, prereg_path, sha)

    assert rc == 1
    assert res["code"] == "SPEC_INVALID"


def test_stopped_job_is_allowed(tmp_path, state_dir, run_cli):
    _project(tmp_path, run_cli)
    record = load_job(state_dir, JOB)
    record["state"] = "STOPPED"
    atomic_write_json(state_dir / "jobs" / JOB / "job.json", record)

    spec_path = _write_spec(
        tmp_path, _spec_dict([{"arm": "a", "seed": 1, "eval_sets": ["dev"]}])
    )
    prereg_path, sha = _write_prereg(tmp_path, _scope({"dev": ["a@1"]}))

    rc, res = _call(run_cli, state_dir, JOB, spec_path, prereg_path, sha)

    assert rc == 0, res
    assert res["detail"]["checked"] == 1


# ---------------------------------------------------------------------------
# 记录内容与哈希口径
# ---------------------------------------------------------------------------


def test_success_writes_record_with_bound_hashes(tmp_path, state_dir, run_cli):
    _project(tmp_path, run_cli)
    spec_path = _write_spec(
        tmp_path, _spec_dict([{"arm": "a", "seed": 1, "eval_sets": ["dev"]}])
    )
    prereg_path, sha = _write_prereg(tmp_path, _scope({"dev": ["a@1"]}))

    rc, res = _call(run_cli, state_dir, JOB, spec_path, prereg_path, sha)

    assert rc == 0, res
    record = json.loads(_record_path(state_dir).read_text(encoding="utf-8"))
    assert record["job"] == JOB
    assert record["prereg_sha256"] == sha
    assert record["job_spec_sha256"] == _sha256_bytes(spec_path.read_bytes())
    assert record["checked"] == 1
    assert record["created"].endswith("Z")
    assert res["detail"] == {
        "job": JOB,
        "prereg_sha256": sha,
        "job_spec_sha256": record["job_spec_sha256"],
        "checked": 1,
    }


def test_job_spec_sha_is_over_raw_bytes_of_noncanonical_file(tmp_path, state_dir, run_cli):
    _project(tmp_path, run_cli)
    raw = (
        b'{  "runs" : [ {"eval_sets":["dev"],"seed":1,"arm":"a"} ],\n'
        b'"entry":"train.py", "platform":"stub", "max_hours":2, "job":"exp-001"}'
    )
    spec_path = _write_bytes(tmp_path / "job_spec.json", raw)
    prereg_path, sha = _write_prereg(tmp_path, _scope({"dev": ["a@1"]}))

    rc, res = _call(run_cli, state_dir, JOB, spec_path, prereg_path, sha)

    assert rc == 0, res
    record = json.loads(_record_path(state_dir).read_text(encoding="utf-8"))
    assert record["job_spec_sha256"] == hashlib.sha256(raw).hexdigest()
    assert res["detail"]["job_spec_sha256"] == hashlib.sha256(raw).hexdigest()


def test_prereg_sha256_is_accepted_in_uppercase_and_stored_lowercase(
    tmp_path, state_dir, run_cli
):
    _project(tmp_path, run_cli)
    spec_path = _write_spec(
        tmp_path, _spec_dict([{"arm": "a", "seed": 1, "eval_sets": ["dev"]}])
    )
    prereg_path, sha = _write_prereg(tmp_path, _scope({"dev": ["a@1"]}))

    rc, res = _call(run_cli, state_dir, JOB, spec_path, prereg_path, sha.upper())

    assert rc == 0, res
    record = json.loads(_record_path(state_dir).read_text(encoding="utf-8"))
    assert record["prereg_sha256"] == sha
