from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from exprobot import __version__, cli
from exprobot.config import get_home
from exprobot.errors import ExprobotError
from tests.conftest import py


def test_get_home_default(monkeypatch):
    monkeypatch.delenv("EXPROBOT_HOME", raising=False)
    assert get_home() == Path.home() / ".exprobot"
    monkeypatch.setenv("EXPROBOT_HOME", "")
    assert get_home() == Path.home() / ".exprobot"


def test_get_home_absolute_override_does_not_create_directory(tmp_path, monkeypatch):
    path = tmp_path / "h"
    monkeypatch.setenv("EXPROBOT_HOME", str(path))
    assert get_home() == path
    assert not path.exists()


def test_get_home_relative_override(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("EXPROBOT_HOME", "rel")
    assert get_home() == Path(os.path.abspath("rel"))
    assert not (tmp_path / "rel").exists()


@pytest.mark.parametrize("raw", [" ", "\t", "  ", " x "])
def test_get_home_whitespace_value_is_a_real_relative_path(tmp_path, monkeypatch, raw):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("EXPROBOT_HOME", raw)
    assert get_home() == tmp_path / raw
    assert not (tmp_path / raw).exists()


def test_exprobot_error():
    error = ExprobotError("INVALID_NAME", "bad")
    assert isinstance(error, Exception)
    assert error.code == "INVALID_NAME"
    assert error.message == "bad"
    assert str(error) == "INVALID_NAME: bad"
    with pytest.raises(ExprobotError) as caught:
        raise error
    assert caught.value is error


def test_version_subprocess():
    root = Path(__file__).resolve().parents[1]
    result = subprocess.run([sys.executable, "-m", "exprobot", "--version"],
                            capture_output=True, text=True, cwd=root)
    assert result.returncode == 0
    assert result.stdout.startswith("exprobot ")
    assert __version__ in result.stdout


def test_no_arguments_subprocess():
    root = Path(__file__).resolve().parents[1]
    result = subprocess.run([sys.executable, "-m", "exprobot"],
                            capture_output=True, text=True, cwd=root)
    assert result.returncode == 2


def test_cli_version(capsys):
    assert cli.main(["--version"]) == 0
    output = capsys.readouterr().out
    assert output.startswith("exprobot ")
    assert __version__ in output


def test_fixtures_and_py(home, workdir):
    assert home.is_dir()
    assert os.environ["EXPROBOT_HOME"] == str(home)
    assert get_home() == home
    assert workdir.is_dir()
    assert workdir != home
    assert py("-c", "pass")[0] == sys.executable
    result = subprocess.run(py("-c", "print(1)"), capture_output=True, text=True)
    assert result.returncode == 0
    assert result.stdout.strip() == "1"
