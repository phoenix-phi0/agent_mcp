"""实验任务流程（workflow_demo/exp_task_workflow.wf）的机械检查：命令表里的 exp_check。只读：读文件、算哈希、复算公式，不写任何东西。

  check <stage> <实验目录> <步骤JSON> <已冻结JSON> <留出记录JSON> <轮次> <结果JSON>

stage：
  before  执行前：判线 / 碰留出数据的步之前要有已完成的预登记冻结步，PREREG 的 sha256 没变；
          留出集每轮只评一次（这次运行里的留出记录 + 实验目录里的 EXPERIMENTS.jsonl）；标了不花钱、预计费用却大于 0 的算违规。
  after   执行后：结果和输出文件里不能有像凭证的内容；声明的输出文件都在；结果状态是完成；
          预登记冻结步：PREREG.json 是合法的、字段齐，算出 sha256（data.prereg）；已经冻结过的 PREREG 不能变；
          判线步：结果的 decision.formula 和 PREREG 的 formula 一字不差，按 PREREG 的公式、用 decision.inputs 复算，
          value 和 verdict 都要对得上。
  text    只查凭证：结果（如总表条目、报告）里不能有像凭证的内容。

输出：给人看的几行，最后一行 JSON：{状态, stage, violations, problems, …}。
  violations：违反固定规矩（流程里这一步带格式 exp_check，violations 不为空就报错停下，交给人）。
  problems：没做完、输出缺了这类可以返工的毛病。
退出码 0 = 都过，1 = 有 violations 或 problems，2 = 参数错。
凭证只报类别，不打印命中的内容。
"""
import ast
import hashlib
import json
import math
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from wf_tools import SECRET_PATTERNS, SENSITIVE  # noqa: E402

TYPES = ('写代码', '本机检查', '冒烟', '提交运行', '监控取回', '汇总', '判线', '预登记冻结', '人工决定')
PREREG_KEYS = ('hypothesis', 'metric', 'formula', 'threshold', 'pass_if', 'splits')
PASS_IF = {'>=': lambda v, t: v >= t, '>': lambda v, t: v > t, '<=': lambda v, t: v <= t, '<': lambda v, t: v < t}
FUNCS = {'abs': abs, 'min': min, 'max': max, 'sqrt': math.sqrt, 'log': math.log, 'exp': math.exp}
TEXT_LIMIT = 2_000_000      # 输出文件超过这么大就不查凭证（数据文件），只查存在


def out(data, lines=(), code=0):
    for line in lines:
        print(line)
    print(json.dumps(data, ensure_ascii=False))
    sys.exit(code)


def fail(msg):
    out({'状态': '错误', 'error': msg}, [msg], 2)


def load(text, what, kind):
    try:
        v = json.loads(text) if text.strip() else kind()
    except ValueError as e:
        fail(f'{what}不是合法的 JSON：{e}')
    if not isinstance(v, kind):
        # 流程里还没值的记录是空列表（清空过），当成空的
        if v == [] or v == {}:
            return kind()
        fail(f'{what}要是 {"对象" if kind is dict else "列表"}')
    return v


def sha256(path):
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        for chunk in iter(lambda: f.read(1 << 20), b''):
            h.update(chunk)
    return h.hexdigest()


def inside(root, rel):
    """rel 是实验目录下的相对路径（不带通配、不是远端地址）时返回绝对路径，否则 None。"""
    rel = str(rel).strip()
    if not rel or '://' in rel or re.match(r'^[A-Za-z]\w*:', rel) or any(c in rel for c in '*?[') or rel.startswith('/'):
        return None
    p = (root / rel).resolve()
    if p != root and root not in p.parents:
        return None
    return p


def scan_text(text):
    cats = []
    for line in text.splitlines():
        for label, pat in SECRET_PATTERNS:
            if pat.search(line):
                if label not in cats:
                    cats.append(label)
                break
    return cats


# ---- 公式：只认四则、乘方、括号、数字、变量和 abs/min/max/sqrt/log/exp ----

def formula_names(formula):
    try:
        tree = ast.parse(str(formula), mode='eval')
    except SyntaxError as e:
        raise ValueError(f'公式写不对：{e.msg}')
    names = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            if not isinstance(node.func, ast.Name) or node.func.id not in FUNCS or node.keywords:
                raise ValueError('公式里只能调 ' + '、'.join(FUNCS))
        elif isinstance(node, ast.Name):
            if node.id not in FUNCS:
                names.add(node.id)
        elif not isinstance(node, (ast.Expression, ast.BinOp, ast.UnaryOp, ast.Constant, ast.Load,
                                   ast.Add, ast.Sub, ast.Mult, ast.Div, ast.Pow, ast.USub, ast.UAdd)):
            raise ValueError(f'公式里不能有 {type(node).__name__}')
        if isinstance(node, ast.Constant) and not isinstance(node.value, (int, float)):
            raise ValueError('公式里的常量只能是数字')
    return tree, names


def evaluate(formula, inputs):
    tree, names = formula_names(formula)
    missing = sorted(n for n in names if n not in inputs)
    if missing:
        raise ValueError(f'decision.inputs 缺公式要的量：{"、".join(missing)}')
    bad = sorted(n for n in names if isinstance(inputs[n], bool) or not isinstance(inputs[n], (int, float)))
    if bad:
        raise ValueError(f'decision.inputs 里这些不是数字：{"、".join(bad)}')

    def ev(node):
        if isinstance(node, ast.Expression):
            return ev(node.body)
        if isinstance(node, ast.Constant):
            return node.value
        if isinstance(node, ast.Name):
            return inputs[node.id]
        if isinstance(node, ast.UnaryOp):
            v = ev(node.operand)
            return -v if isinstance(node.op, ast.USub) else v
        if isinstance(node, ast.BinOp):
            a, b = ev(node.left), ev(node.right)
            op = type(node.op)
            return {ast.Add: lambda: a + b, ast.Sub: lambda: a - b, ast.Mult: lambda: a * b,
                    ast.Div: lambda: a / b, ast.Pow: lambda: a ** b}[op]()
        if isinstance(node, ast.Call):
            return FUNCS[node.func.id](*[ev(x) for x in node.args])
        raise ValueError('公式写不对')
    try:
        return float(ev(tree))
    except (ZeroDivisionError, OverflowError, ValueError, TypeError) as e:
        raise ValueError(f'按公式算不出来：{e}')


def norm_formula(s):
    return re.sub(r'\s+', '', str(s))


# ---- PREREG ----

def prereg_path(root, step, frozen):
    if frozen:
        p = inside(root, frozen[-1].get('path', ''))
        return p
    for rel in step.get('outputs') or []:
        if str(rel).endswith('PREREG.json'):
            return inside(root, rel)
    return root / 'PREREG.json'


def read_prereg(path):
    """返回 (内容, 问题列表)。"""
    if path is None or not path.is_file():
        return None, [f'预登记文件不在：{path}']
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
    except ValueError as e:
        return None, [f'预登记文件不是合法的 JSON：{e}']
    if not isinstance(data, dict):
        return None, ['预登记文件要是 JSON 对象']
    probs = [f'预登记缺字段 {k}' for k in PREREG_KEYS if k not in data]
    if not probs:
        if data['pass_if'] not in PASS_IF:
            probs.append(f'pass_if 只能是 {" / ".join(PASS_IF)}')
        if isinstance(data['threshold'], bool) or not isinstance(data['threshold'], (int, float)):
            probs.append('threshold 要是数字')
        try:
            formula_names(data['formula'])
        except ValueError as e:
            probs.append(f'formula：{e}')
    return data, probs


def frozen_ok(root, frozen, violations):
    """已经冻结过：文件还在、sha256 没变。返回当前的 PREREG 内容（对不上返回 None）。"""
    if not frozen:
        return None
    last = frozen[-1]
    p = inside(root, last.get('path', ''))
    if p is None or not p.is_file():
        violations.append(f'已冻结的预登记文件不见了：{last.get("path")}')
        return None
    now = sha256(p)
    if now != last.get('sha256'):
        violations.append(f'预登记 {last.get("path")} 冻结后被改了：冻结时 sha256 {str(last.get("sha256"))[:12]}…，现在 {now[:12]}…')
        return None
    data, _ = read_prereg(p)
    return data


def money(cost):
    """预计费用里有没有大于 0 的金额（¥3、3 元、$2、2 USD、0.5 美元…）。"""
    s = str(cost or '')
    for m in re.finditer(r'(?:[¥￥$]\s*(\d+(?:\.\d+)?))|(\d+(?:\.\d+)?)\s*(?:元|块|美元|刀|USD|usd|RMB|rmb|CNY|cny)', s):
        if float(m[1] or m[2]) > 0:
            return True
    return False


# ---- 三个阶段 ----

def before(root, step, frozen, holdouts, rnd):
    violations, problems = [], []
    kind = step.get('type')
    if kind not in TYPES:
        fail(f'步骤类型不认识：{kind}')
    est = step.get('estimate') or {}
    if step.get('spend') != '是' and money(est.get('cost')):
        violations.append(f'「{step.get("name")}」预计费用是 {est.get("cost")}，却标了不花钱：花钱的步骤要标 spend=是，执行前由人确认')
    if kind == '判线' or step.get('holdout') == '是':
        why = '判线' if kind == '判线' else '碰评测 / 留出数据'
        if not frozen:
            violations.append(f'「{step.get("name")}」是{why}的步骤，之前没有完成的预登记冻结步（PREREG.json 和 sha256）')
        else:
            frozen_ok(root, frozen, violations)
    if step.get('holdout') == '是':
        if any(h.get('round') == rnd for h in holdouts if isinstance(h, dict)):
            violations.append(f'第 {rnd} 轮已经评过一次留出集（这次运行里），每轮只能评一次')
        ledger = root / 'EXPERIMENTS.jsonl'
        if ledger.is_file():
            for n, line in enumerate(ledger.read_text(encoding='utf-8').splitlines(), 1):
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if isinstance(row, dict) and row.get('id') == rnd and (row.get('holdout_evals') or 0) > 0:
                    violations.append(f'实验总表第 {n} 行记着第 {rnd} 轮已经评过留出集，每轮只能评一次（换新的实验编号）')
                    break
    elif frozen:
        frozen_ok(root, frozen, violations)
    return violations, problems, {}


def after(root, step, frozen, rnd, result_text):
    violations, problems, extra = [], [], {}
    kind = step.get('type')
    result = load(result_text, '结果', dict)
    cats = scan_text(result_text)
    if cats:
        violations.append(f'结果里有像凭证的内容（{"、".join(cats)}），不打印；删掉凭证再交')
    # 本机检查：结果是 dir_test 的输出；别的类型是 exp_step
    if kind == '本机检查':
        if not str(step.get('test') or '').strip():
            problems.append('本机检查只由机器跑 step.test，流程不派工程师；test 为空等于什么都没执行。'
                            '要跑脚本、改文件，类型写「写代码」或「汇总」')
        elif result and result.get('状态') == '失败':
            problems.append('本机测试没过：' + str(result.get('结果', ''))[-500:])
    elif result.get('status') == '等待中' and kind == '提交运行':
        pass                         # 已提交、还在跑：后面的监控取回步接着等
    elif result.get('status') not in (None, '完成'):
        problems.append(f'这一步的状态是 {result.get("status")}，没做完')
    for rel in step.get('outputs') or []:
        p = inside(root, rel)
        if p is None:
            continue                 # 远端、通配、绝对路径：不查
        if not p.exists():
            problems.append(f'声明的输出不在：{rel}')
            continue
        if p.is_file() and SENSITIVE.search(str(rel)):
            violations.append(f'输出 {rel} 是敏感文件（凭证、密钥一类），不该出现在实验目录')
        elif p.is_file() and p.stat().st_size <= TEXT_LIMIT:
            cats = scan_text(p.read_text(encoding='utf-8', errors='replace'))
            if cats:
                violations.append(f'输出 {rel} 里有像凭证的内容（{"、".join(cats)}），不打印')
    if kind == '预登记冻结':
        p = prereg_path(root, step, [])
        if frozen:
            old = inside(root, frozen[-1].get('path', ''))
            if old is not None and old.is_file() and sha256(old) != frozen[-1].get('sha256'):
                violations.append(f'这一轮已经冻结过预登记（{frozen[-1].get("path")}），冻结后被改了；要改预登记就开新一轮')
        data, probs = read_prereg(p)
        problems += probs
        if data is not None and not probs:
            extra['prereg'] = {'path': p.relative_to(root).as_posix(), 'sha256': sha256(p),
                               'formula': data['formula'], 'threshold': data['threshold'], 'pass_if': data['pass_if']}
    elif frozen:
        prereg = frozen_ok(root, frozen, violations)
        if kind == '判线' and prereg is not None:
            check_decision(prereg, result, violations, problems, extra)
    elif kind == '判线':
        violations.append(f'「{step.get("name")}」是判线步，之前没有完成的预登记冻结步')
    if step.get('holdout') == '是':
        extra['holdout'] = {'round': rnd, 'step': step.get('name')}
    return violations, problems, extra


def check_decision(prereg, result, violations, problems, extra):
    d = result.get('decision')
    if not isinstance(d, dict):
        problems.append('判线步的结果要有 decision（formula、inputs、value、verdict）')
        return
    if norm_formula(d.get('formula')) != norm_formula(prereg['formula']):
        violations.append(f'判线用的公式和 PREREG 不一样：PREREG 是 {prereg["formula"]}，结果写的是 {d.get("formula")}')
        return
    inputs = d.get('inputs') if isinstance(d.get('inputs'), dict) else {}
    try:
        value = evaluate(prereg['formula'], inputs)
    except ValueError as e:
        problems.append(str(e))
        return
    got = d.get('value')
    if isinstance(got, bool) or not isinstance(got, (int, float)) or abs(value - got) > 1e-6 * max(1.0, abs(value)):
        violations.append(f'按 PREREG 的公式算出来是 {value:.6g}，结果写的是 {got}')
        return
    passed = PASS_IF[prereg['pass_if']](value, prereg['threshold'])
    want = '过线' if passed else '不过线'
    if d.get('verdict') != want:
        violations.append(f'按 PREREG：{value:.6g} {prereg["pass_if"]} {prereg["threshold"]} 是{want}，结果写的是 {d.get("verdict")}')
        return
    extra['decision'] = {'value': value, 'verdict': want, 'threshold': prereg['threshold'], 'pass_if': prereg['pass_if']}


def check(stage, root, step_text, frozen_text, holdouts_text, rnd, result_text):
    root = Path(root).resolve()
    if not root.is_dir():
        fail(f'实验目录不存在：{root}')
    step = load(step_text, '步骤', dict)
    frozen = [x for x in load(frozen_text, '已冻结', list) if isinstance(x, dict)]
    holdouts = load(holdouts_text, '留出记录', list)
    if stage == 'before':
        violations, problems, extra = before(root, step, frozen, holdouts, rnd)
    elif stage == 'after':
        violations, problems, extra = after(root, step, frozen, rnd, result_text)
    elif stage == 'text':
        cats = scan_text(result_text)
        violations, problems, extra = ([f'内容里有像凭证的东西（{"、".join(cats)}），不打印'] if cats else []), [], {}
    else:
        fail(f'stage 只能是 before / after / text：{stage}')
    ok = not violations and not problems
    lines = [f'{stage}「{step.get("name", "")}」（{step.get("type", "")}）：违规 {len(violations)}，问题 {len(problems)}']
    lines += [f'  ✗ 违规：{v}' for v in violations] + [f'  - 问题：{p}' for p in problems]
    out({'状态': '成功' if ok else '失败', 'stage': stage, 'step': step.get('name'), 'violations': violations,
         'problems': problems, **extra}, lines, 0 if ok else 1)


def main(argv):
    if len(argv) == 8 and argv[0] == 'check':
        check(*argv[1:])
    fail(f'用法：check <stage> <目录> <步骤> <已冻结> <留出记录> <轮次> <结果>（收到 {len(argv)} 个参数）')


if __name__ == '__main__':
    main(sys.argv[1:])
