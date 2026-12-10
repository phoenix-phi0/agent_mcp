"""经临时命令表的端到端离线测试夹具。"""

from __future__ import annotations

import hashlib
import json
import pathlib
import subprocess
import sys
from typing import Any

import pytest

from devtools.cmdtable import build_temp_table, render_command
from tests.repo_paths import CMD_TABLE, premerge_base_table

ROOT = pathlib.Path(__file__).resolve().parent.parent.parent
FRAGMENT = ROOT / "exprun_cmd_table.fragment.json"
EXPRUN_PY = ROOT / "exprun.py"
# 合入后用仓库内命令表；它已含 exprun_* 表项，合并前先用 premerge_base_table 去掉
REAL_BASE_TABLE = CMD_TABLE

RESULT_KEYS = {"ok", "code", "retryable", "action", "detail"}


def _minimal_base_table(path: pathlib.Path) -> pathlib.Path:
    minimal = {"commands": [], "callers": {"workflow": {"allow": []}}}
    path.write_text(json.dumps(minimal, indent=2) + "\n", encoding="utf-8")
    return path


@pytest.fixture
def e2e_state_dir(tmp_path: pathlib.Path) -> pathlib.Path:
    d = tmp_path / "e2e_state"
    d.mkdir()
    return d


@pytest.fixture
def cmd_table(tmp_path: pathlib.Path, e2e_state_dir: pathlib.Path) -> dict[str, Any]:
    """生成临时命令表：存在真实基表时使用真实基表，否则使用最小有效基表。"""
    base = (
        premerge_base_table(tmp_path / "premerge_base_table.json")
        if REAL_BASE_TABLE.exists()
        else _minimal_base_table(tmp_path / "minimal_base_table.json")
    )
    out = tmp_path / "temp_cmd_table.json"
    return build_temp_table(base, FRAGMENT, e2e_state_dir, EXPRUN_PY, out)


@pytest.fixture
def e2e_job_id() -> str:
    return "e2e-job-001"


@pytest.fixture
def e2e_project(tmp_path: pathlib.Path) -> pathlib.Path:
    proj = tmp_path / "project"
    proj.mkdir()
    (proj / "train.py").write_text(
        "import json\n\n\ndef main() -> int:\n    return 0\n",
        encoding="utf-8",
    )
    return proj


@pytest.fixture
def e2e_job_spec(tmp_path: pathlib.Path, e2e_job_id: str) -> pathlib.Path:
    spec = {
        "job": e2e_job_id,
        "platform": "stub",
        "entry": "train.py",
        "args": ["--epochs", "1"],
        "runs": [
            {"arm": "baseline", "seed": 42, "eval_sets": ["dev_set"]},
        ],
        "max_hours": 1.0,
        "self_stop": True,
        "resources": {},
    }
    p = tmp_path / "job_spec.json"
    p.write_text(json.dumps(spec, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return p


@pytest.fixture
def e2e_lock(tmp_path: pathlib.Path) -> pathlib.Path:
    p = tmp_path / "requirements.lock"
    p.write_text("jsonschema==4.20.0\n", encoding="utf-8")
    return p


@pytest.fixture
def e2e_prereg(tmp_path: pathlib.Path) -> tuple[pathlib.Path, str]:
    data = {
        "eval_scope": {
            "by_set": {
                "dev_set": ["baseline@42"],
            }
        }
    }
    p = tmp_path / "prereg.json"
    p.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    digest = hashlib.sha256(p.read_bytes()).hexdigest()
    return p, digest


@pytest.fixture
def e2e_trace(tmp_path: pathlib.Path) -> pathlib.Path:
    """构造符合 exprun/trace.py 字段映射的人工同意花钱流程记录。"""
    trace = {
        "events": [
            {
                "type": "task",
                "source": "external",
                "step": "spend_gate_1",
                "started": "2026-12-10T10:00:00Z",
                "role": "HUMAN",
                "actor": "HUMAN",
                "format": "exp_spend_v4",
                "result": {
                    "decide": "同意",
                    "cost_cap_cny": 50.0,
                },
            }
        ]
    }
    p = tmp_path / "trace.json"
    p.write_text(json.dumps(trace, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return p


@pytest.fixture
def run_cmdtable(cmd_table: dict[str, Any]):
    """用 render_command 渲染并通过 sys.executable 执行子进程，校验结果行与退出码。"""

    def _run(
        name: str,
        params: dict[str, Any],
        *,
        env: dict[str, str] | None = None,
        table: dict[str, Any] | None = None,
    ) -> tuple[int, str, str, dict[str, Any]]:
        tbl = cmd_table if table is None else table
        argv = render_command(tbl, name, params)
        proc = subprocess.run(
            [sys.executable, *argv],
            capture_output=True,
            text=True,
            env=env,
            timeout=30,
        )
        lines = proc.stdout.splitlines()
        assert lines, f"{name}: stdout 为空; stderr={proc.stderr!r}"
        last_line = lines[-1]
        data = json.loads(last_line)
        assert isinstance(data, dict), f"{name}: 末行不是 JSON 对象"
        assert set(data.keys()) == RESULT_KEYS, f"{name}: 结果键集合不符 {set(data.keys())}"
        expected_rc = 0 if data["ok"] else 1
        assert proc.returncode == expected_rc, (
            f"{name}: rc={proc.returncode} 与 ok={data['ok']} 不符; data={data}"
        )
        return proc.returncode, proc.stdout, proc.stderr, data

    return _run
