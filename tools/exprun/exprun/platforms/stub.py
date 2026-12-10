"""文件驱动的假平台 StubPlatform：用于离线测试与本地演练。"""

from __future__ import annotations

import json
import pathlib
from collections.abc import Callable

from exprun.errors import ExprunError
from exprun.platforms.base import Platform
from exprun.state import atomic_write_json, read_json, sha256_file

HOOKS: dict[str, Callable[[], None]] = {}


class StubPlatform(Platform):
    """基于 <state_dir>/stub_remote/ 文件系统的假平台适配器。"""

    name = "stub"

    def __init__(self, state_dir: pathlib.Path) -> None:
        super().__init__(state_dir)
        self._remote_dir = self.state_dir / "stub_remote"
        self._control_path = self._remote_dir / "control.json"
        self._calls_path = self._remote_dir / "calls.jsonl"
        self._runs_dir = self._remote_dir / "runs"

    def _read_control(self) -> dict:
        data = read_json(self._control_path, default={})
        if not isinstance(data, dict):
            return {}
        return data

    def _run_dir(self, remote_id: str) -> pathlib.Path | None:
        if (
            not isinstance(remote_id, str)
            or not remote_id
            or "/" in remote_id
            or "\\" in remote_id
            or ".." in remote_id
            or "\x00" in remote_id
        ):
            return None
        try:
            remote_id.encode("utf-8")
        except UnicodeEncodeError:
            return None
        return self._runs_dir / remote_id

    def _load_run(self, remote_id: str, op: str) -> tuple[pathlib.Path, dict]:
        run_dir = self._run_dir(remote_id)
        if run_dir is None:
            raise ExprunError("PLATFORM_ERROR", detail={"op": op, "remote_id": remote_id})
        run_path = run_dir / "run.json"
        if not run_path.is_file():
            raise ExprunError("PLATFORM_ERROR", detail={"op": op, "remote_id": remote_id})
        run = read_json(run_path)
        if not isinstance(run, dict):
            raise ExprunError("INTERNAL", detail={"error": "TypeError"})
        return run_dir, run

    def _append_call(self, op: str, job: str, attempt: int, remote_id: str) -> None:
        self._calls_path.parent.mkdir(parents=True, exist_ok=True)
        entry = {
            "op": op,
            "job": job,
            "attempt": attempt,
            "remote_id": remote_id,
        }
        line = json.dumps(entry, ensure_ascii=True) + "\n"
        with open(self._calls_path, "a", encoding="utf-8") as f:
            f.write(line)

    @staticmethod
    def _call_hook(name: str) -> None:
        hook = HOOKS.get(name)
        if hook is not None:
            hook()

    def capabilities(self) -> dict:
        control = self._read_control()
        return {"self_stop": bool(control.get("self_stop", True))}

    def find(self, job: str, attempt: int) -> str | None:
        if not isinstance(job, str):
            raise ExprunError("INPUT_INVALID", detail={"field": "job"})
        try:
            job.encode("utf-8")
        except UnicodeEncodeError as exc:
            raise ExprunError("INPUT_INVALID", detail={"field": "job"}) from exc
        remote_id = f"stub-{job}-{attempt}"
        run_dir = self._run_dir(remote_id)
        if run_dir is not None and (run_dir / "run.json").is_file():
            return remote_id
        return None

    def submit(
        self,
        job: str,
        attempt: int,
        job_spec: dict,
        manifest: dict,
        self_stop: bool,
        max_seconds: int | None = None,
    ) -> dict:
        if not isinstance(job, str):
            raise ExprunError("INPUT_INVALID", detail={"field": "job"})
        try:
            job.encode("utf-8")
        except UnicodeEncodeError as exc:
            raise ExprunError("INPUT_INVALID", detail={"field": "job"}) from exc
        remote_id = f"stub-{job}-{attempt}"
        run_dir = self._run_dir(remote_id)
        if run_dir is None:
            raise ExprunError("PLATFORM_ERROR", detail={"op": "submit", "remote_id": remote_id})
        run_path = run_dir / "run.json"
        if run_path.is_file():
            existing = read_json(run_path)
            if not isinstance(existing, dict):
                raise ExprunError("INTERNAL", detail={"error": "TypeError"})
            return {
                "remote_id": remote_id,
                "self_stop": bool(existing["self_stop"]),
            }

        self._call_hook("before_submit")
        control = self._read_control()
        if control.get("submit_error", "none") == "before_create":
            raise ExprunError("PLATFORM_ERROR", detail={"op": "submit"})

        cap_self_stop = bool(control.get("self_stop", True))
        effective_self_stop = bool(self_stop and cap_self_stop)

        outputs_dir = run_dir / "outputs"
        outputs_dir.mkdir(parents=True, exist_ok=True)
        run_data = {
            "job": job,
            "attempt": attempt,
            "phase": "RUNNING",
            "instance_alive": True,
            "self_stop": effective_self_stop,
            "max_seconds": max_seconds,
        }
        atomic_write_json(run_path, run_data)
        self._append_call("submit", job, attempt, remote_id)

        self._call_hook("after_submit")
        control_after = self._read_control()
        if control_after.get("submit_error", "none") == "after_create":
            raise ExprunError("PLATFORM_ERROR", detail={"op": "submit"})

        return {
            "remote_id": remote_id,
            "self_stop": effective_self_stop,
        }

    def poll(self, remote_id: str) -> dict:
        _, run = self._load_run(remote_id, "poll")
        control = self._read_control()
        res = {
            "phase": run["phase"],
            "instance_alive": bool(run["instance_alive"]),
            "cost_cny": control.get("cost_cny", None),
            "message": "",
        }
        # 模拟平台报告的已运行秒数（control.json 的 elapsed_seconds）；没写就不带这个键。
        if "elapsed_seconds" in control:
            res["elapsed_seconds"] = control["elapsed_seconds"]
        return res

    def list_outputs(self, remote_id: str) -> list[dict]:
        run_dir, _ = self._load_run(remote_id, "list_outputs")
        outputs_dir = run_dir / "outputs"
        if not outputs_dir.is_dir():
            return []

        items: list[dict] = []
        for entry in outputs_dir.rglob("*"):
            if entry.is_file():
                rel_path = entry.relative_to(outputs_dir).as_posix()
                items.append(
                    {
                        "path": rel_path,
                        "size": entry.stat().st_size,
                        "sha256": sha256_file(entry),
                    }
                )
        items.sort(key=lambda item: item["path"])
        return items

    def read_output(self, remote_id: str, path: str, offset: int, length: int) -> bytes:
        run_dir, _ = self._load_run(remote_id, "read_output")
        if (
            not isinstance(path, str)
            or not path
            or "\\" in path
            or "\x00" in path
            or path.startswith("/")
        ):
            raise ExprunError(
                "PLATFORM_ERROR",
                detail={"op": "read_output", "remote_id": remote_id, "path": path},
            )
        if offset < 0 or length < 0:
            raise ExprunError(
                "PLATFORM_ERROR",
                detail={"op": "read_output", "remote_id": remote_id, "path": path},
            )

        try:
            path.encode("utf-8")
        except UnicodeEncodeError as exc:
            raise ExprunError(
                "PLATFORM_ERROR",
                detail={"op": "read_output", "remote_id": remote_id, "path": "<invalid>"},
            ) from exc
        pure = pathlib.PurePosixPath(path)
        if pure.is_absolute() or ".." in pure.parts:
            raise ExprunError(
                "PLATFORM_ERROR",
                detail={"op": "read_output", "remote_id": remote_id, "path": path},
            )

        outputs_dir = run_dir / "outputs"
        outputs_root = outputs_dir.resolve()
        target = (outputs_dir / path).resolve()
        if not target.is_relative_to(outputs_root) or target == outputs_root or not target.is_file():
            raise ExprunError(
                "PLATFORM_ERROR",
                detail={"op": "read_output", "remote_id": remote_id, "path": path},
            )

        if length == 0:
            return b""

        with open(target, "rb") as f:
            f.seek(offset)
            return f.read(length)

    def stop(self, remote_id: str) -> dict:
        run_dir, run = self._load_run(remote_id, "stop")
        self._call_hook("before_stop")

        control = self._read_control()
        if bool(control.get("stop_error", False)):
            raise ExprunError("PLATFORM_ERROR", detail={"op": "stop", "remote_id": remote_id})

        cost_cny = control.get("cost_cny", None)
        res: dict = {"stopped": True, "cost_cny": cost_cny}
        # 同 poll：模拟平台报告的已运行秒数，没写就不带这个键。
        if "elapsed_seconds" in control:
            res["elapsed_seconds"] = control["elapsed_seconds"]
        if not bool(run.get("instance_alive", False)):
            return res

        updated = dict(run)
        updated["instance_alive"] = False
        atomic_write_json(run_dir / "run.json", updated)
        self._append_call("stop", str(run["job"]), int(run["attempt"]), remote_id)
        return res
