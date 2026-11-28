from __future__ import annotations

import errno
import fnmatch
import os
import posixpath
import stat
from dataclasses import dataclass, field
from typing import Sequence
from task_prompt.models import MissingItem, ToolError

# 测试钩子：read_text_raw 和 list_dir 在检查通过、打开之前调用
# hook(相对 realpath(root) 的 posix 路径)，测试用它在检查与打开之间
# 把文件或目录换成符号链接；默认 None，生产代码不设置。
# 注解是延迟求值的（文件顶部 from __future__ import annotations），
# Callable / Path / MissingItem 只出现在注解里，运行时不导入 pathlib
# 和 task_prompt.models；本模块运行时只用 os、errno、stat、posixpath、
# fnmatch、dataclasses，typing.Sequence 只用于注解。
_after_check_hook: Callable[[str], None] | None = None


@dataclass
class ScopeResult:
    """--files 展开的结果：接受的路径、其中已存在的普通文件、提示。"""

    files: list[str] = field(default_factory=list)
    existing: list[str] = field(default_factory=list)
    notes: list[MissingItem] = field(default_factory=list)
    blocked: list[MissingItem] = field(default_factory=list)


def is_inside_root(root: Path, path: Path) -> bool:
    """root 和 path 都取 realpath（不要求存在），判断 path 是否等于
    root 或在 root 下。"""
    real_root = os.path.realpath(root)
    real_path = os.path.realpath(path)
    try:
        common = os.path.commonpath([real_root, real_path])
    except ValueError:
        return False
    return common == real_root


def _require_safe_platform() -> None:
    """安全读取/列目录要求平台支持 dir_fd、O_NOFOLLOW/O_DIRECTORY 和
    fd 版 listdir；不支持时抛 OSError，绝不退化为按路径名打开。"""
    if os.open not in os.supports_dir_fd:
        raise OSError("platform does not support dir_fd")
    if not hasattr(os, "O_NOFOLLOW") or not hasattr(os, "O_DIRECTORY"):
        raise OSError("platform does not support O_NOFOLLOW/O_DIRECTORY")
    if os.listdir not in os.supports_fd:
        raise OSError("platform does not support listdir(fd)")


def _real_relpath(root: Path, target: str) -> str:
    """target（已是 realpath 的绝对路径）相对 realpath(root) 的 posix
    路径；target 就是 root 自己时返回 ''。"""
    real_root = os.path.realpath(root)
    rel = posixpath.relpath(target, real_root)
    if rel == ".":
        return ""
    return rel


def _open_from_root(root_real: str, rel_posix: str, last_is_dir: bool) -> int:
    """从已验证的 root 目录描述符出发，逐段 os.open 到 rel_posix。

    中间段一律 O_NOFOLLOW|O_DIRECTORY；最后一段按 last_is_dir 决定
    是否加 O_DIRECTORY。检查后路径被换成符号链接时 open 会报 ELOOP，
    经过非目录段会报 ENOTDIR，两者都按检查后被改动处理，抛 ValueError。
    返回最终文件描述符（调用方负责关闭）；中途失败时已打开的描述符
    在这里关掉。
    """
    segments = [seg for seg in rel_posix.split("/") if seg not in ("", ".")]
    fd = os.open(root_real, os.O_RDONLY | os.O_DIRECTORY)
    try:
        for index, seg in enumerate(segments):
            last = index == len(segments) - 1
            flags = os.O_RDONLY | os.O_NOFOLLOW
            if not last or last_is_dir:
                flags |= os.O_DIRECTORY
            try:
                next_fd = os.open(seg, flags, dir_fd=fd)
            except OSError as exc:
                if exc.errno in (errno.ELOOP, errno.ENOTDIR):
                    raise ValueError(
                        "path changed after check: %s" % seg
                    ) from exc
                raise
            os.close(fd)
            fd = next_fd
        return fd
    except BaseException:
        os.close(fd)
        raise


def _checked_relpath(root: Path, rel: str) -> tuple[str, str]:
    """平台检查 + realpath 越界检查，返回 (realpath(root), 相对路径)。

    相对路径是 realpath(root/rel) 相对 realpath(root) 的 posix 路径，
    即解析后的真实路径（仓库内符号链接按解析后的位置走）。"""
    _require_safe_platform()
    real_root = os.path.realpath(root)
    target = os.path.realpath(posixpath.join(real_root, rel))
    if not is_inside_root(real_root, target):
        raise ValueError("path escapes root: %s" % rel)
    return real_root, _real_relpath(real_root, target)


def _call_hook(rel_posix: str) -> None:
    """按当前模块全局值读 _after_check_hook 并调用（便于 monkeypatch）。"""
    hook = _after_check_hook
    if hook is not None:
        hook(rel_posix)


def list_dir(root: Path, rel: str) -> list[str]:
    """返回 root 下目录 rel（'' 表示 root 自己）的条目名，sorted 升序。

    realpath(root/rel) 越出 root 抛 ValueError；检查通过后调 hook；
    再用 realpath(root) 的目录描述符逐段打开，遇到检查后被换成的
    符号链接抛 ValueError；其他失败（不是目录、无权限、平台不支持）
    抛 OSError。描述符一定关闭。
    """
    real_root, rel_posix = _checked_relpath(root, rel)
    _call_hook(rel_posix)
    fd = _open_from_root(real_root, rel_posix, last_is_dir=True)
    try:
        return sorted(os.listdir(fd))
    finally:
        os.close(fd)


def read_text_raw(root: Path, rel: str) -> str:
    """按 UTF-8 严格解码读 root/rel，不转换换行，也不去掉 BOM。

    边界保证与 list_dir 相同：平台不支持时 OSError；realpath 越界
    ValueError；检查通过后调 hook；逐段 openat 打开，中间段
    O_NOFOLLOW|O_DIRECTORY、最后一段 O_NOFOLLOW，检查后被换链抛
    ValueError；最终描述符必须是普通文件否则 OSError；内容按字节
    读完再 decode（严格，UnicodeDecodeError 上抛）。仓库内指向仓库内
    文件的符号链接按解析后的真实路径打开，所以仍可读。
    """
    real_root, rel_posix = _checked_relpath(root, rel)
    _call_hook(rel_posix)
    fd = _open_from_root(real_root, rel_posix, last_is_dir=False)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise OSError("not a regular file: %s" % rel_posix)
        chunks: list[bytes] = []
        while True:
            chunk = os.read(fd, 65536)
            if not chunk:
                break
            chunks.append(chunk)
        return b"".join(chunks).decode("utf-8")
    finally:
        os.close(fd)


def read_text_normalized(root: Path, rel: str) -> str:
    """按 read_text_raw 的边界保证读取，再把 \\r\\n 和 \\r 统一成 \\n。"""
    return read_text_raw(root, rel).replace("\r\n", "\n").replace("\r", "\n")


_GLOB_CHARS = ("*", "?", "[")


def normalize_pattern(pattern: str) -> str:
    """路径模式归一化，不碰文件系统，不折叠 '..'。

    按 '/' 切段，丢弃空段和 '.'，其余段原样用 '/' 连接；原串以 '/' 结尾
    且至少有一段时末尾追加 '/**'（目录模式）；没有任何段返回空串。
    """
    segments = [seg for seg in pattern.split("/") if seg not in ("", ".")]
    if not segments:
        return ""
    normalized = "/".join(segments)
    if pattern.endswith("/"):
        normalized += "/**"
    return normalized


def _segment_matches(pat_seg: str, path_seg: str) -> bool:
    """单段匹配：含通配字符时用 fnmatchcase（段内本无 '/'，不会跨段），
    否则做段相等比较。"""
    if any(ch in pat_seg for ch in _GLOB_CHARS):
        return fnmatch.fnmatchcase(path_seg, pat_seg)
    return pat_seg == path_seg


def _pattern_matches(pat: list[str], segs: list[str]) -> bool:
    """pat 的全部段能否恰好匹配 segs 的全部段。

    DP：dp[i][j] 表示 pat[i:] 能恰好匹配 segs[j:]。'**' 作为最后一段时
    匹配一段或多段；否则匹配零段或多段。after 是 dp[i+1]，cur 是 dp[i]。
    """
    m = len(segs)
    after = [j == m for j in range(m + 1)]  # dp[n]：只有吃完全部路径段才成立
    for i in range(len(pat) - 1, -1, -1):
        seg = pat[i]
        last = i == len(pat) - 1
        cur = [False] * (m + 1)
        for j in range(m, -1, -1):
            if seg == "**":
                if last:
                    cur[j] = j < m
                else:
                    cur[j] = after[j] or (j < m and cur[j + 1])
            else:
                cur[j] = (
                    j < m and _segment_matches(seg, segs[j]) and after[j + 1]
                )
        after = cur
    return after[0]


def matches_any(path: str, patterns: Sequence[str]) -> bool:
    """path 是 posix 相对规范路径；任一 pattern 归一化后能恰好匹配 path 的
    全部段则返回 True。归一化为空串的 pattern 不匹配任何路径。字面段只做
    相等比较，不要求路径存在。"""
    segs = [seg for seg in path.split("/") if seg not in ("", ".")]
    for pattern in patterns:
        normalized = normalize_pattern(pattern)
        if not normalized:
            continue
        if _pattern_matches(normalized.split("/"), segs):
            return True
    return False



def _split_pattern_segments(pattern: str) -> list[str]:
    """按 '/' 切段，丢弃空段和 '.'，不折叠 '..'。"""
    return [seg for seg in pattern.split("/") if seg not in ("", ".")]


def _is_glob_segment(segment: str) -> bool:
    return any(ch in segment for ch in _GLOB_CHARS)


def _prefix_escapes(real_root: str, segments: list[str]) -> bool:
    """逐段累计前缀取 realpath，任一步越出 root 即 True。"""
    for end in range(1, len(segments) + 1):
        joined = "/".join(segments[:end])
        if not is_inside_root(real_root, os.path.join(real_root, joined)):
            return True
    return False


def _canonical_rel(real_root: str, logical_segments: list[str]) -> str:
    """规范相对路径：normpath 后若 realpath 与原路径 realpath 相同就用
    规范路径，否则用 realpath 相对 root 的路径。"""
    joined = "/".join(logical_segments)
    normalized = posixpath.normpath(joined) if joined else ""
    if normalized == ".":
        normalized = ""
    real_original = os.path.realpath(os.path.join(real_root, joined)) if joined else real_root
    real_normalized = (
        os.path.realpath(os.path.join(real_root, normalized)) if normalized else real_root
    )
    if real_original == real_normalized:
        return normalized
    return _real_relpath(real_root, real_original)


def _try_list_dir(root, real_rel: str):
    """调用 list_dir，返回 (entries, kind)：kind 为 None 表示成功，
    'escape' 是 ValueError，'nomatch' 是目录不存在/不是目录，
    'unreadable' 是其他 OSError。

    架构师裁决（contract_notes scope）：每次调用 list_dir 前，先对已通过
    realpath 校验的目标目录做 os.path.isdir 预判。不存在或不是目录（含普通
    文件）时当作该路径无匹配，不调用 list_dir，不记 escape 和 unreadable。
    只有 isdir 为真之后 list_dir 才抛 ValueError（检查后被换链），才记 escape。
    """
    real_root = os.path.realpath(root)
    real_target = (
        os.path.realpath(os.path.join(real_root, real_rel)) if real_rel else real_root
    )
    if not os.path.isdir(real_target):
        return None, "nomatch"
    try:
        return list_dir(root, real_rel), None
    except ValueError:
        return None, "escape"
    except (FileNotFoundError, NotADirectoryError):
        return None, "nomatch"
    except OSError:
        return None, "unreadable"


def resolve_files(root, patterns: Sequence[str]) -> ScopeResult:
    """把 --files 的路径或通配展开成相对 root 的规范路径。

    先整体校验 patterns（非 str、空白、含 NUL 抛 FILES_INVALID），再逐项
    处理：绝对路径和逐段 realpath 越界记 files:escape:i；含通配的段自己
    按段展开（只用 list_dir，不用 Path.glob/os.walk）；字面路径按已存在
    普通文件 / 不存在 / 目录分别处理；最后去重升序、notes/blocked 按
    key 升序同 key 只留一条。"""
    for item in patterns:
        if not isinstance(item, str) or not item.strip() or "\x00" in item:
            raise ToolError("FILES_INVALID", "patterns 含非法项")
    files_set: set[str] = set()
    existing_set: set[str] = set()
    notes_by_key: dict[str, MissingItem] = {}
    blocked_by_key: dict[str, MissingItem] = {}

    def add_note(key: str, reason: str) -> None:
        if key not in notes_by_key:
            notes_by_key[key] = MissingItem(key, reason, False)

    def add_blocked(key: str, reason: str) -> None:
        if key not in blocked_by_key:
            blocked_by_key[key] = MissingItem(key, reason, True)

    def finish() -> ScopeResult:
        return ScopeResult(
            files=sorted(files_set),
            existing=sorted(existing_set),
            notes=[notes_by_key[key] for key in sorted(notes_by_key)],
            blocked=[blocked_by_key[key] for key in sorted(blocked_by_key)],
        )

    if not patterns:
        add_blocked("files", "files 为空，没有允许修改的文件")
        return finish()

    real_root = os.path.realpath(root)

    for index, pattern in enumerate(patterns):
        escape_key = "files:escape:%d" % index
        unreadable_key = "files:unreadable:%d" % index

        def mark_escape() -> None:
            add_blocked(escape_key, "第 %d 项路径越出 root" % index)

        def mark_unreadable() -> None:
            if escape_key not in blocked_by_key:
                add_blocked(unreadable_key, "第 %d 项展开时目录无法读取" % index)

        if pattern.startswith("/"):
            mark_escape()
            continue
        segments = _split_pattern_segments(pattern)
        if not segments:
            add_note("file:%s" % pattern, "没有匹配到任何已有文件（可能是要新建的文件）")
            continue
        first_glob = None
        for pos, seg in enumerate(segments):
            if _is_glob_segment(seg):
                first_glob = pos
                break
        if first_glob is None:
            # 字面路径：逐段校验，任一步越界即 blocked。
            if _prefix_escapes(real_root, segments):
                mark_escape()
                continue
            rel = _canonical_rel(real_root, segments)
            real_target = os.path.realpath(os.path.join(real_root, "/".join(segments)))
            if os.path.isfile(real_target):
                files_set.add(rel)
                existing_set.add(rel)
            elif os.path.isdir(real_target):
                add_note("file:%s" % rel, "不是普通文件")
            else:
                files_set.add(rel)
                add_note("file:%s" % rel, "文件不存在（可能是要新建的文件）")
            continue
        # 通配项：固定前缀逐级校验（前缀不存在按无匹配处理）。
        fixed = segments[:first_glob]
        if _prefix_escapes(real_root, fixed):
            mark_escape()
            continue
        state = {"escape": False, "unreadable": False, "matched": False, "abort": False}
        if fixed:
            fixed_real = os.path.realpath(os.path.join(real_root, "/".join(fixed)))
            fixed_real_rel = _real_relpath(real_root, fixed_real)
            visited = {real_root, fixed_real}
        else:
            fixed_real_rel = ""
            visited = {real_root}

        def add_matched(logical: list[str]) -> None:
            rel = _canonical_rel(real_root, logical)
            files_set.add(rel)
            existing_set.add(rel)
            state["matched"] = True

        def list_or_flag(real_rel: str):
            entries, kind = _try_list_dir(root, real_rel)
            if kind == "escape":
                mark_escape()
                state["escape"] = True
                state["abort"] = True
            elif kind == "unreadable":
                mark_unreadable()
                state["unreadable"] = True
                state["abort"] = True
            return entries, kind

        def collect_all(logical: list[str], real_rel: str, seen: set[str]) -> None:
            """'**' 为最后一段：收集该目录下任意深度的普通文件。"""
            if state["abort"]:
                return
            entries, kind = list_or_flag(real_rel)
            if kind is not None:
                return
            for entry in entries:
                candidate = logical + [entry]
                real_candidate = os.path.realpath(
                    os.path.join(real_root, "/".join(candidate))
                )
                if not is_inside_root(real_root, real_candidate):
                    mark_escape()
                    state["escape"] = True
                    continue
                if os.path.isfile(real_candidate):
                    add_matched(candidate)
                elif os.path.isdir(real_candidate):
                    if real_candidate in seen:
                        continue
                    collect_all(
                        candidate,
                        _real_relpath(real_root, real_candidate),
                        seen | {real_candidate},
                    )
                    if state["abort"]:
                        return

        def expand(pos: int, logical: list[str], real_rel: str, seen: set[str]) -> None:
            """从 pattern 第 pos 段起展开，logical 是当前目录的逻辑路径，
            real_rel 是它的真实路径相对 real_root。"""
            if state["abort"] or pos >= len(segments):
                return
            seg = segments[pos]
            last = pos == len(segments) - 1
            if seg == "**":
                if last:
                    collect_all(logical, real_rel, seen)
                    return
                # '**' 匹配零层目录。
                expand(pos + 1, logical, real_rel, seen)
                if state["abort"]:
                    return
                # '**' 匹配一层或多层目录。
                entries, kind = list_or_flag(real_rel)
                if kind is not None:
                    return
                for entry in entries:
                    candidate = logical + [entry]
                    real_candidate = os.path.realpath(
                        os.path.join(real_root, "/".join(candidate))
                    )
                    if not is_inside_root(real_root, real_candidate):
                        mark_escape()
                        state["escape"] = True
                        continue
                    if not os.path.isdir(real_candidate):
                        continue
                    if real_candidate in seen:
                        continue
                    expand(
                        pos,
                        candidate,
                        _real_relpath(real_root, real_candidate),
                        seen | {real_candidate},
                    )
                    if state["abort"]:
                        return
                return
            if _is_glob_segment(seg):
                entries, kind = list_or_flag(real_rel)
                if kind is not None:
                    return
                for entry in entries:
                    if not _segment_matches(seg, entry):
                        continue
                    candidate = logical + [entry]
                    real_candidate = os.path.realpath(
                        os.path.join(real_root, "/".join(candidate))
                    )
                    if not is_inside_root(real_root, real_candidate):
                        mark_escape()
                        state["escape"] = True
                        continue
                    if last:
                        if os.path.isfile(real_candidate):
                            add_matched(candidate)
                    elif os.path.isdir(real_candidate):
                        expand(
                            pos + 1,
                            candidate,
                            _real_relpath(real_root, real_candidate),
                            seen,
                        )
                        if state["abort"]:
                            return
                return
            # 通配之后的字面段：继续逐级校验。
            candidate = logical + [seg]
            real_candidate = os.path.realpath(
                os.path.join(real_root, "/".join(candidate))
            )
            if not is_inside_root(real_root, real_candidate):
                mark_escape()
                state["escape"] = True
                return
            if last:
                if os.path.isfile(real_candidate):
                    add_matched(candidate)
            elif os.path.isdir(real_candidate):
                expand(
                    pos + 1,
                    candidate,
                    _real_relpath(real_root, real_candidate),
                    seen,
                )

        expand(first_glob, list(fixed), fixed_real_rel, visited)
        if not state["matched"] and not state["escape"] and not state["unreadable"]:
            add_note(
                "file:%s" % pattern,
                "没有匹配到任何已有文件（可能是要新建的文件）",
            )

    if patterns and not files_set:
        has_escape_or_unreadable = any(
            key.startswith("files:escape:") or key.startswith("files:unreadable:")
            for key in blocked_by_key
        )
        if not has_escape_or_unreadable:
            add_blocked("files:empty", "展开后没有可用的文件路径")
    return finish()
