#!/bin/bash
set -u
before=$(git rev-parse HEAD) || { echo '无法读取 HEAD'; exit 1; }
branch=$(git branch --show-current) || exit 1
if [ -z "$branch" ]; then echo '当前不在分支上'; exit 1; fi
git fetch origin || { echo '取回失败'; exit 1; }
remote="refs/remotes/origin/$branch"
if ! git rev-parse --verify -q "$remote" >/dev/null; then echo '远端分支不存在'; exit 1; fi
behind=$(git rev-list --count "HEAD..$remote") || exit 1
if [ "$behind" -eq 0 ]; then echo '已是最新'; exit 0; fi
base=$(git merge-base HEAD "$remote") || { echo '找不到共同祖先'; exit 1; }
tmp=$(mktemp -d) || exit 1
trap 'rm -rf "$tmp"' EXIT
git diff --name-only -z "$base" "$remote" > "$tmp/upstream"
git diff --name-only -z HEAD > "$tmp/modified"
git ls-files --others --exclude-standard -z > "$tmp/untracked"
git diff --name-only --diff-filter=A -z "$base" "$remote" > "$tmp/added"
python3 -c 'import sys; from pathlib import Path
p=Path(sys.argv[1]); read=lambda n: set((p/n).read_bytes().split(b"\0"))-{b""}
a=read("upstream") & read("modified"); b=read("added") & read("untracked")
if a or b:
 print("与上游改动重叠的文件：" if a else "上游新增文件与未入库文件重叠：")
 for x in sorted(a|b): print(x.decode("utf-8", "replace"))
 sys.exit(2)' "$tmp"
rc=$?
if [ "$rc" -ne 0 ]; then exit "$rc"; fi
git stash list > "$tmp/stashes"
git log --oneline "HEAD..$remote" > "$tmp/incoming"
if ! git pull --rebase --autostash origin "$branch"; then
    if git rev-parse --verify -q REBASE_HEAD >/dev/null; then
        conflict=$(git log -1 --format='%h %s' REBASE_HEAD)
        git rebase --abort || { echo "变基中止失败：$conflict"; exit 3; }
        after_abort=$(git rev-parse HEAD)
        if [ "$after_abort" != "$before" ]; then echo "变基冲突：$conflict；HEAD 未恢复"; exit 3; fi
        echo "变基冲突：$conflict；已中止并恢复 HEAD"
        exit 3
    fi
    echo '同步失败'
    exit 1
fi
after=$(git rev-parse HEAD)
printf '同步前 HEAD=%s\n同步后 HEAD=%s\n拉进来的提交：\n' "$before" "$after"
cat "$tmp/incoming"
git stash list > "$tmp/stashes_after"
if ! cmp -s "$tmp/stashes" "$tmp/stashes_after"; then echo 'stash 列表发生变化，请检查自动暂存'; exit 4; fi
