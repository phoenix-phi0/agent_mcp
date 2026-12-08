"""Render validated files with stable line numbers for the show command."""
import os
import sys

start, limit = map(int, sys.argv[1:3])
paths = sys.argv[3:]
for path in paths:
    try:
        with open(path, encoding='utf-8', errors='replace') as f:
            lines = f.read().splitlines()
        if len(paths) > 1:
            print('== %s（共 %d 行）==' % (os.path.relpath(path), len(lines)))
        for number, line in enumerate(lines[start - 1:start - 1 + limit], start):
            print('%6d\t%s' % (number, line))
    except OSError as exc:
        print('%s: %s' % (path, exc), file=sys.stderr)
        sys.exit(1)
