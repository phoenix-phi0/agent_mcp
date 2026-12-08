# -*- coding: utf-8 -*-
"""编排的人员账号：每人一个名字和自己的口令，流程记录里记「谁做的」。

账号文件默认 ~/.config/agent_mcp/trace_users.json（环境变量 TRACE_USERS 可改），权限 600，不进仓库。
文件里只存每个人口令的加盐哈希，不存口令本身：

    {"users": {"张三": {"salt": "…", "hash": "…", "created": "2026-11-28T10:00:00"}}}

用法（在服务器上自己跑，口令只在终端里显示一次，不要贴进对话、文件或仓库）：

    python -m tools.trace_users add 张三       # 建账号，打印口令
    python -m tools.trace_users reset 张三     # 换口令（旧口令和已登录的会话立刻失效）
    python -m tools.trace_users remove 张三    # 删账号（已登录的会话立刻失效）
    python -m tools.trace_users list           # 只列名字

查看器登录：输入自己的口令，记录里就是 viewer:张三；输入公共口令 TRACE_TOKEN 照旧能登录，记作 viewer（不具名）。
MCP：连接器的密钥填自己的口令，记录里就是 workflow_ctl:张三；原来的 WF_MCP_KEY 照旧，记作 workflow_ctl。
"""
import hashlib
import hmac
import json
import os
import re
import secrets
import sys
import time
from pathlib import Path

# 名字：字母或汉字开头，后面字母、数字、汉字、_ . -，最长 32；不能用来源保留字
NAME = re.compile(r"[^\W\d_][\w.\-]{0,31}")
RESERVED = {"viewer", "workflow_ctl", "mcp", "human", "robot"}


class UserError(ValueError):
    pass


def users_path():
    return Path(os.environ.get("TRACE_USERS") or Path.home() / ".config" / "agent_mcp" / "trace_users.json")


def check_name(name):
    if not isinstance(name, str) or not NAME.fullmatch(name) or name.lower() in RESERVED:
        raise UserError("名字要以字母或汉字开头，只含字母、数字、汉字、_ . -，最长 32，"
                        f"不能是 {'、'.join(sorted(RESERVED))}")
    return name


def load(path=None):
    """名字 → {salt, hash, created}。没有文件或读不了就是空的（没有账号，只能用公共口令）。"""
    p = Path(path) if path else users_path()
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    users = data.get("users") if isinstance(data, dict) else None
    if not isinstance(users, dict):
        return {}
    return {n: u for n, u in users.items()
            if isinstance(n, str) and NAME.fullmatch(n) and isinstance(u, dict)
            and isinstance(u.get("salt"), str) and isinstance(u.get("hash"), str)}


def _digest(salt, token):
    return hashlib.sha256((salt + ":" + token).encode("utf-8")).hexdigest()


def lookup(token, path=None):
    """口令对应的名字；对不上返回 None。每个账号都比一遍（用时不随命中位置变）。"""
    if not isinstance(token, str) or not token:
        return None
    try:
        token.encode("utf-8")
    except UnicodeEncodeError:
        return None
    found = None
    for name, u in sorted(load(path).items()):
        if hmac.compare_digest(_digest(u["salt"], token), u["hash"]) and found is None:
            found = name
    return found


def stamp(name, path=None):
    """这个账号当前口令的指纹（会话签名里带上它：换口令、删账号后旧会话就对不上了）。没有这个人返回 None。"""
    u = load(path).get(name)
    return u["hash"] if u else None


def _save(users, path=None):
    p = Path(path) if path else users_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(p.parent, 0o700)
    except OSError:
        pass
    tmp = p.with_name(p.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump({"users": users}, f, ensure_ascii=False, indent=1)
    os.replace(tmp, p)
    os.chmod(p, 0o600)


def _new(users, name, path):
    token = secrets.token_urlsafe(24)
    salt = secrets.token_hex(16)
    users[name] = {"salt": salt, "hash": _digest(salt, token), "created": time.strftime("%Y-%m-%dT%H:%M:%S")}
    _save(users, path)
    return token


def add(name, path=None):
    """建账号，返回口令（只在这一次拿得到）。"""
    check_name(name)
    users = load(path)
    if name in users:
        raise UserError(f"已经有 {name} 了；要换口令用 reset")
    return _new(users, name, path)


def reset(name, path=None):
    users = load(path)
    if name not in users:
        raise UserError(f"没有 {name}")
    return _new(users, name, path)


def remove(name, path=None):
    users = load(path)
    if name not in users:
        raise UserError(f"没有 {name}")
    del users[name]
    _save(users, path)


def names(path=None):
    return sorted(load(path))


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    cmd, rest = (argv[0], argv[1:]) if argv else ("", [])
    try:
        if cmd in ("add", "reset") and len(rest) == 1:
            token = (add if cmd == "add" else reset)(rest[0])
            print(f"{rest[0]} 的口令（只显示这一次，自己收好，不要贴进对话或文件）：")
            print(token)
        elif cmd == "remove" and len(rest) == 1:
            remove(rest[0])
            print(f"删掉了 {rest[0]}")
        elif cmd == "list" and not rest:
            print("\n".join(names()) or "（还没有账号）")
        else:
            print(__doc__)
            return 2
    except UserError as e:
        print(f"出错：{e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
