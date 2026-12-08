"""agy（Antigravity CLI）的写沙箱：假 HOME 槽位池 + Landlock 包装（tools/landlock_exec.py）+ 事后审计。

设计见 workflow_demo/runs/20261208-154735-meeting_workflow.json 的结论，第 0 步实测见
data/tmp/agb/step0/results.json。要点：

- 只换 HOME：agy 的全部状态落在 假HOME/.gemini/ 下。可写的「状态根」只有两项：
  假HOME/.gemini/antigravity-cli、假HOME/.gemini/config。
- 状态根里四个只读软链指向原件（真实 HOME/.gemini/antigravity-cli/ 下）：antigravity-oauth-token、
  installation_id、builtin、jetski_state.pbtxt。令牌不拷贝；agy 每次启动都想原地写令牌，被 Landlock 拒掉不影响运行。
- 槽位池：状态父目录（真实 HOME/.cache/agy_sandbox，0700）下 slot-0..slot-(N-1)，每个槽位是一个长期复用的
  假 HOME（新的假 HOME 第一次跑会在服务端建 default project，不能每次新建）。独立任务 flock 非阻塞拿第一个
  空闲槽位；续会话回到记在 index.json 里的原槽位。
- 各模式的可写范围见 build()；初始化失败（含 Landlock 装不上）一律 SandboxInitError，不重试、不降级。
- audit：任务前后比对原件哈希 + mtime、cwd 祖先目录、.git 指针；只报路径名，不读出任何文件内容。

环境变量（主要给测试用）：
  AGY_SANDBOX_DIR    状态父目录（默认 真实HOME/.cache/agy_sandbox）
  AGY_SANDBOX_SLOTS  槽位数（默认 4）
  AGY_SANDBOX_ORIG   原件所在的 .gemini 目录（默认 真实HOME/.gemini）

只用标准库加 tools.landlock_exec。
"""
from __future__ import annotations

import contextlib
import errno
import fcntl
import fnmatch
import hashlib
import json
import logging
import os
import secrets
import shutil
import stat
import sys
import time
from pathlib import Path

try:
    from . import landlock_exec
except ImportError:  # 直接当脚本 import 时
    import landlock_exec  # type: ignore

log = logging.getLogger(__name__)

MODES = ("workspace-write", "project-read-only", "read-only", "repo-read-only")
LINKS = ("antigravity-oauth-token", "installation_id", "builtin", "jetski_state.pbtxt")
BIN_ALLOWED = ("agentapi",)
# 令牌不比：用户在沙箱外跑 agy 每次都会原地重写它（合法的外部写入），比了只会误报；
# 沙箱内写它已被 Landlock 拦住，软链是否还指向原件由 prepare() 每次启动前校验。
AUDIT_FILES = ("installation_id",)
AUDIT_DIRS = ("builtin", "bin", "updater")
DEFAULT_SLOTS = 4
FREE_WAIT = 60        # 独立任务：槽位全忙最多等多久
RESUME_WAIT = 120     # 续会话：原槽位被占最多等多久
POLL = 0.5
PTY_FILES = ("/dev/ptmx",)
PTY_DIRS = ("/dev/pts",)
REPO = Path(__file__).resolve().parents[1]

NOTE = ("agy 经 Landlock 写沙箱启动（tools/agy_sandbox.py）：只换 HOME 到槽位假 HOME，可写的只有"
        "假HOME/.gemini/antigravity-cli、假HOME/.gemini/config、单任务临时目录，workspace-write 再加 cwd；"
        "令牌等原件是只读软链。cwd 里是真 .git 目录时 workspace-write 拒绝启动（用 git worktree 或 "
        "--separate-git-dir，让 cwd/.git 只是指针文件）。")


class SandboxInitError(Exception):
    """沙箱没搭起来（槽位拿不到、状态根不合格、放行路径不对、Landlock 装不上）。不重试、不降级。"""


# ----------------------------------------------------------------------
# 路径


def state_parent() -> Path:
    p = os.environ.get("AGY_SANDBOX_DIR")
    return Path(p) if p else Path(landlock_exec.real_home()) / ".cache" / "agy_sandbox"


def orig_gemini() -> Path:
    p = os.environ.get("AGY_SANDBOX_ORIG")
    return Path(p) if p else Path(landlock_exec.real_home()) / ".gemini"


def slot_count() -> int:
    try:
        n = int(os.environ.get("AGY_SANDBOX_SLOTS") or DEFAULT_SLOTS)
    except ValueError:
        n = DEFAULT_SLOTS
    return max(1, n)


def _real(p) -> str:
    return os.path.realpath(str(p))


def _contains(a: str, b: str) -> bool:
    """a 等于 b 或是 b 的祖先。"""
    a, b = a.rstrip("/") or "/", b.rstrip("/") or "/"
    return a == "/" or b == a or b.startswith(a + "/")


def _check_disjoint(state: str, other: str, what: str):
    if _contains(state, other) or _contains(other, state):
        raise SandboxInitError(f"状态父目录 {state} 和{what} {other} 互相包含，不能用"
                               "（状态根要放在仓库和任何 cwd 之外）")


def _ensure_parent() -> Path:
    parent = state_parent()
    try:
        parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        os.chmod(parent, 0o700)
    except OSError as e:
        raise SandboxInitError(f"建不了状态父目录 {parent}：{e}") from None
    _check_disjoint(_real(parent), _real(REPO), "仓库")
    return parent


# ----------------------------------------------------------------------
# 槽位


class Slot:
    """一个拿到锁的槽位。用完 release()（或 with 语句）：删单任务临时目录、放锁。"""

    def __init__(self, idx: int, parent: Path, fd: int):
        self.idx = idx
        self.parent = parent
        self.dir = parent / f"slot-{idx}"
        self.home = self.dir / "home"
        self.gemini = self.home / ".gemini"
        self.cli = self.gemini / "antigravity-cli"
        self.config = self.gemini / "config"
        self._fd = fd
        self.tmp = None          # 单任务临时目录（build 时建）
        self.warnings = []

    @property
    def name(self):
        return f"slot-{self.idx}"

    def state_dirs(self):
        return [self.cli, self.config]

    def task_tmp(self, writable_mode: bool) -> Path:
        """单任务临时目录。可写模式放 槽位/tmp/<随机>（另外放行）；只读模式放在状态根里
        （antigravity-cli/.task_tmp/<随机>），不多放行任何路径。"""
        if self.tmp is None:
            base = (self.dir / "tmp") if writable_mode else (self.cli / ".task_tmp")
            base.mkdir(parents=True, exist_ok=True, mode=0o700)
            self.tmp = base / secrets.token_hex(6)
            self.tmp.mkdir(mode=0o700)
        return self.tmp

    def release(self):
        if self.tmp is not None:
            shutil.rmtree(self.tmp, ignore_errors=True)
            self.tmp = None
        if self._fd is not None:
            try:
                fcntl.flock(self._fd, fcntl.LOCK_UN)
            finally:
                os.close(self._fd)
                self._fd = None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.release()

    def __del__(self):
        try:
            self.release()
        except Exception:
            pass


def _try_lock(parent: Path, idx: int):
    d = parent / f"slot-{idx}"
    d.mkdir(exist_ok=True, mode=0o700)
    fd = os.open(str(d / "lock"), os.O_RDWR | os.O_CREAT | os.O_CLOEXEC, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as e:
        os.close(fd)
        if e.errno in (errno.EWOULDBLOCK, errno.EAGAIN, errno.EACCES):
            return None
        raise
    return fd


@contextlib.contextmanager
def _index_locked(parent: Path):
    fd = os.open(str(parent / "index.lock"), os.O_RDWR | os.O_CREAT | os.O_CLOEXEC, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        f = parent / "index.json"
        try:
            data = json.loads(f.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                data = {}
        except (OSError, ValueError):
            data = {}
        box = {"data": data, "dirty": False}
        yield box
        if box["dirty"]:
            tmp = f.with_name(f"index.{os.getpid()}.tmp")
            tmp.write_text(json.dumps(box["data"], ensure_ascii=False, indent=1), encoding="utf-8")
            os.replace(tmp, f)
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)


def slot_of(conversation: str):
    """index.json 里记的会话槽位号；没记过返回 None。"""
    if not conversation:
        return None
    parent = state_parent()
    if not parent.is_dir():
        return None
    with _index_locked(parent) as box:
        v = (box["data"].get("conversations") or {}).get(conversation)
    return v.get("slot") if isinstance(v, dict) else v if isinstance(v, int) else None


def record(conversation: str, slot) -> None:
    """运行成功后记下 conversation_id → 槽位，续会话据此回到原槽位。"""
    if not conversation:
        return
    idx = slot.idx if isinstance(slot, Slot) else int(slot)
    with _index_locked(_ensure_parent()) as box:
        conv = box["data"].setdefault("conversations", {})
        conv[conversation] = {"slot": idx, "at": time.strftime("%Y-%m-%d %H:%M:%S")}
        box["dirty"] = True


def acquire(conversation: str = None, *, free_wait: float = None, resume_wait: float = None) -> Slot:
    """拿一个槽位并 prepare。conversation 有记录 → 只等原槽位（不换）；否则拿第一个空闲的。"""
    parent = _ensure_parent()
    n = slot_count()
    want = slot_of(conversation) if conversation else None
    if want is not None:
        if want >= n:
            raise SandboxInitError(f"会话 {conversation} 记在 slot-{want}，但现在只配了 {n} 个槽位")
        limit = RESUME_WAIT if resume_wait is None else resume_wait
        t_end = time.time() + limit
        while True:
            fd = _try_lock(parent, want)
            if fd is not None:
                break
            if time.time() >= t_end:
                raise SandboxInitError(f"续会话 {conversation}：原槽位 slot-{want} 被占用，等了 {limit:.0f} 秒"
                                       "（续会话不换槽位）")
            time.sleep(POLL)
        slot = Slot(want, parent, fd)
    else:
        if conversation:
            log.warning("agy 沙箱：会话 %s 没有槽位记录，按独立任务分配", conversation)
        limit = FREE_WAIT if free_wait is None else free_wait
        t_end = time.time() + limit
        slot = None
        while slot is None:
            for i in range(n):
                fd = _try_lock(parent, i)
                if fd is not None:
                    slot = Slot(i, parent, fd)
                    break
            if slot is None:
                if time.time() >= t_end:
                    raise SandboxInitError(f"agy 沙箱 {n} 个槽位全忙，等了 {limit:.0f} 秒（可用 AGY_SANDBOX_SLOTS 调大）")
                time.sleep(POLL)
    try:
        prepare(slot)
    except BaseException:
        slot.release()
        raise
    return slot


# ----------------------------------------------------------------------
# 准备与校验


def prepare(slot: Slot) -> list:
    """建好状态根、校验 / 重建只读软链、扫硬链接和多余可执行文件。返回警告列表；不合格抛 SandboxInitError。"""
    warns = []
    try:
        for d in (slot.dir, slot.home, slot.gemini):
            d.mkdir(exist_ok=True, mode=0o700)
            os.chmod(d, 0o700)
        for d in (slot.cli, slot.config):
            if d.is_symlink() or (d.exists() and not d.is_dir()):
                raise SandboxInitError(f"状态根 {d} 不是普通目录")
            d.mkdir(exist_ok=True, mode=0o700)
    except OSError as e:
        raise SandboxInitError(f"建不了状态根 {slot.dir}：{e}") from None
    orig = orig_gemini() / "antigravity-cli"
    for name in LINKS:
        link, target = slot.cli / name, orig / name
        if not os.path.lexists(target):
            if os.path.lexists(link):
                _remove(link)
                warns.append(f"{name}：原件不存在，删掉了状态根里的同名项")
            continue
        if os.path.islink(link) and os.readlink(link) == str(target):
            continue
        if os.path.lexists(link):
            kind = "软链（指向别处）" if os.path.islink(link) else "目录" if os.path.isdir(link) else "普通文件"
            warns.append(f"{name}：被换成了{kind}，已删掉重建只读软链")
            _remove(link)
        try:
            os.symlink(str(target), str(link))
        except OSError as e:
            raise SandboxInitError(f"建不了只读软链 {link}：{e}") from None
    for w in warns:
        log.warning("agy 沙箱 %s：%s", slot.name, w)
    _scan(slot)
    slot.warnings += warns
    return warns


def _remove(p):
    if os.path.isdir(p) and not os.path.islink(p):
        shutil.rmtree(p)
    else:
        os.unlink(p)


def _scan(slot: Slot):
    """状态根里有 st_nlink>1 的普通文件、或 bin/ 下有除 agentapi 以外的可执行文件 → 拒启动（fail-closed）。"""
    bad = []
    for root in slot.state_dirs():
        for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
            for f in filenames:
                p = os.path.join(dirpath, f)
                try:
                    st = os.lstat(p)
                except OSError:
                    continue
                if stat.S_ISREG(st.st_mode) and st.st_nlink > 1:
                    bad.append(f"硬链接 {p}（st_nlink={st.st_nlink}）")
    bindir = slot.cli / "bin"
    if bindir.is_dir() and not bindir.is_symlink():
        for dirpath, dirnames, filenames in os.walk(bindir, followlinks=False):
            for f in filenames + [d for d in dirnames if os.path.islink(os.path.join(dirpath, d))]:
                p = os.path.join(dirpath, f)
                if dirpath == str(bindir) and f in BIN_ALLOWED:
                    continue
                try:
                    st = os.stat(p)
                except OSError:
                    st = os.lstat(p)
                if os.path.islink(p) or (stat.S_ISREG(st.st_mode) and st.st_mode & 0o111):
                    bad.append(f"多余的可执行文件 {p}")
    elif bindir.is_symlink():
        bad.append(f"{bindir} 是软链")
    if bad:
        raise SandboxInitError(f"agy 沙箱 {slot.name} 状态根不合格，拒绝启动：" + "；".join(bad[:5]))


# ----------------------------------------------------------------------
# 包装


def build(argv, mode, cwd, slot: Slot, *, shell=False, extra_rw=(), base_env=None):
    """返回 (包好的 argv, env)。env 复制 base_env（不给就是当前环境）后覆盖 HOME 等。

    可写范围（都另外带状态根两项）：
      workspace-write    cwd + 单任务临时目录
      project-read-only  单任务临时目录（调用方另有 scratch 目录就放进 extra_rw）
      read-only / repo-read-only  只放状态根（临时目录建在状态根里）
    shell=True（允许跑命令）时加 /dev/ptmx、/dev/pts（建 PTY 用）。
    workspace-write：cwd/.git 是目录 → SandboxInitError；是文件 → 记下，audit 结束后核对。"""
    if mode not in MODES:
        raise SandboxInitError(f"沙箱模式不认识：{mode}（可用 {' / '.join(MODES)}）")
    if not isinstance(slot, Slot) or slot._fd is None:
        raise SandboxInitError("build 要一个拿着锁的槽位（agy_sandbox.acquire）")
    cwd_r = _real(cwd)
    if not os.path.isdir(cwd_r):
        raise SandboxInitError(f"cwd 不存在或不是目录：{cwd}")
    parent_r = _real(slot.parent)
    _check_disjoint(parent_r, cwd_r, " cwd")
    _check_disjoint(parent_r, _real(REPO), "仓库")
    writable = mode in ("workspace-write", "project-read-only")
    tmp = slot.task_tmp(writable)
    rw = [str(slot.cli), str(slot.config)]
    if mode == "workspace-write":
        git = os.path.join(cwd_r, ".git")
        if os.path.isdir(git) and not os.path.islink(git):
            raise SandboxInitError(
                f"cwd 里是真 .git 目录（{git}），workspace-write 拒绝启动：Landlock 没法放行 cwd 又单独排除 .git。"
                "改用 git worktree 或 git init --separate-git-dir，让 cwd/.git 只是指针文件、真正的 gitdir 在 cwd 外")
        rw += [cwd_r, str(tmp)]
    elif mode == "project-read-only":
        rw.append(str(tmp))
    for p in extra_rw or ():
        pr = _real(p)
        if not os.path.exists(pr):
            # 不在这里拦：交给 landlock_exec 按 fail-closed 报 LANDLOCK_INIT_FAILED，调用方转成 SandboxInitError
            rw.append(str(p))
            continue
        if _contains(pr, parent_r):
            raise SandboxInitError(f"放行路径 {p} 包含了状态父目录 {parent_r}（会把别的槽位一起放开）")
        if _contains(parent_r, pr) and not _contains(_real(slot.dir), pr):
            raise SandboxInitError(f"放行路径 {p} 在别的槽位里")
        rw.append(pr)
    files = []
    if shell:
        files += [f for f in PTY_FILES]
        rw += [d for d in PTY_DIRS]
    rw = list(dict.fromkeys(rw))
    env = dict(os.environ if base_env is None else base_env)
    env.update(HOME=str(slot.home), AGY_CLI_DISABLE_AUTO_UPDATE="1",
               TMPDIR=str(tmp), PIP_CACHE_DIR=str(tmp / "pip"), XDG_CACHE_HOME=str(tmp / "cache"))
    wrapped = landlock_exec.wrap(argv, rw, files)
    return wrapped, env


def is_init_failure(returncode, stderr) -> bool:
    return landlock_exec.is_init_failure(returncode, stderr)


def init_failure_text(stderr) -> str:
    first = (stderr or "").lstrip().splitlines()[:1]
    return first[0][:500] if first else landlock_exec.INIT_FAILED


# ----------------------------------------------------------------------
# 审计


def _sha_file(p) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for b in iter(lambda: f.read(1 << 16), b""):
            h.update(b)
    return h.hexdigest()


def _fingerprint(p: Path):
    """文件：(sha256, mtime_ns, ctime_ns)；目录：整棵树的 (相对路径, 类型, sha256/链接目标, mtime) 摘要。
    不存在 → None。只算哈希，不留内容。"""
    try:
        st = os.lstat(p)
    except OSError:
        return None
    if stat.S_ISLNK(st.st_mode):
        return ("link", os.readlink(p), st.st_mtime_ns)
    if stat.S_ISREG(st.st_mode):
        try:
            return ("file", _sha_file(p), st.st_mtime_ns, st.st_ctime_ns)
        except OSError as e:
            return ("file", f"unreadable:{e.errno}", st.st_mtime_ns, st.st_ctime_ns)
    if stat.S_ISDIR(st.st_mode):
        h = hashlib.sha256()
        newest = st.st_mtime_ns
        for dirpath, dirnames, filenames in os.walk(p, followlinks=False):
            dirnames.sort()
            for name in sorted(filenames) + [d for d in dirnames if os.path.islink(os.path.join(dirpath, d))]:
                q = os.path.join(dirpath, name)
                rel = os.path.relpath(q, p)
                try:
                    s = os.lstat(q)
                except OSError:
                    continue
                if stat.S_ISLNK(s.st_mode):
                    h.update(f"L {rel} {os.readlink(q)}\n".encode())
                else:
                    try:
                        digest = _sha_file(q)
                    except OSError as e:
                        digest = f"unreadable:{e.errno}"
                    h.update(f"F {rel} {digest} {s.st_mtime_ns} {s.st_mode:o}\n".encode())
                newest = max(newest, s.st_mtime_ns)
            for d in dirnames:
                try:
                    newest = max(newest, os.lstat(os.path.join(dirpath, d)).st_mtime_ns)
                except OSError:
                    pass
        return ("dir", h.hexdigest(), st.st_mtime_ns, newest)
    return ("other", st.st_mode, st.st_mtime_ns)


def _ancestors(cwd, skip=()):
    """cwd 的各级祖先目录。不含 /、真实 HOME 和 /tmp 这类粘滞位的公共目录（别的进程随时在里面建、换文件，
    比了只会误报；这些地方的写入由 Landlock 拦，审计只是事后补充）。"""
    out = []
    skip_r = {_real(s) for s in skip}
    for p in Path(_real(cwd)).parents:
        sp = str(p)
        if sp == "/" or sp in skip_r or sp == landlock_exec.real_home():
            continue
        try:
            st = os.stat(p)
        except OSError:
            continue
        if st.st_mode & stat.S_ISVTX:
            continue
        out.append(sp)
    return out


def snapshot(cwd=None, *, skip_ancestors=()) -> dict:
    """任务开始前拍一份：原件（真实 .gemini 下）的指纹、cwd 祖先目录 (mtime, 名字表)、cwd/.git 指针。"""
    g = orig_gemini()
    snap = {"orig": {}, "ancestors": {}, "git": None, "cwd": _real(cwd) if cwd else None}
    for name in AUDIT_FILES + AUDIT_DIRS:
        snap["orig"][f"antigravity-cli/{name}"] = _fingerprint(g / "antigravity-cli" / name)
    snap["orig"]["config"] = _fingerprint(g / "config")
    if cwd:
        for a in _ancestors(cwd, skip_ancestors):
            try:
                snap["ancestors"][a] = (os.stat(a).st_mtime_ns, sorted(os.listdir(a)))
            except OSError:
                pass
        gp = os.path.join(_real(cwd), ".git")
        snap["git"] = _git_state(gp)
    return snap


def _git_state(gp):
    try:
        st = os.lstat(gp)
    except OSError:
        return ("absent",)
    if stat.S_ISREG(st.st_mode):
        try:
            return ("file", _sha_file(gp))
        except OSError as e:
            return ("file", f"unreadable:{e.errno}")
    if stat.S_ISDIR(st.st_mode):
        return ("dir",)
    return ("other", st.st_mode)


def audit(before: dict, *, ignore_names=()) -> list:
    """跟 before（snapshot 的结果）比：返回问题列表（空 = 没发现）。只报路径名，不读出内容。
    ignore_names：祖先目录里调用方自己会建 / 删的名字（fnmatch 通配）。"""
    problems = []
    if not before:
        return ["审计没有任务前的快照"]
    g = orig_gemini()
    for key, fp in before["orig"].items():
        now = _fingerprint(g / key)
        if now != fp:
            what = ("出现了" if fp is None else "不见了" if now is None
                    else "内容变了" if fp[1] != now[1] else "修改时间 / 元数据变了")
            problems.append(f"原件 {g / key} {what}")
    for a, (mt, names) in before.get("ancestors", {}).items():
        try:
            mt2 = os.stat(a).st_mtime_ns
            names2 = sorted(os.listdir(a))
        except OSError:
            problems.append(f"祖先目录 {a} 读不到了")
            continue
        if mt2 == mt:
            continue
        added = [n for n in set(names2) - set(names) if not any(fnmatch.fnmatch(n, p) for p in ignore_names)]
        removed = [n for n in set(names) - set(names2) if not any(fnmatch.fnmatch(n, p) for p in ignore_names)]
        if added or removed:
            problems.append(f"祖先目录 {a} 有变化：" + "，".join(
                x for x in (f"新增 {sorted(added)[:5]}" if added else "", f"删除 {sorted(removed)[:5]}" if removed else "") if x))
        else:
            # 项没变只是修改时间变了（建了又删、改名替换）：多半是别的进程（如调用方自己 rename 写文件），
            # 只记警告不判失败——这类写入本来就被 Landlock 拦着
            log.warning("agy 沙箱审计：祖先目录 %s 的修改时间变了，但项没变", a)
    if before.get("cwd") and before.get("git") is not None:
        now = _git_state(os.path.join(before["cwd"], ".git"))
        if now != before["git"]:
            problems.append(f"{before['cwd']}/.git 在任务期间被改了（{before['git'][0]} → {now[0]}）")
    return problems


# ----------------------------------------------------------------------
# 便利：起一个不需要 cwd 写权限的小命令（agy models 之类）


def run_readonly(argv, timeout=10, *, base_env=None, free_wait=5):
    """在一个槽位里只读地跑一个短命令，返回 subprocess.CompletedProcess。沙箱起不来抛 SandboxInitError。"""
    import subprocess
    import tempfile
    with acquire(free_wait=free_wait) as slot, \
            tempfile.TemporaryDirectory(prefix="agy_ro_") as cwd:
        cmd, env = build(argv, "read-only", cwd, slot, base_env=base_env)
        p = subprocess.run(cmd, cwd=str(cwd), env=env, capture_output=True, text=True,
                           timeout=timeout, stdin=subprocess.DEVNULL)
        if is_init_failure(p.returncode, p.stderr):
            raise SandboxInitError(init_failure_text(p.stderr))
        return p


if __name__ == "__main__":  # 手工查看槽位状态
    print(json.dumps({"parent": str(state_parent()), "slots": slot_count(), "orig": str(orig_gemini())},
                     ensure_ascii=False))
    sys.exit(0)
