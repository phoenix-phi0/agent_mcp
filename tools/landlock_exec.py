"""用 Landlock 限制一个命令的写入范围，再 exec 它。

用法（命令行）：
    python -I tools/landlock_exec.py --rw DIR [--rw DIR ...] [--rw-file FILE ...] -- 命令 参数...
    python -I tools/landlock_exec.py --probe        # 只打印 ABI 版本

规则：
- 只管写类权限（写文件、截断、新建/删除/改名目录项、建设备/管道/套接字/软链），
  读和执行不管。
- --rw 给目录：目录树里可写；--rw-file 给单个文件：只能就地写和截断，不能删、不能改名。
- 默认额外放行 /dev/null（只写和截断）。
- 限制会被所有子进程继承，装上以后撤不掉（no_new_privs + landlock_restrict_self）。

失败一律不启动命令（fail-closed）：
- 内核没有 Landlock、ABI < 3、规则装不上、放行路径不存在或落在黑名单上
  → 退出码 126，stderr 第一行是 ``LANDLOCK_INIT_FAILED:原因``。
- 命令本身找不到 → 退出码 127，stderr ``LANDLOCK_EXEC_FAILED:原因``（规则已装好，不是沙箱问题）。

黑名单：放行路径解析后等于或是这些路径的祖先就拒绝——/、真实 $HOME（按 uid 查
passwd，不信环境变量）、真实 $HOME/.gemini。

这个文件只用标准库，供 ``python -I`` 直接运行，不 import 项目里的模块。
"""
from __future__ import annotations

import ctypes
import os
import platform
import pwd
import sys

INIT_FAILED = "LANDLOCK_INIT_FAILED"
EXEC_FAILED = "LANDLOCK_EXEC_FAILED"
INIT_EXIT = 126
EXEC_EXIT = 127
MIN_ABI = 3

# x86_64 / aarch64 的系统调用号相同（landlock 是 444-446，按通用表分配）
SYS_CREATE_RULESET = 444
SYS_ADD_RULE = 445
SYS_RESTRICT_SELF = 446
PR_SET_NO_NEW_PRIVS = 38

CREATE_RULESET_VERSION = 1 << 0
RULE_PATH_BENEATH = 1

# fs 访问权限位
EXECUTE = 1 << 0
WRITE_FILE = 1 << 1
READ_FILE = 1 << 2
READ_DIR = 1 << 3
REMOVE_DIR = 1 << 4
REMOVE_FILE = 1 << 5
MAKE_CHAR = 1 << 6
MAKE_DIR = 1 << 7
MAKE_REG = 1 << 8
MAKE_SOCK = 1 << 9
MAKE_FIFO = 1 << 10
MAKE_BLOCK = 1 << 11
MAKE_SYM = 1 << 12
REFER = 1 << 13      # ABI 2
TRUNCATE = 1 << 14   # ABI 3

# 写类权限：只管这些，读和执行不管
WRITE_ACCESS = (WRITE_FILE | REMOVE_DIR | REMOVE_FILE | MAKE_CHAR | MAKE_DIR
                | MAKE_REG | MAKE_SOCK | MAKE_FIFO | MAKE_BLOCK | MAKE_SYM
                | REFER | TRUNCATE)
# 非目录只能授予文件类权限
FILE_WRITE_ACCESS = WRITE_FILE | TRUNCATE

DEFAULT_RW_FILES = ("/dev/null",)

O_PATH = getattr(os, "O_PATH", 0o10000000)


class RulesetAttr(ctypes.Structure):
    # 只填第一个字段；内核按传入的 size 读（可扩展结构）
    _fields_ = [("handled_access_fs", ctypes.c_uint64)]


class PathBeneathAttr(ctypes.Structure):
    _layout_ = "ms"  # 新版 Python 要求 _pack_ 配显式布局；老版本忽略这个属性
    _pack_ = 1  # 内核里是 __attribute__((packed))，12 字节
    _fields_ = [("allowed_access", ctypes.c_uint64),
                ("parent_fd", ctypes.c_int32)]


class InitError(Exception):
    pass


def _libc():
    libc = ctypes.CDLL(None, use_errno=True)
    libc.syscall.restype = ctypes.c_long
    return libc


def _err(what: str) -> InitError:
    e = ctypes.get_errno()
    return InitError(f"{what}: errno={e} {os.strerror(e)}")


def abi_version(libc=None) -> int:
    """当场探测 Landlock ABI；不支持返回 <=0。"""
    if platform.system() != "Linux":
        return 0
    libc = libc or _libc()
    v = libc.syscall(SYS_CREATE_RULESET, None, ctypes.c_size_t(0),
                     ctypes.c_uint32(CREATE_RULESET_VERSION))
    return int(v)


def real_home() -> str:
    return os.path.realpath(pwd.getpwuid(os.getuid()).pw_dir)


def blacklist() -> list[str]:
    home = real_home()
    return ["/", home, os.path.join(home, ".gemini")]


def _is_under(child: str, parent: str) -> bool:
    if parent == "/":
        return True
    return child == parent or child.startswith(parent.rstrip("/") + "/")


def check_path(path: str, *, want_dir: bool) -> str:
    """解析放行路径并校验；返回 realpath。不合格抛 InitError。"""
    if not path or not os.path.isabs(path):
        raise InitError(f"放行路径必须是绝对路径: {path!r}")
    real = os.path.realpath(path)
    if not os.path.exists(real):
        raise InitError(f"放行路径不存在: {path}")
    is_dir = os.path.isdir(real)
    if want_dir and not is_dir:
        raise InitError(f"--rw 要给目录: {path}")
    if not want_dir and is_dir:
        raise InitError(f"--rw-file 要给文件: {path}")
    for bad in blacklist():
        # 放行路径等于黑名单项，或是它的祖先（会把黑名单项包进可写树）
        if _is_under(bad, real):
            raise InitError(f"放行路径落在黑名单上: {path} -> {real}（包含 {bad}）")
    return real


def install(rw_dirs, rw_files, libc=None) -> int:
    """装规则并 restrict_self。返回 ABI。失败抛 InitError，不会半装。"""
    libc = libc or _libc()
    abi = abi_version(libc)
    if abi <= 0:
        raise InitError("内核不支持 Landlock 或未启用")
    if abi < MIN_ABI:
        raise InitError(f"Landlock ABI={abi} < {MIN_ABI}（管不住截断）")
    dirs = [check_path(p, want_dir=True) for p in rw_dirs]
    files = [check_path(p, want_dir=False) for p in rw_files]

    attr = RulesetAttr(WRITE_ACCESS)
    rfd = libc.syscall(SYS_CREATE_RULESET, ctypes.byref(attr),
                       ctypes.c_size_t(ctypes.sizeof(attr)), ctypes.c_uint32(0))
    if rfd < 0:
        raise _err("landlock_create_ruleset")
    try:
        for path, access in [(d, WRITE_ACCESS) for d in dirs] + \
                            [(f, FILE_WRITE_ACCESS) for f in files]:
            fd = os.open(path, O_PATH | os.O_CLOEXEC)
            try:
                rule = PathBeneathAttr(access, fd)
                r = libc.syscall(SYS_ADD_RULE, ctypes.c_int(rfd),
                                 ctypes.c_int(RULE_PATH_BENEATH),
                                 ctypes.byref(rule), ctypes.c_uint32(0))
                if r != 0:
                    raise _err(f"landlock_add_rule({path})")
            finally:
                os.close(fd)
        if libc.prctl(PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0) != 0:
            raise _err("prctl(NO_NEW_PRIVS)")
        if libc.syscall(SYS_RESTRICT_SELF, ctypes.c_int(rfd), ctypes.c_uint32(0)) != 0:
            raise _err("landlock_restrict_self")
    finally:
        os.close(rfd)
    return abi


def wrap(argv, rw_dirs=(), rw_files=(), *, python=None, default_files=True) -> list[str]:
    """返回用本包装器启动 argv 的命令行（调用方直接交给 Popen）。"""
    cmd = [python or sys.executable, "-I", os.path.abspath(__file__)]
    for d in rw_dirs:
        cmd += ["--rw", str(d)]
    for f in rw_files:
        cmd += ["--rw-file", str(f)]
    if not default_files:
        cmd.append("--no-default-files")
    return cmd + ["--"] + [str(a) for a in argv]


def is_init_failure(returncode, stderr: str) -> bool:
    """调用方据此区分「沙箱没装上」和「命令/模型失败」。"""
    if returncode != INIT_EXIT:
        return False
    first = (stderr or "").lstrip().splitlines()[:1]
    return bool(first) and first[0].startswith(INIT_FAILED + ":")


def _parse(args):
    rw_dirs, rw_files, probe, defaults = [], [], False, True
    i = 0
    while i < len(args):
        a = args[i]
        if a == "--":
            return rw_dirs, rw_files, probe, defaults, args[i + 1:]
        if a in ("--rw", "--rw-file"):
            if i + 1 >= len(args):
                raise InitError(f"{a} 缺参数")
            (rw_dirs if a == "--rw" else rw_files).append(args[i + 1])
            i += 2
            continue
        if a == "--probe":
            probe = True
        elif a == "--no-default-files":
            defaults = False
        else:
            raise InitError(f"不认识的参数: {a}")
        i += 1
    return rw_dirs, rw_files, probe, defaults, []


def main(args=None) -> int:
    args = sys.argv[1:] if args is None else args
    try:
        rw_dirs, rw_files, probe, defaults, cmd = _parse(args)
        if probe:
            print(f"ABI={abi_version()}")
            return 0
        if not cmd:
            raise InitError("缺少要运行的命令（写在 -- 后面）")
        if defaults:
            rw_files = [f for f in DEFAULT_RW_FILES if os.path.exists(f)] + rw_files
        install(rw_dirs, rw_files)
    except InitError as e:
        sys.stderr.write(f"{INIT_FAILED}:{e}\n")
        sys.stderr.flush()
        return INIT_EXIT
    except Exception as e:  # 任何意外都不能放行命令
        sys.stderr.write(f"{INIT_FAILED}:{type(e).__name__}: {e}\n")
        sys.stderr.flush()
        return INIT_EXIT
    try:
        os.execvp(cmd[0], cmd)
    except OSError as e:
        sys.stderr.write(f"{EXEC_FAILED}:{cmd[0]}: {e}\n")
        sys.stderr.flush()
        return EXEC_EXIT
    return EXEC_EXIT  # 不会到这


if __name__ == "__main__":
    sys.exit(main())
