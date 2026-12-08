#!/bin/bash
set -u
set -o pipefail
file=$1
tail_count=$2
shift 2
root=$(git rev-parse --show-toplevel) || { echo '不是 Git 仓库'; exit 1; }
relative=${file#"$root"/}
if [ "$relative" = "$file" ]; then echo '测试文件不在仓库内'; exit 2; fi
tmp=$(mktemp -d) || { echo '无法创建临时目录'; exit 1; }
trap 'rm -rf "$tmp"' EXIT
if ! git archive HEAD | tar -x -C "$tmp"; then echo '无法导出 HEAD'; exit 1; fi
for extra in "$@"; do
    rel=${extra#"$root"/}
    if [ "$rel" = "$extra" ] || [ ! -f "$extra" ]; then echo "额外文件无效：$extra"; exit 2; fi
    mkdir -p -- "$tmp/$(dirname -- "$rel")" || exit 1
    cp -- "$extra" "$tmp/$rel" || exit 1
done
if [ ! -f "$tmp/$relative" ]; then echo '测试文件未入库，请加进 extra'; exit 2; fi
if [ -d "$root/tests/e2e/node_modules" ]; then export NODE_PATH="$root/tests/e2e/node_modules"; fi
(cd "$tmp" && "$root/.venv/bin/python" -B "$relative") > "$tmp/output.log" 2>&1
rc=$?
tail -n "$tail_count" "$tmp/output.log"
printf 'EXIT=%s\n' "$rc"
exit "$rc"
