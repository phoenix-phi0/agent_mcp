from __future__ import annotations

import os
import shutil

import pytest

from task_prompt import scope
from task_prompt.models import MissingItem, ToolError

need_symlink = pytest.mark.skipif(
    not hasattr(os, "symlink"), reason="platform has no os.symlink"
)


def test_scope_result_defaults_are_empty_lists():
    result = scope.ScopeResult()
    assert result.files == []
    assert result.existing == []
    assert result.notes == []
    assert result.blocked == []
    other = scope.ScopeResult()
    other.files.append("a.py")
    assert result.files == []


def test_scope_result_holds_missing_items():
    note = MissingItem("file:x.py", "not found", False)
    result = scope.ScopeResult(files=["x.py"], notes=[note])
    assert result.files == ["x.py"]
    assert result.notes[0].to_dict() == {
        "key": "file:x.py",
        "reason": "not found",
        "blocking": False,
    }


def test_is_inside_root():
    assert scope.is_inside_root("/a/b", "/a/b")
    assert scope.is_inside_root("/a/b", "/a/b/c.py")
    assert not scope.is_inside_root("/a/b", "/a/bc")
    assert not scope.is_inside_root("/a/b", "/a/c.py")
    assert not scope.is_inside_root("/a/b", "/etc/passwd")


def test_is_inside_root_resolves_symlink(tmp_path, monkeypatch):
    real = tmp_path / "real"
    real.mkdir()
    link = tmp_path / "link"
    if hasattr(os, "symlink"):
        link.symlink_to(real, target_is_directory=True)
        assert scope.is_inside_root(link, link / "x.py")
        assert not scope.is_inside_root(real, tmp_path / "outside.py")
    else:
        pytest.skip("platform has no os.symlink")


def test_read_text_raw_keeps_crlf_and_bom(make_repo):
    repo = make_repo({"a.txt": "\ufeffline1\r\nline2\rline3\n"})
    assert scope.read_text_raw(repo, "a.txt") == "\ufeffline1\r\nline2\rline3\n"


def test_read_text_normalized_unifies_newlines(make_repo):
    repo = make_repo({"a.txt": "\ufeffline1\r\nline2\rline3\n"})
    assert scope.read_text_normalized(repo, "a.txt") == "\ufeffline1\nline2\nline3\n"


def test_read_text_raw_escape_dotdot(make_repo):
    repo = make_repo({"a.txt": "x"})
    with pytest.raises(ValueError):
        scope.read_text_raw(repo, "../x")
    with pytest.raises(ValueError):
        scope.read_text_raw(repo, "sub/../../x")
    with pytest.raises(ValueError):
        scope.read_text_raw(repo, "/etc/passwd")


@need_symlink
def test_read_text_raw_escape_symlink_file(make_repo, tmp_path):
    repo = make_repo({"a.txt": "inside"})
    outside = tmp_path / "outside.txt"
    outside.write_text("SECRET", encoding="utf-8")
    link = repo / "link.txt"
    link.symlink_to(outside)
    with pytest.raises(ValueError):
        scope.read_text_raw(repo, "link.txt")


@need_symlink
def test_read_text_raw_escape_symlink_dir(make_repo, tmp_path):
    repo = make_repo({"sub/a.txt": "inside"})
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "a.txt").write_text("SECRET", encoding="utf-8")
    link = repo / "linkdir"
    link.symlink_to(outside, target_is_directory=True)
    with pytest.raises(ValueError):
        scope.read_text_raw(repo, "linkdir/a.txt")


@need_symlink
def test_read_text_raw_hook_swaps_file_to_outside_link(
    make_repo, tmp_path, monkeypatch
):
    repo = make_repo({"a.txt": "inside"})
    outside = tmp_path / "outside.txt"
    outside.write_text("SECRET", encoding="utf-8")

    def swap(rel):
        target = repo / rel
        target.unlink()
        target.symlink_to(outside)

    monkeypatch.setattr(scope, "_after_check_hook", swap)
    with pytest.raises(ValueError):
        scope.read_text_raw(repo, "a.txt")
    assert scope._after_check_hook is swap


@need_symlink
def test_read_text_raw_inside_symlink_still_readable(make_repo):
    repo = make_repo({"a.txt": "hello"})
    link = repo / "link.txt"
    link.symlink_to(repo / "a.txt")
    assert scope.read_text_raw(repo, "link.txt") == "hello"


def test_read_text_raw_directory_raises_oserror(make_repo):
    repo = make_repo({"sub/a.txt": "x"})
    with pytest.raises(OSError):
        scope.read_text_raw(repo, "sub")


def test_read_text_raw_missing_raises_oserror(make_repo):
    repo = make_repo({"a.txt": "x"})
    with pytest.raises(OSError):
        scope.read_text_raw(repo, "nope.txt")


def test_list_dir_sorted_and_root(make_repo):
    repo = make_repo({"b.txt": "b", "a.txt": "a", "sub/c.txt": "c"})
    assert scope.list_dir(repo, "") == ["a.txt", "b.txt", "sub"]
    assert scope.list_dir(repo, "sub") == ["c.txt"]


def test_list_dir_escape_dotdot(make_repo):
    repo = make_repo({"a.txt": "x"})
    with pytest.raises(ValueError):
        scope.list_dir(repo, "..")
    with pytest.raises(ValueError):
        scope.list_dir(repo, "../x")


@need_symlink
def test_list_dir_escape_symlink_dir(make_repo, tmp_path):
    repo = make_repo({"a.txt": "x"})
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "a.txt").write_text("SECRET", encoding="utf-8")
    link = repo / "linkdir"
    link.symlink_to(outside, target_is_directory=True)
    with pytest.raises(ValueError):
        scope.list_dir(repo, "linkdir")


@need_symlink
def test_list_dir_hook_swaps_dir_to_outside_link(
    make_repo, tmp_path, monkeypatch
):
    repo = make_repo({"sub/a.txt": "inside"})
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "a.txt").write_text("SECRET", encoding="utf-8")

    def swap(rel):
        target = repo / rel
        shutil.rmtree(target)
        target.symlink_to(outside, target_is_directory=True)

    monkeypatch.setattr(scope, "_after_check_hook", swap)
    with pytest.raises(ValueError):
        scope.list_dir(repo, "sub")


def test_list_dir_unreadable_dir_blocked(make_repo):
    repo = make_repo({"sub/a.txt": "x"})
    if os.geteuid() == 0:
        pytest.skip("running as root: chmod 000 does not block reads")
    sub = repo / "sub"
    sub.chmod(0o000)
    try:
        with pytest.raises(OSError):
            scope.list_dir(repo, "sub")
    finally:
        sub.chmod(0o755)


def test_platform_without_dir_fd_raises_oserror(make_repo, monkeypatch):
    repo = make_repo({"a.txt": "x", "sub/b.txt": "y"})
    monkeypatch.setattr(os, "supports_dir_fd", frozenset())
    with pytest.raises(OSError):
        scope.list_dir(repo, "")
    with pytest.raises(OSError):
        scope.read_text_raw(repo, "a.txt")


@pytest.mark.parametrize(
    "pattern, expected",
    [
        ("tools/", "tools/**"),
        ("./a//b.py", "a/b.py"),
        ("", ""),
        ("/", ""),
        ("./", ""),
        ("a/../b", "a/../b"),
        ("tools/*.py", "tools/*.py"),
    ],
)
def test_normalize_pattern_table(pattern, expected):
    assert scope.normalize_pattern(pattern) == expected


@pytest.mark.parametrize(
    "path, patterns, expected",
    [
        # 普通段：'*' 不跨 '/'
        ("tools/a.py", ["tools/*.py"], True),
        ("tools/sub/a.py", ["tools/*.py"], False),
        ("tools/a.py", ["tools/?.py"], True),
        # 'tools/**'：匹配文件路径，不匹配目录本身
        ("tools/a.py", ["tools/**"], True),
        ("tools/sub/deep/b.py", ["tools/**"], True),
        ("tools", ["tools/**"], False),
        # 'tools/**/*.py'：'**' 可以零层
        ("tools/a.py", ["tools/**/*.py"], True),
        ("tools/sub/deep/b.py", ["tools/**/*.py"], True),
        ("tools/x.txt", ["tools/**/*.py"], False),
        # 目录模式与 'tools/**' 等价
        ("tools/a.py", ["tools/"], True),
        ("tools/sub/a.py", ["tools/"], True),
        ("tools", ["tools/"], False),
        # 开头的 '**'
        ("a.py", ["**/a.py"], True),
        ("tools/sub/a.py", ["**/a.py"], True),
        ("tools/b.py", ["**/a.py"], False),
        # 字面路径只做相等比较，不要求存在
        ("tools/a.py", ["tools/a.py"], True),
        ("tools/missing.py", ["tools/missing.py"], True),
        ("tools/a.pyc", ["tools/a.py"], False),
        # 多个 '**'
        ("a/b/c.py", ["a/**/b/**/c.py"], True),
        ("a/x/b/y/z/c.py", ["a/**/b/**/c.py"], True),
        ("a/b", ["a/**/b/**/c.py"], False),
        # 多个 patterns：任一命中即 True；空列表 False
        ("tools/sub/a.py", ["x/*.py", "tools/**"], True),
        ("docs/a.md", ["tools/**", "src/*.py"], False),
        ("tools/a.py", [], False),
        # 归一化为空串的 pattern 不匹配任何路径
        ("tools/a.py", ["/"], False),
        ("tools/a.py", ["./"], False),
    ],
)
def test_matches_any_table(path, patterns, expected):
    assert scope.matches_any(path, patterns) is expected


def _blocked_keys(result: scope.ScopeResult) -> list[str]:
    return [item.key for item in result.blocked]


def _note_keys(result: scope.ScopeResult) -> list[str]:
    return [item.key for item in result.notes]


def test_resolve_files_glob_sorted_dedup_no_dirs(make_repo):
    repo = make_repo(
        {
            "tools/b.py": "b",
            "tools/a.py": "a",
            "tools/sub/c.py": "c",
            "tools/notpy.txt": "t",
        }
    )
    (repo / "tools" / "adir.py").mkdir()
    patterns = ["tools/*.py", "tools/a.py"]
    result = scope.resolve_files(repo, patterns)
    assert result.files == ["tools/a.py", "tools/b.py"]
    assert result.existing == ["tools/a.py", "tools/b.py"]
    assert result.blocked == []
    assert scope.resolve_files(repo, patterns) == result


def test_resolve_files_dotdot_escape_blocked(make_repo):
    repo = make_repo({"a/b.py": "x", "b.py": "y"})
    result = scope.resolve_files(repo, ["../x.py", "/etc/passwd", "a/../../x"])
    assert result.files == []
    assert result.existing == []
    assert _blocked_keys(result) == [
        "files:escape:0",
        "files:escape:1",
        "files:escape:2",
    ]
    assert "files:empty" not in _blocked_keys(result)
    assert str(repo) not in repr(result)


def test_resolve_files_dotdot_inside_real_dir_not_escape(make_repo):
    repo = make_repo({"a/keep.txt": "k", "b.py": "y"})
    result = scope.resolve_files(repo, ["a/../b.py"])
    assert result.files == ["b.py"]
    assert result.existing == ["b.py"]
    assert result.blocked == []


@need_symlink
def test_resolve_files_escape_then_return_blocked(make_repo, tmp_path):
    repo = make_repo({"tools/a.py": "x"})
    outside = tmp_path / "outside"
    outside.mkdir()
    link = repo / "link_out"
    link.symlink_to(outside, target_is_directory=True)
    result = scope.resolve_files(
        repo, ["link_out/../tools/a.py", "link_out/../../x"]
    )
    assert result.files == []
    assert _blocked_keys(result) == ["files:escape:0", "files:escape:1"]


@need_symlink
def test_resolve_files_symlink_outside_blocked_literal_and_glob(
    make_repo, tmp_path
):
    repo = make_repo({"tools/a.py": "x", "tools/b.py": "y"})
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.py").write_text("SECRET", encoding="utf-8")
    (outside / "inner").mkdir()
    (outside / "inner" / "c.py").write_text("SECRET", encoding="utf-8")
    (repo / "tools" / "leak.py").symlink_to(outside / "secret.py")
    (repo / "linkdir").symlink_to(outside / "inner", target_is_directory=True)
    result = scope.resolve_files(
        repo, ["tools/leak.py", "linkdir/c.py", "tools/*.py"]
    )
    assert result.files == ["tools/a.py", "tools/b.py"]
    assert result.existing == ["tools/a.py", "tools/b.py"]
    assert _blocked_keys(result) == [
        "files:escape:0",
        "files:escape:1",
        "files:escape:2",
    ]


@need_symlink
def test_resolve_files_glob_through_outside_link_dir_blocked_without_match(
    make_repo, tmp_path
):
    repo = make_repo({"tools/a.py": "x"})
    outside = tmp_path / "outside"
    outside.mkdir()
    (repo / "link_dir").symlink_to(outside, target_is_directory=True)
    result = scope.resolve_files(repo, ["link_dir/*.py", "link_dir/**/x.py"])
    assert result.files == []
    assert _blocked_keys(result) == ["files:escape:0", "files:escape:1"]


def test_resolve_files_invalid_items_raise_files_invalid(make_repo):
    repo = make_repo({"a.py": "x"})
    for bad in ([123], ["  "], ["a\x00b.py"], [None], [b"a.py"]):
        with pytest.raises(ToolError) as excinfo:
            scope.resolve_files(repo, bad)
        assert excinfo.value.code == "FILES_INVALID"


def test_resolve_files_empty_patterns_blocked(make_repo):
    repo = make_repo({"a.py": "x"})
    result = scope.resolve_files(repo, [])
    assert result.files == []
    assert _blocked_keys(result) == ["files"]
    assert result.blocked[0].blocking is True


def test_resolve_files_literal_dir_gives_files_empty(make_repo):
    repo = make_repo({"tools/a.py": "x"})
    result = scope.resolve_files(repo, ["tools/"])
    assert result.files == []
    assert _blocked_keys(result) == ["files:empty"]
    assert _note_keys(result) == ["file:tools"]


def test_resolve_files_new_literal_path_in_files_without_empty(make_repo):
    repo = make_repo({"tools/a.py": "x"})
    result = scope.resolve_files(repo, ["new/x.py"])
    assert result.files == ["new/x.py"]
    assert result.existing == []
    assert result.blocked == []
    assert _note_keys(result) == ["file:new/x.py"]


def test_resolve_files_unmatched_glob_notes_and_files_empty(make_repo):
    repo = make_repo({"tools/a.py": "x"})
    result = scope.resolve_files(repo, ["tools/*.md"])
    assert result.files == []
    assert _blocked_keys(result) == ["files:empty"]
    assert _note_keys(result) == ["file:tools/*.md"]


def test_resolve_files_double_star_collects_files_at_any_depth(make_repo):
    repo = make_repo(
        {
            "tools/a.py": "a",
            "tools/sub/b.py": "b",
            "tools/sub/deep/c.py": "c",
            "tools/sub/note.txt": "t",
        }
    )
    (repo / "tools" / "emptydir").mkdir()
    result = scope.resolve_files(repo, ["tools/**"])
    assert result.files == [
        "tools/a.py",
        "tools/sub/b.py",
        "tools/sub/deep/c.py",
        "tools/sub/note.txt",
    ]
    assert result.existing == result.files
    assert result.blocked == []


@need_symlink
def test_resolve_files_matches_any_consistency(make_repo):
    repo = make_repo(
        {
            "tools/a.py": "a",
            "tools/sub/a.py": "a",
            "tools/sub/deep/b.py": "b",
            "tools/sub/note.txt": "t",
        }
    )
    (repo / "tools" / "ln.py").symlink_to(repo / "tools" / "a.py")
    existing = [
        "tools/a.py",
        "tools/ln.py",
        "tools/sub/a.py",
        "tools/sub/deep/b.py",
        "tools/sub/note.txt",
    ]
    for pattern in [
        "tools/*.py",
        "tools/**",
        "tools/**/*.py",
        "tools/a.py",
        "**/a.py",
    ]:
        expected = sorted(
            p for p in existing if scope.matches_any(p, [pattern])
        )
        result = scope.resolve_files(repo, [pattern])
        assert result.files == expected, pattern
        assert result.existing == expected, pattern


@need_symlink
def test_resolve_files_glob_hook_swaps_dir_to_outside_link(
    make_repo, tmp_path, monkeypatch
):
    repo = make_repo({"sub/a.py": "inside"})
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "evil.py").write_text("SECRET", encoding="utf-8")

    def swap(rel):
        target = repo / rel
        shutil.rmtree(target)
        target.symlink_to(outside, target_is_directory=True)

    monkeypatch.setattr(scope, "_after_check_hook", swap)
    result = scope.resolve_files(repo, ["sub/*.py"])
    assert result.files == []
    assert _blocked_keys(result) == ["files:escape:0"]
    assert "evil.py" not in result.files


def test_resolve_files_unreadable_dir_blocked(make_repo):
    repo = make_repo({"sub/a.py": "x"})
    if os.geteuid() == 0:
        pytest.skip("running as root: chmod 000 does not block reads")
    sub = repo / "sub"
    sub.chmod(0o000)
    try:
        result = scope.resolve_files(repo, ["sub/*.py"])
    finally:
        sub.chmod(0o755)
    assert result.files == []
    assert _blocked_keys(result) == ["files:unreadable:0"]


@need_symlink
def test_resolve_files_double_star_symlink_cycle(make_repo):
    repo = make_repo(
        {
            "tools/a.py": "a",
            "tools/sub/b.py": "b",
        }
    )
    (repo / "tools" / "sub" / "loop").symlink_to(
        repo / "tools", target_is_directory=True
    )
    result = scope.resolve_files(repo, ["tools/**"])
    assert result.files == ["tools/a.py", "tools/sub/b.py"]
    assert result.existing == result.files
    assert result.blocked == []
    again = scope.resolve_files(repo, ["tools/**/b.py"])
    assert again.files == ["tools/sub/b.py"]
    assert again.blocked == []


def test_resolve_files_platform_without_dir_fd_unreadable(
    make_repo, monkeypatch
):
    repo = make_repo({"sub/a.py": "x"})
    monkeypatch.setattr(os, "supports_dir_fd", frozenset())
    result = scope.resolve_files(repo, ["sub/*.py"])
    assert result.files == []
    assert _blocked_keys(result) == ["files:unreadable:0"]
    assert "files:empty" not in _blocked_keys(result)


# ---- 第4项：scope 边界与一致性补充 ----

def _keys(items):
    return [i.key for i in items]


def _tools_repo(make_repo):
    return make_repo(
        {"tools/a.py": "a", "tools/sub/a.py": "a", "tools/sub/deep/b.py": "b"}
    )


@need_symlink
@pytest.mark.parametrize(
    "pattern",
    ["tools/*.py", "tools/**", "tools/**/*.py", "tools/a.py", "**/a.py"],
)
def test_t4_matches_any_agrees_with_resolve_files(make_repo, pattern):
    repo = _tools_repo(make_repo)
    (repo / "tools" / "ln.py").symlink_to(repo / "tools" / "a.py")
    real = ["tools/a.py", "tools/ln.py", "tools/sub/a.py", "tools/sub/deep/b.py"]
    files = scope.resolve_files(repo, [pattern]).files
    for p in real:
        assert scope.matches_any(p, [pattern]) == (p in files), (pattern, p)
    if pattern == "tools/*.py":
        assert "tools/sub/a.py" not in files


def test_t4_dir_pattern_literal_vs_expanded(make_repo):
    repo = _tools_repo(make_repo)
    assert scope.normalize_pattern("tools/") == "tools/**"
    assert scope.matches_any("tools/a.py", ["tools/"])
    assert scope.matches_any("tools/sub/a.py", ["tools/"])
    assert not scope.matches_any("tools", ["tools/"])
    r = scope.resolve_files(repo, ["tools/"])
    assert r.files == []
    assert "files:empty" in _keys(r.blocked)
    assert "file:tools" in _keys(r.notes)
    r2 = scope.resolve_files(repo, ["tools/**"])
    assert r2.files == ["tools/a.py", "tools/sub/a.py", "tools/sub/deep/b.py"]


@need_symlink
def test_t4_double_star_symlink_loop_sorted_dedup(make_repo):
    repo = _tools_repo(make_repo)
    (repo / "tools" / "loop").symlink_to(repo / "tools", target_is_directory=True)
    r = scope.resolve_files(repo, ["tools/**"])
    assert r.files == sorted(set(r.files))
    assert "tools/a.py" in r.files


@need_symlink
def test_t4_hook_swap_during_glob_enumeration(make_repo, tmp_path, monkeypatch):
    repo = _tools_repo(make_repo)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "evil.py").write_text("S", encoding="utf-8")
    calls = []

    def hook(rel):
        if calls:
            return
        calls.append(rel)
        (repo / "tools").rename(repo / "tools_moved")
        (repo / "tools").symlink_to(outside, target_is_directory=True)

    monkeypatch.setattr(scope, "_after_check_hook", hook)
    r = scope.resolve_files(repo, ["tools/*.py"])
    assert "files:escape:0" in _keys(r.blocked)
    assert not any("evil" in f for f in r.files)
    (repo / "tools").unlink()
    (repo / "tools_moved").rename(repo / "tools")
    calls.clear()
    with pytest.raises(ValueError):
        scope.list_dir(repo, "tools")


def test_t4_chmod000_dir_unreadable_no_empty(make_repo):
    repo = make_repo({"locked/a.py": "x"})
    if os.geteuid() == 0:
        pytest.skip("root")
    d = repo / "locked"
    d.chmod(0o000)
    try:
        if os.access(d, os.R_OK):
            pytest.skip("chmod ineffective")
        r = scope.resolve_files(repo, ["locked/*.py"])
    finally:
        d.chmod(0o755)
    assert "files:unreadable:0" in _keys(r.blocked)
    assert "files:empty" not in _keys(r.blocked)


def test_t4_no_dir_fd_support_unreadable(make_repo, monkeypatch):
    repo = _tools_repo(make_repo)
    monkeypatch.setattr(os, "supports_dir_fd", set())
    r = scope.resolve_files(repo, ["tools/*.py"])
    assert "files:unreadable:0" in _keys(r.blocked)


@need_symlink
def test_t4_no_absolute_path_and_deterministic(make_repo, tmp_path):
    repo = _tools_repo(make_repo)
    outside = tmp_path / "out"
    outside.mkdir()
    (repo / "esc").symlink_to(outside, target_is_directory=True)
    pats = ["esc/x.py", "../x.py", "missing.py", "tools/nomatch*.py", "esc/*.py"]
    r1 = scope.resolve_files(repo, pats)
    r2 = scope.resolve_files(repo, pats)
    assert r1 == r2
    assert r1.blocked and r1.notes
    for item in r1.blocked + r1.notes:
        text = item.key + item.reason
        assert str(repo) not in text
        assert str(tmp_path) not in text


def test_t4_duplicates_collapse(make_repo):
    repo = make_repo({"a.py": "a", "x/b.py": "b"})
    r = scope.resolve_files(repo, ["a.py", "./a.py", "x/../a.py"])
    assert r.files == ["a.py"]
    r = scope.resolve_files(repo, ["*.py", "a.py", "a*.py"])
    assert r.files == ["a.py"]
    r = scope.resolve_files(repo, ["new.py", "./new.py", "x/../new.py"])
    assert r.files == ["new.py"]
    assert _keys(r.notes) == ["file:new.py"]


def test_t4_all_directories_or_nomatch(make_repo):
    repo = _tools_repo(make_repo)
    r = scope.resolve_files(repo, ["tools/nomatch*.py"])
    assert "files:empty" in _keys(r.blocked)
    assert "file:tools/nomatch*.py" in _keys(r.notes)
    r = scope.resolve_files(repo, ["tools"])
    assert "files:empty" in _keys(r.blocked)
    assert "file:tools" in _keys(r.notes)


def test_t4_file_as_glob_prefix_is_no_match(make_repo):
    repo = make_repo({"a.py": "a"})
    r = scope.resolve_files(repo, ["a.py/*.py"])
    assert r.files == []
    keys = _keys(r.blocked)
    assert "files:empty" in keys
    assert not any(k.startswith("files:escape") for k in keys)
    assert "file:a.py/*.py" in _keys(r.notes)


@need_symlink
def test_t4_inside_symlink_dir_uses_realpath(make_repo):
    repo = make_repo({"real/x.py": "x"})
    (repo / "tools").mkdir()
    (repo / "tools" / "ln_dir").symlink_to(repo / "real", target_is_directory=True)
    r = scope.resolve_files(repo, ["tools/ln_dir/x.py"])
    # 约定(3)：规范路径与原路径 realpath 相同时用规范路径
    assert r.files == ["tools/ln_dir/x.py"]
    assert not any(k.startswith("files:escape") for k in _keys(r.blocked))



def test_resolve_files_empty_patterns_reason_matches_convention(make_repo):
    repo = make_repo({"a.py": "x"})
    result = scope.resolve_files(repo, [])
    assert result.blocked[0].key == "files"
    assert result.blocked[0].reason == "files 为空，没有允许修改的文件"


def test_resolve_files_new_literal_path_reason_matches_convention(make_repo):
    repo = make_repo({"tools/a.py": "x"})
    result = scope.resolve_files(repo, ["new/x.py"])
    assert result.notes[0].key == "file:new/x.py"
    assert result.notes[0].reason == "文件不存在（可能是要新建的文件）"


def test_resolve_files_unmatched_glob_reason_matches_convention(make_repo):
    repo = make_repo({"tools/a.py": "x"})
    result = scope.resolve_files(repo, ["tools/*.md"])
    assert result.notes[0].key == "file:tools/*.md"
    assert result.notes[0].reason == "没有匹配到任何已有文件（可能是要新建的文件）"


def test_resolve_files_literal_dir_reason_matches_convention(make_repo):
    repo = make_repo({"tools/a.py": "x"})
    result = scope.resolve_files(repo, ["tools/"])
    assert result.notes[0].key == "file:tools"
    assert result.notes[0].reason == "不是普通文件"
    assert result.blocked[0].key == "files:empty"
    assert result.blocked[0].reason == "展开后没有可用的文件路径"


@need_symlink
def test_resolve_files_realpath_fallback_through_symlink_dotdot(make_repo):
    repo = make_repo({"real/sub/keep.py": "x", "real/y.py": "y"})
    (repo / "ln_dir").symlink_to(repo / "real" / "sub", target_is_directory=True)
    result = scope.resolve_files(repo, ["ln_dir/../y.py"])
    assert result.files == ["real/y.py"]
    assert not any(key.startswith("files:escape") for key in _blocked_keys(result))
