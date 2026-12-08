from __future__ import annotations

import os
from pathlib import Path

from . import config, launcher, runstate, store
from . import results as results_mod


class ExpRobot:
    def __init__(self, home: str | os.PathLike | None = None):
        self.home = config.get_home() if home is None else Path(os.path.abspath(os.fspath(home)))

    def register(self, name: str, command: list[str], cwd: str = '.',
                 result_file: str = 'result.json', timeout_seconds: float | None = None) -> dict:
        return store.register_experiment(self.home, name, command, cwd, result_file, timeout_seconds)

    def start(self, name: str) -> dict:
        return launcher.start_run(self.home, name)

    def status(self, run_id: str) -> dict:
        return runstate.get_run(self.home, run_id)

    def wait(self, run_id: str, timeout: float = 30) -> dict:
        return runstate.wait_run(self.home, run_id, timeout)

    def cancel(self, run_id: str) -> dict:
        return launcher.cancel_run(self.home, run_id)

    def results(self, run_id: str, tail: int = 20) -> dict:
        return results_mod.get_results(self.home, run_id, tail)

    def compare(self, run_id: str, against: str | None = None) -> dict:
        return results_mod.compare_runs(self.home, run_id, against)

    def list(self, recent: int = 5) -> list[dict]:
        return runstate.list_overview(self.home, recent)
