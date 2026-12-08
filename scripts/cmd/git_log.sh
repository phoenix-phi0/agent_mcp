#!/bin/bash
set -u
range=$1
n=$2
shift 2
revision=HEAD
if [ "$range" != head ]; then
    if ! upstream=$(git rev-parse --abbrev-ref --symbolic-full-name '@{upstream}' 2>/dev/null); then
        echo '没有上游分支'
        exit 0
    fi
    counts=$(git rev-list --left-right --count "HEAD...$upstream") || exit 1
    read -r ahead behind <<< "$counts"
    printf 'ahead=%s behind=%s\n' "$ahead" "$behind"
    if [ "$range" = ahead ]; then revision="$upstream..HEAD"; else revision="HEAD..$upstream"; fi
fi
git log -n "$n" --format='%h %ai %an %s' "$revision" -- "$@"
