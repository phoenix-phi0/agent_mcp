from __future__ import annotations

import pathlib

import pytest


@pytest.fixture
def make_repo(tmp_path):
    """返回 _make(files)：在 tmp_path/repo 下按 dict 写文件，返回 repo 根 Path。

    键是相对路径（posix 分隔），自动建父目录；内容按 UTF-8 编码后写字节，不转换换行。
    """

    def _make(files: dict[str, str]) -> pathlib.Path:
        repo = tmp_path / "repo"
        repo.mkdir(exist_ok=True)
        for rel, content in files.items():
            target = repo.joinpath(*rel.split("/"))
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(content.encode("utf-8"))
        return repo

    return _make
