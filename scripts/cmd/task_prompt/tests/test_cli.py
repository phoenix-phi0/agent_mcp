from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from task_prompt import cli, config, pipeline

PROJECT = Path(__file__).resolve().parent.parent
REPO_FILES = {"a.py": "def f(x):\n    return x\n"}


def run_main(capfd, argv):
    code = cli.main(argv)
    cap = capfd.readouterr()
    assert cap.err == ""
    assert cap.out.endswith("\n")
    lines = cap.out.split("\n")
    assert len(lines) == 2 and lines[1] == ""
    return code, json.loads(lines[0])


def base(repo, *extra):
    return ["--root", str(repo), "--files", '["a.py"]', *extra]


def test_success_smoke(make_repo, capfd):
    repo = make_repo(REPO_FILES)
    code, res = run_main(capfd, base(repo, "--change-text", "x"))
    assert code == 0
    assert res["ok"] is True
    assert "error" not in res


def test_success_not_ready_exit_zero(make_repo, capfd):
    repo = make_repo(REPO_FILES)
    code, res = run_main(capfd, base(repo, "--change-text", "   "))
    assert code == 0
    assert res["ok"] is True and res["ready"] is False


def test_missing_root_args_invalid(capfd):
    code, res = run_main(capfd, ["--files", "[]", "--change-text", "x"])
    assert code == 1
    assert res["ok"] is False and res["error"]["code"] == "ARGS_INVALID"
    assert res["prompt"] == "" and res["cut"] == {}


def test_rework_not_implemented(make_repo, capfd):
    repo = make_repo(REPO_FILES)
    code, res = run_main(capfd, base(repo, "--change-text", "x", "--mode", "rework"))
    assert code == 1 and res["error"]["code"] == "NOT_IMPLEMENTED"


def test_dump_result_unsafe_chars():
    original = {"ok": True, "s": " \u0085 \ud800 中"}
    line, code = cli.dump_result(original)
    assert code == 0
    for ch in (" ", " ", "\u0085", "\ud800"):
        assert ch not in line
    assert "中" in line
    assert len(line.splitlines()) == 1
    assert json.loads(line) == original


def test_dump_result_too_large():
    res = {"ok": True, "prompt": "汉" * 25000}
    line, code = cli.dump_result(res)
    assert code == 1
    obj = json.loads(line)
    assert obj["ok"] is False and obj["error"]["code"] == "OUTPUT_TOO_LARGE"
    assert "20000" in obj["error"]["message"]
    assert len(line) + 1 <= config.MAX_LAST_LINE_CHARS


def test_dump_result_boundary():
    # 恰好 20000（含换行）不超限
    res = {"ok": True, "s": ""}
    overhead = len(json.dumps(res, ensure_ascii=False)) + 1
    res["s"] = "a" * (config.MAX_LAST_LINE_CHARS - overhead)
    line, code = cli.dump_result(res)
    assert code == 0 and len(line) + 1 == config.MAX_LAST_LINE_CHARS
    res["s"] += "a"
    assert cli.dump_result(res)[1] == 1


def test_dump_result_surrogates_expand_then_overflow():
    # 每个孤立代理字符转义后变 6 字符，转义后才超限
    res = {"ok": True, "s": "\ud800" * 5000}
    assert len(json.dumps(res, ensure_ascii=False)) < config.MAX_LAST_LINE_CHARS
    line, code = cli.dump_result(res)
    assert code == 1
    assert json.loads(line)["error"]["code"] == "OUTPUT_TOO_LARGE"


def test_dump_result_ok_false_exit_one():
    line, code = cli.dump_result(cli.error_result("X", "y"))
    assert code == 1 and json.loads(line)["error"] == {"code": "X", "message": "y"}


def test_error_result_shape():
    r = cli.error_result("ARGS_INVALID", "m")
    assert list(r) == ["ok", "ready", "prompt", "facts_count", "missing",
                       "lint", "drift", "cut", "error"]
    assert r == {"ok": False, "ready": False, "prompt": "", "facts_count": 0,
                 "missing": [], "lint": [], "drift": [], "cut": {},
                 "error": {"code": "ARGS_INVALID", "message": "m"}}


def test_output_too_large_via_main(make_repo, capfd):
    repo = make_repo(REPO_FILES)
    text = "汉" * 25000
    code, res = run_main(capfd, base(repo, "--change-text", text, "--max-chars", "100000"))
    assert code == 1 and res["error"]["code"] == "OUTPUT_TOO_LARGE"


def test_big_need_roundtrip(make_repo, capfd):
    from tests.helpers import parse_need_block

    repo = make_repo(REPO_FILES)
    text = ("改动 {x} \"引号\" 'q'\n第二行 汉字\n" * 400)[:8000]
    code, res = run_main(capfd, base(repo, "--change-text", text, "--max-chars", "30000"))
    assert code == 0
    assert parse_need_block(res["prompt"]) == text
    assert len(json.dumps(res, ensure_ascii=False)) + 1 <= config.MAX_LAST_LINE_CHARS


def test_lone_surrogate_text(make_repo, capfd):
    from tests.helpers import parse_need_block

    repo = make_repo(REPO_FILES)
    text = "改 \ud800 结尾"
    code = cli.main(base(repo, "--change-text", text))
    cap = capfd.readouterr()
    assert code == 0 and cap.err == ""
    cap.out.encode("utf-8")
    res = json.loads(cap.out.splitlines()[-1])
    assert parse_need_block(res["prompt"]) == text
    assert any(i["rule"] == "lone_surrogate" for i in res["lint"])


ARGS_CASES = {
    "no_files": lambda r: ["--root", str(r), "--change-text", "x"],
    "both_change": lambda r: base(r, "--change-text", "x", "--change-path", "p"),
    "no_change": lambda r: base(r),
    "bad_int": lambda r: base(r, "--change-text", "x", "--max-asserts", "abc"),
    "neg_int": lambda r: base(r, "--change-text", "x", "--max-asserts", "-1"),
    "zero_chars": lambda r: base(r, "--change-text", "x", "--max-chars", "0"),
    "bad_mode": lambda r: base(r, "--change-text", "x", "--mode", "zzz"),
    "unknown": lambda r: base(r, "--change-text", "x", "--nope", "1"),
    "abbrev": lambda r: base(r, "--change-te", "x"),
    "help": lambda r: base(r, "--change-text", "x", "--help"),
    "files_not_json": lambda r: ["--root", str(r), "--files", "[", "--change-text", "x"],
    "files_not_list": lambda r: ["--root", str(r), "--files", '"a.py"', "--change-text", "x"],
    "files_nonstr": lambda r: ["--root", str(r), "--files", '["a.py", 1]', "--change-text", "x"],
}


@pytest.mark.parametrize("name", sorted(ARGS_CASES))
def test_args_invalid(name, make_repo, capfd):
    repo = make_repo(REPO_FILES)
    code, res = run_main(capfd, ARGS_CASES[name](repo))
    assert code == 1 and res["error"]["code"] == "ARGS_INVALID"


def test_max_asserts_zero_ok(make_repo, capfd):
    repo = make_repo(REPO_FILES)
    code, res = run_main(capfd, base(repo, "--change-text", "x", "--max-asserts", "0"))
    assert code == 0


def test_root_invalid(make_repo, capfd, tmp_path):
    code, res = run_main(capfd, ["--root", str(tmp_path / "nope"), "--files", "[]",
                                 "--change-text", "x"])
    assert code == 1 and res["error"]["code"] == "ROOT_INVALID"


def test_change_path_reads_exact_bytes(make_repo, capfd, tmp_path):
    from tests.helpers import parse_need_block

    repo = make_repo(REPO_FILES)
    p = tmp_path / "need.txt"
    text = "第一行\r\n  第二行  \r\n\n"
    p.write_bytes(text.encode("utf-8"))
    code, res = run_main(capfd, base(repo, "--change-path", str(p)))
    assert code == 0
    assert parse_need_block(res["prompt"]) == text


def test_change_path_unreadable(make_repo, capfd, tmp_path):
    repo = make_repo(REPO_FILES)
    bad = tmp_path / "bad.txt"
    bad.write_bytes(b"\xff\xfe")
    for path in (tmp_path / "missing.txt", bad, tmp_path):
        code, res = run_main(capfd, base(repo, "--change-path", str(path)))
        assert code == 1 and res["error"]["code"] == "CHANGE_PATH_UNREADABLE"
        assert str(tmp_path) not in res["error"]["message"]


def test_files_invalid(make_repo, capfd):
    repo = make_repo(REPO_FILES)
    for files in ('[" "]', '["a\\u0000b"]', '[""]'):
        code, res = run_main(capfd, ["--root", str(repo), "--files", files,
                                     "--change-text", "x"])
        assert code == 1 and res["error"]["code"] == "FILES_INVALID", files


def _contract(modules):
    return json.dumps({"architecture": {"modules": modules}})


def test_contract_invalid(make_repo, capfd, tmp_path):
    cases = []
    cases.append({"CONTRACT.json": "{"})
    cases.append({"CONTRACT.json": _contract([{"name": "m", "files": [" "]}])})
    cases.append({"CONTRACT.json": _contract([{"name": "m", "files": ["a/../b.py"]}])})
    for i, files in enumerate(cases):
        sub = tmp_path / ("r%d" % i)
        sub.mkdir()
        for k, v in files.items():
            (sub / k).write_text(v, encoding="utf-8")
        code, res = run_main(capfd, ["--root", str(sub), "--files", "[]",
                                     "--change-text", "x"])
        assert code == 1 and res["error"]["code"] == "CONTRACT_INVALID", i
    d = tmp_path / "dir"
    (d / "CONTRACT.json").mkdir(parents=True)
    code, res = run_main(capfd, ["--root", str(d), "--files", "[]", "--change-text", "x"])
    assert res["error"]["code"] == "CONTRACT_INVALID" and code == 1
    ln = tmp_path / "ln"
    ln.mkdir()
    (ln / "CONTRACT.json").symlink_to(ln / "nowhere.json")
    code, res = run_main(capfd, ["--root", str(ln), "--files", "[]", "--change-text", "x"])
    assert res["error"]["code"] == "CONTRACT_INVALID" and code == 1


def test_internal_error(make_repo, capfd, monkeypatch):
    repo = make_repo(REPO_FILES)

    def boom(*a, **k):
        raise RuntimeError("secret /abs/path")

    monkeypatch.setattr(pipeline, "run", boom)
    code, res = run_main(capfd, base(repo, "--change-text", "x"))
    assert code == 1
    assert res["error"] == {"code": "INTERNAL_ERROR", "message": "RuntimeError"}


def test_priority(make_repo, capfd, tmp_path):
    repo = make_repo(REPO_FILES)
    missing = str(tmp_path / "missing.txt")
    bad_root = str(tmp_path / "noroot")

    def code_of(argv):
        _, res = run_main(capfd, argv)
        return res["error"]["code"]

    assert code_of(["--root", str(repo), "--files", "[", "--change-text", "x",
                    "--mode", "rework"]) == "NOT_IMPLEMENTED"
    assert code_of(["--root", bad_root, "--files", "[]", "--change-text", "x",
                    "--mode", "rework"]) == "NOT_IMPLEMENTED"
    assert code_of(["--root", bad_root, "--files", "[]",
                    "--change-path", missing]) == "ROOT_INVALID"
    assert code_of(["--root", str(repo), "--files", "[",
                    "--change-path", missing]) == "CHANGE_PATH_UNREADABLE"
    assert code_of(["--root", bad_root, "--files", "[", "--mode", "rework",
                    "--change-text", "x", "--change-path", missing]) == "ARGS_INVALID"
    assert code_of(["--root", str(repo), "--files", "[]", "--mode", "zzz",
                    "--change-text", "x", "--change-path", missing]) == "ARGS_INVALID"
    bad = tmp_path / "badc"
    bad.mkdir()
    (bad / "CONTRACT.json").write_text("{", encoding="utf-8")
    assert code_of(["--root", str(bad), "--files", "[]",
                    "--change-text", ""]) == "CONTRACT_INVALID"
    assert code_of(["--root", str(bad), "--files", '[" "]',
                    "--change-text", "x"]) == "CONTRACT_INVALID"


def test_deterministic_and_no_side_effects(make_repo):
    repo = make_repo(REPO_FILES)
    before = sorted(str(p.relative_to(repo)) for p in repo.rglob("*"))
    argv = [sys.executable, "-m", "task_prompt", *base(repo, "--change-text", "改 f")]
    r1 = subprocess.run(argv, cwd=str(PROJECT), capture_output=True)
    r2 = subprocess.run(argv, cwd=str(PROJECT), capture_output=True)
    assert r1.returncode == 0 and r1.stderr == b""
    assert r1.stdout == r2.stdout
    assert str(repo).encode() not in r1.stdout
    assert sorted(str(p.relative_to(repo)) for p in repo.rglob("*")) == before
    assert r1.stdout.count(b"\n") == 1 and b"\r" not in r1.stdout


def test_subprocess_error_exit_code():
    r = subprocess.run([sys.executable, "-m", "task_prompt", "--bogus"],
                       cwd=str(PROJECT), capture_output=True)
    assert r.returncode == 1 and r.stderr == b""
    assert json.loads(r.stdout.decode("utf-8"))["error"]["code"] == "ARGS_INVALID"


# ---- 第3项补充：subprocess 表驱动、成功路径、边界 ----

def _sub(argv):
    return subprocess.run([sys.executable, "-m", "task_prompt", *argv],
                          cwd=str(PROJECT), capture_output=True)


def _both(capfd, argv, code_expected):
    code, res = run_main(capfd, argv)
    assert code == 1 and res["ok"] is False
    assert res["error"]["code"] == code_expected
    r = _sub(argv)
    assert r.returncode == 1 and r.stderr == b""
    out = r.stdout.decode("utf-8")
    assert out.endswith("\n") and len(out.splitlines()) == 1
    assert json.loads(out)["error"]["code"] == code_expected


def _cases(make_repo, tmp_path):
    repo = make_repo(REPO_FILES)
    bad = tmp_path / "bad.bin"
    bad.write_bytes(b"\xff\xfe\x00")
    cases = []
    for n, f in sorted(ARGS_CASES.items()):
        cases.append((f(repo), "ARGS_INVALID"))
    cases.append((base(repo, "--change-text", "x", "--mode", "rework"), "NOT_IMPLEMENTED"))
    cases.append((["--root", str(tmp_path / "nope"), "--files", "[]",
                   "--change-text", "x"], "ROOT_INVALID"))
    for p in (tmp_path / "missing", tmp_path, bad):
        cases.append((base(repo, "--change-path", str(p)), "CHANGE_PATH_UNREADABLE"))
    for fl in ('["  "]', '["a\\u0000.py"]'):
        cases.append((["--root", str(repo), "--files", fl, "--change-text", "x"],
                      "FILES_INVALID"))
    cases.append((base(repo, "--change-text", "汉" * 25000, "--max-chars", "100000"),
                  "OUTPUT_TOO_LARGE"))
    return cases


def test_error_codes_main_and_subprocess(make_repo, capfd, tmp_path):
    for argv, code in _cases(make_repo, tmp_path):
        _both(capfd, argv, code)


@pytest.mark.parametrize("kind", ["badjson", "dir", "dangling", "space", "dotdot"])
def test_contract_invalid_main_and_subprocess(kind, capfd, tmp_path):
    root = tmp_path / ("r_" + kind)
    root.mkdir()
    c = root / "CONTRACT.json"
    if kind == "badjson":
        c.write_text("{", encoding="utf-8")
    elif kind == "dir":
        c.mkdir()
    elif kind == "dangling":
        c.symlink_to(root / "nowhere")
    else:
        f = " " if kind == "space" else "../x"
        c.write_text(_contract([dict(name="m", files=[f])]), encoding="utf-8")
    _both(capfd, ["--root", str(root), "--files", "[]", "--change-text", "x"],
          "CONTRACT_INVALID")


def test_both_change_args_beat_other_errors(make_repo, capfd, tmp_path):
    repo = make_repo(REPO_FILES)
    for extra in (["--root", str(tmp_path / "no")], ["--root", str(repo), "--mode", "rework"]):
        argv = ["--files", "[]", "--change-text", "x", "--change-path", "p"] + extra
        code, res = run_main(capfd, argv)
        assert res["error"]["code"] == "ARGS_INVALID"


def test_change_path_crlf_no_trailing_newline(make_repo, capfd, tmp_path):
    from tests.helpers import parse_need_block

    repo = make_repo(REPO_FILES)
    p = tmp_path / "n.txt"
    text = "改 f\r\n第二行"
    p.write_bytes(text.encode("utf-8"))
    code, res = run_main(capfd, base(repo, "--change-path", str(p)))
    assert code == 0 and parse_need_block(res["prompt"]) == text


def test_change_path_relative_and_absolute(make_repo, capfd, tmp_path, monkeypatch):
    from tests.helpers import parse_need_block

    repo = make_repo(REPO_FILES)
    (tmp_path / "rel.txt").write_text("改 f", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    for path in ("rel.txt", str(tmp_path / "rel.txt")):
        code, res = run_main(capfd, base(repo, "--change-path", path))
        assert code == 0 and parse_need_block(res["prompt"]) == "改 f"


def test_files_glob(make_repo, capfd):
    repo = make_repo({"tools/a.py": "def f(a):\n    return a\n"})
    code, res = run_main(capfd, ["--root", str(repo), "--files", '["tools/*.py"]',
                                 "--change-text", "改 f"])
    assert code == 0 and res["ok"] is True and res["facts_count"] >= 1
    assert "tools/a.py" in res["prompt"]


@pytest.mark.parametrize("n", [19998, 19999, 20000])
def test_dump_result_line_length_boundary(n):
    res = {"ok": True, "s": ""}
    base_len = len(json.dumps(res, ensure_ascii=False))
    res["s"] = "a" * (n - base_len)
    line, code = cli.dump_result(res)
    assert len(json.dumps(res, ensure_ascii=False)) == n
    if n + 1 <= 20000:
        assert code == 0 and len(line) == n
    else:
        assert code == 1
        assert json.loads(line)["error"]["code"] == "OUTPUT_TOO_LARGE"


def test_dump_result_20001_rewritten_fields_empty():
    res = {"ok": True, "prompt": "a" * 20000}
    line, code = cli.dump_result(res)
    obj = json.loads(line)
    assert code == 1 and obj["prompt"] == "" and obj["missing"] == []
    assert obj["cut"] == {} and obj["facts_count"] == 0


def test_dump_result_surrogates_4000_overflow():
    res = {"ok": True, "s": "\ud800" * 4000}
    assert len(json.dumps(res, ensure_ascii=False)) < 20000
    line, code = cli.dump_result(res)
    assert code == 1 and json.loads(line)["error"]["code"] == "OUTPUT_TOO_LARGE"


def test_output_has_no_abs_path_and_repo_unchanged(make_repo, capfd):
    repo = make_repo(REPO_FILES)
    snap = {str(p.relative_to(repo)): p.read_bytes() for p in repo.rglob("*") if p.is_file()}
    cli.main(base(repo, "--change-text", "改 f"))
    out = capfd.readouterr().out
    assert str(repo) not in out
    assert snap == {str(p.relative_to(repo)): p.read_bytes()
                    for p in repo.rglob("*") if p.is_file()}
