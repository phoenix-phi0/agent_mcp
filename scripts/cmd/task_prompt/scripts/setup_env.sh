#!/bin/sh
# 建项目虚拟环境并安装 requirements.txt。可重复执行。
# 用法：sh scripts/setup_env.sh   （可用 PYTHON=python3.9 指定解释器，默认 python3）
set -e

PYTHON=${PYTHON:-python3}

SCRIPT_DIR=$(cd "$(dirname "$0")" && pwd)
cd "$SCRIPT_DIR/.."

"$PYTHON" -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
