#!/bin/bash
set -u
git fetch origin || { echo '取回失败'; exit 1; }
branch=$(git branch --show-current) || exit 1
if [ -z "$branch" ]; then echo '当前不在分支上'; exit 1; fi
remote="refs/remotes/origin/$branch"
if git rev-parse --verify -q "$remote" >/dev/null; then
    read -r ahead behind <<< "$(git rev-list --left-right --count "HEAD...$remote")"
else
    ahead=$(git rev-list --count HEAD)
    behind=0
fi
if [ "$behind" -gt 0 ]; then printf '远端有 %s 个新提交，先用 git_sync\n' "$behind"; exit 2; fi
if [ "$ahead" -eq 0 ]; then echo '没有要推的提交'; exit 0; fi
if git rev-parse --verify -q "$remote" >/dev/null; then git log --oneline "$remote..HEAD"; else git log --oneline HEAD; fi
git push origin HEAD
