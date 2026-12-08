"""cmd 的 json_query：按简单路径从 JSON / JSONL 文件里取值。

用法：json_query.py PATH EXPR MODE WIDTH [FIELD ...]
  路径写法：a.b[0].c；[*] 展开列表，.* 展开字典的值；「.」是整个文件。JSONL 文件当成一个列表。
  MODE：value 取值，keys 看结构（键、类型、大小），len 看长度。
  FIELD：展开后每一项只取这几个字段（也可以写路径，如 per_round[0].ok），按制表符分列。
  WIDTH：每个字符串最多显示多少字，超出的截断并注明总长。
"""
import json
import re
import sys

TOKEN = re.compile(r'\.?([^.\[\]]+)|\[(-?\d+|\*)\]')


def parse(expr):
    expr = expr.strip()
    if expr in ('', '.'):
        return []
    steps, pos = [], 0
    while pos < len(expr):
        m = TOKEN.match(expr, pos)
        if not m:
            raise ValueError(f'路径写法不对：第 {pos + 1} 个字符附近（{expr[pos:pos + 10]}）')
        key, index = m.group(1), m.group(2)
        if key is not None:
            steps.append(('*',) if key == '*' else ('key', key))
        else:
            steps.append(('*',) if index == '*' else ('idx', int(index)))
        pos = m.end()
    return steps


def kind(value):
    if isinstance(value, dict):
        return f'字典 {len(value)} 个键'
    if isinstance(value, list):
        return f'列表 {len(value)} 项'
    if isinstance(value, str):
        return f'字符串 {len(value)} 字'
    return 'null' if value is None else type(value).__name__


def keys_hint(value):
    if isinstance(value, dict):
        names = list(value)
        return '、'.join(names[:20]) + ('…' if len(names) > 20 else '')
    return kind(value)


def walk(data, steps, where='根'):
    """[(标签, 值)] 和是否展开过。没展开时路径走不通就报错；展开后走不通的项跳过并计数。"""
    items, spread, missing = [('', data)], False, 0
    for step in steps:
        nxt = []
        for label, value in items:
            if step[0] == 'key':
                if isinstance(value, dict) and step[1] in value:
                    nxt.append((label, value[step[1]]))
                elif spread:
                    missing += 1
                else:
                    raise KeyError(f'{label or where} 没有键 {step[1]}；这里是{kind(value)}：{keys_hint(value)}')
            elif step[0] == 'idx':
                if isinstance(value, list) and -len(value) <= step[1] < len(value):
                    nxt.append((label, value[step[1]]))
                elif spread:
                    missing += 1
                else:
                    raise KeyError(f'{label or where} 取不到第 {step[1]} 项；这里是{kind(value)}')
            else:
                spread = True
                if isinstance(value, list):
                    nxt += [(f'{label}[{i}]', x) for i, x in enumerate(value)]
                elif isinstance(value, dict):
                    nxt += [(f'{label}.{k}', x) for k, x in value.items()]
                else:
                    missing += 1
        items = nxt
    return items, spread, missing


def shrink(value, width):
    if isinstance(value, str):
        return value if len(value) <= width else value[:width] + f'…(共{len(value)}字)'
    if isinstance(value, list):
        return [shrink(x, width) for x in value]
    if isinstance(value, dict):
        return {k: shrink(v, width) for k, v in value.items()}
    return value


def flat(value, width):
    """一行显示：字符串原样（换行写成 \\n），其他用紧凑 JSON；超长截断。"""
    if isinstance(value, str):
        text = value.replace('\r', '\\r').replace('\n', '\\n')
    else:
        text = json.dumps(value, ensure_ascii=False, separators=(',', ':'))
    return text if len(text) <= width else text[:width] + f'…(共{len(text)}字)'


def field_of(item, steps, width):
    try:
        found, _, _ = walk(item, steps)
    except KeyError:
        return '-'
    return flat(found[0][1], width) if len(found) == 1 else flat([v for _, v in found], width)


def load(path):
    with open(path, encoding='utf-8') as f:
        if not path.endswith('.jsonl'):
            return json.load(f)
        rows = []
        for n, line in enumerate(f, 1):
            if line.strip():
                try:
                    rows.append(json.loads(line))
                except ValueError as e:
                    raise ValueError(f'第 {n} 行不是 JSON：{e}') from None
        return rows


def main(argv):
    path, expr, mode, width, fields = argv[1], argv[2], argv[3], int(argv[4]), [x for x in argv[5:] if x]
    try:
        data = load(path)
        items, spread, missing = walk(data, parse(expr))
        field_steps = [(name, parse(name)) for name in fields]
    except (OSError, ValueError, KeyError) as e:
        print(str(e).strip('"\''))
        return 2
    if spread:
        print(f'共 {len(items)} 项' + (f'（另有 {missing} 项缺这个路径，已跳过）' if missing else ''))
        if field_steps and mode == 'value':
            print('\t'.join(['项'] + fields))
    for label, value in items:
        prefix = (label + '\t') if spread else ''
        if mode == 'keys':
            if isinstance(value, dict):
                print(prefix + '，'.join(f'{k}: {kind(v)}' for k, v in value.items()))
            else:
                print(prefix + kind(value))
        elif mode == 'len':
            print(prefix + (str(len(value)) if isinstance(value, (list, dict, str)) else kind(value)))
        elif field_steps:
            print(prefix + '\t'.join(field_of(value, steps, width) for _, steps in field_steps))
        elif spread or not isinstance(value, (dict, list)):
            print(prefix + flat(value, width))
        else:
            print(json.dumps(shrink(value, width), ensure_ascii=False, indent=1))
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv))
