"""Kaggle 占位适配器：只有接口，本批不做任何远端调用。"""

from __future__ import annotations

from exprun.platforms.base import Platform


class KagglePlatform(Platform):
    name = "kaggle"

    def capabilities(self) -> dict:
        return {"self_stop": False}

    def find(self, job: str, attempt: int) -> str | None:
        raise self._unsupported("find")

    def submit(
        self,
        job: str,
        attempt: int,
        job_spec: dict,
        manifest: dict,
        self_stop: bool,
        max_seconds: int | None = None,
    ) -> dict:
        raise self._unsupported("submit")

    def poll(self, remote_id: str) -> dict:
        raise self._unsupported("poll")

    def list_outputs(self, remote_id: str) -> list[dict]:
        raise self._unsupported("list_outputs")

    def read_output(self, remote_id: str, path: str, offset: int, length: int) -> bytes:
        raise self._unsupported("read_output")

    def stop(self, remote_id: str) -> dict:
        raise self._unsupported("stop")
