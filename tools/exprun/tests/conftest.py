"""测试公共 fixture：全部离线。

- no_network（autouse）：把 socket.socket 换成一调用就抛 RuntimeError 的实现。
- state_dir：tmp_path 下新建的临时 state-dir。
"""

import pathlib
import socket

import pytest


def _blocked_socket(*args, **kwargs):
    raise RuntimeError("测试禁止建立网络连接（no_network）")


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    monkeypatch.setattr(socket, "socket", _blocked_socket)


@pytest.fixture
def state_dir(tmp_path) -> pathlib.Path:
    d = tmp_path / "state"
    d.mkdir()
    return d


@pytest.fixture
def run_cli(state_dir):
    def _run(argv: list[str]) -> tuple[int, dict]:
        from exprun import cli

        return cli.run(["--state-dir", str(state_dir), *argv])

    return _run
