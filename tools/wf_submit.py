# -*- coding: utf-8 -*-
"""编排节点的输出格式：读格式文件、校验、给 CLI 模型挂「提交」工具。

格式文件是 JSON Schema（draft 2020-12），放在工作目录的 formats/<名字>.json，顶层必须是
type: object。流程节点写「格式 名字」时：

- claude / goose：挂上 tools/wf_submit_mcp.py，模型只能用 submit 工具交结果，交错了当场
  收到具体错误再改。SubmitChannel.run 一边等进程一边盯结果文件，文件一出现就结束进程，
  不等模型再说「好的已提交」。
- 别的后端（离线假客户端、api 通道）：照旧要 JSON 回复，拿回来用同一个 validate 校验。
- 外部 workflow.submit 交的结果也用同一个 validate。
"""
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SERVER = ROOT / "tools" / "wf_submit_mcp.py"
_NAME = re.compile(r"^[A-Za-z][A-Za-z0-9_]*$")
CLAUDE_TOOL = "mcp__wf__submit"


class FormatError(ValueError):
    pass


def load_format(workdir, name):
    """读 <workdir>/formats/<name>.json，检查它本身是合法的 JSON Schema、顶层是对象。"""
    from jsonschema import Draft202012Validator
    if not isinstance(name, str) or not _NAME.fullmatch(name):
        raise FormatError(f"格式名无效：{name}")
    path = Path(workdir) / "formats" / f"{name}.json"
    if not path.is_file():
        raise FormatError(f"没有格式文件 formats/{name}.json")
    try:
        schema = json.loads(path.read_text(encoding="utf-8"))
    except ValueError as e:
        raise FormatError(f"格式文件 formats/{name}.json 不是 JSON：{e}") from e
    try:
        Draft202012Validator.check_schema(schema)
    except Exception as e:
        raise FormatError(f"格式文件 formats/{name}.json 不是合法的 JSON Schema：{e}") from e
    if schema.get("type") != "object":
        raise FormatError(f"格式 {name} 顶层必须是 type: object（提交工具的参数是一个对象）")
    return schema


def validate(schema, obj):
    """返回错误列表（空 = 符合）。每条写明位置，模型和人都看得懂。"""
    from jsonschema import Draft202012Validator
    out = []
    for e in sorted(Draft202012Validator(schema).iter_errors(obj), key=lambda e: list(e.absolute_path)):
        where = "".join(f"[{p}]" if isinstance(p, int) else f".{p}" for p in e.absolute_path) or "(顶层)"
        out.append(f"{where.lstrip('.')}: {e.message}")
    return out[:20]


def coerce(schema, value):
    """格式要数组 / 对象、交上来的却是一段能解析成数组 / 对象的字符串：解开再校验（递归到对象的字段和数组的每一项）。
    Claude 调工具时常把嵌套的数组参数写成 JSON 字符串；不解开就算一次交错，它会以为整份结构不对，退而去交单项。"""
    if not isinstance(schema, dict):
        return value
    want = schema.get("type")
    if isinstance(value, str) and want in ("array", "object"):
        s = value.strip()
        if s[:1] in ("[", "{"):
            try:
                parsed = json.loads(s)
            except ValueError:
                parsed = None
            if (want == "array" and isinstance(parsed, list)) or (want == "object" and isinstance(parsed, dict)):
                value = parsed
    if isinstance(value, dict) and isinstance(schema.get("properties"), dict):
        props = schema["properties"]
        value = {k: coerce(props[k], v) if k in props else v for k, v in value.items()}
    elif isinstance(value, list) and isinstance(schema.get("items"), dict):
        value = [coerce(schema["items"], v) for v in value]
    return value


def _array_items(schema):
    """顶层的数组字段 → 它每一项的字段名（只看 items 是对象的）。"""
    out = {}
    for name, sub in (schema.get("properties") or {}).items():
        items = sub.get("items") if isinstance(sub, dict) and sub.get("type") == "array" else None
        if isinstance(items, dict) and isinstance(items.get("properties"), dict):
            out[name] = set(items["properties"])
    return out


def shape_hint(schema):
    """交之前给模型的话：submit 的参数是整份结果，最外层要有哪些字段；数组字段的每一项放进数组里。
    （真跑里见过：验收做到最后在逐条核对，把 checked 里的一项当成整份结果交，连错三次。）"""
    req = list(schema.get("required") or [])
    props = list((schema.get("properties") or {}).keys())
    s = "submit 的参数是这一步的整份结果，不是其中的一项：最外层就是格式定义的那个对象"
    if req:
        s += "，必须带齐 " + "、".join(req)
    elif props:
        s += "，字段是 " + "、".join(props)
    arrays = _array_items(schema)
    if arrays:
        s += "。" + "；".join(f"{name} 是数组，每一项（含 {'、'.join(sorted(keys)[:4])}）放进 {name} 里"
                             for name, keys in arrays.items())
        s += "，不要只把其中一项单独交上去；数组就写成数组，不要写成一段 JSON 字符串"
    # 整份结果太长，一次工具调用写不完就会被截断成坏的 JSON（真跑里交错的第一次就是这样）
    return s + "。整份结果要在一次 submit 里写完：每条说明、证据写一两句（文件:行号、测试名、汇总行），不要贴大段原文。"


def wrong_level_hint(schema, args):
    """交错时：最外层的字段都是某个数组每一项的字段（交的是一项，不是整份结果）→ 点明，否则 None。"""
    if not isinstance(args, dict) or not args:
        return None
    top = set((schema.get("properties") or {}).keys())
    keys = set(args)
    if keys & top:
        return None
    for name, item_keys in _array_items(schema).items():
        if keys <= item_keys:
            req = list(schema.get("required") or [])
            return (f"你交的 {'、'.join(sorted(keys))} 是 {name} 里的一项，不是整份结果。"
                    f"最外层要交整份结果" + (f"（必须有 {'、'.join(req)}）" if req else "")
                    + f"，这一项放进 {name} 数组里。")
    return None


# Claude 写工具调用时，参数是一段段带标签的文字；某个字符串参数的结尾标签写错（真跑里见过
# summary 的结尾写成 </summary>），后面的参数就全被当成这个字符串的正文，看起来像「漏写了」。
# 它看不到自己交的参数，只看到「缺 changes」，会原样再交三次。
# 中间的换行有时是真换行，有时是字面上的 \n；引号有时多一层转义（\"）
_GAP = r'(?:\s|\\[nrt])*'
_XML_SPLIT = re.compile(_GAP + r'(?:</[A-Za-z_][\w-]*>)?' + _GAP + r'<parameter name=\\?"([A-Za-z_]\w*)\\?">')
# 另一种写法：把后面的字段写成 JSON 塞在字符串里：…结尾。", "checked": [{"item": …（有时引号还多转义一层 \"）
_JSON_SPLIT = re.compile(r'\\?"\s*,\s*\\?"([A-Za-z_]\w*)\\?"\s*:')


def _piece(schema, text):
    """切出来的一段文字 → 字段值：格式要字符串就原样（去掉收尾标签），要数组 / 对象就按 JSON 解。"""
    text = re.sub(_GAP + r"</parameter>" + _GAP + "$", "", text).strip()
    if isinstance(schema, dict) and schema.get("type") not in (None, "string"):
        try:
            return json.loads(text)
        except ValueError:
            pass
        try:
            # 多转义了一层：[{\"action\": …}] → 先还原成 [{"action": …}] 再解
            return json.loads(json.loads('"' + text.replace("\r", "\\r").replace("\n", "\\n") + '"'))
        except ValueError:
            return text
    return text


def _split_xml(schema, args, key, value, missing):
    props = schema.get("properties") or {}
    marks = [m for m in _XML_SPLIT.finditer(value) if m.group(1) in props]
    if not marks or marks[0].group(1) not in missing:
        return None
    out = {key: value[:marks[0].start()].rstrip()}
    for i, m in enumerate(marks):
        name = m.group(1)
        if name in args or name in out:
            return None
        end = marks[i + 1].start() if i + 1 < len(marks) else len(value)
        out[name] = _piece(props[name], value[m.end():end])
    return out


def _split_json(schema, args, key, value, missing):
    props = schema.get("properties") or {}
    m = next((m for m in _JSON_SPLIT.finditer(value) if m.group(1) in missing), None)
    if m is None:
        return None
    body = re.sub(r'^\\?"\s*,\s*', "", value[m.start():])
    texts = [body]
    try:
        # 多转义了一层：\" → "、\\n → \n
        texts.append(json.loads('"' + body.replace("\r", "\\r").replace("\n", "\\n") + '"'))
    except ValueError:
        pass
    rest = None
    for text in texts:
        text = text.rstrip()
        for tail in ("", "}", '"}', "]}", '"]}'):
            try:
                rest = json.loads("{" + text + tail)
                break
            except ValueError:
                rest = None
        if rest is not None:
            break
    if not isinstance(rest, dict) or not rest or any(k not in props or k in args for k in rest):
        return None
    return {key: value[:m.start()].rstrip(), **rest}


def repair(schema, args):
    """把被吞进某个字符串字段的后续参数切出来还给它们。返回 (修过的 args, 说明列表)；
    只在被切出的字段是格式里有、这次又缺的时候动手，修不好就原样返回。"""
    if not isinstance(args, dict) or not isinstance(schema.get("properties"), dict):
        return args, []
    props = schema["properties"]
    notes = []
    for _ in range(len(props)):
        missing = set(props) - set(args)
        if not missing:
            break
        fixed = None
        for key, value in args.items():
            if not isinstance(value, str):
                continue
            for how, fn in (("参数标签", _split_xml), ("转义 JSON", _split_json)):
                part = fn(schema, args, key, value, missing)
                if part:
                    fixed = (key, how, part)
                    break
            if fixed:
                break
        if not fixed:
            break
        key, how, part = fixed
        moved = [k for k in part if k != key]
        notes.append(f"{key} 里混进了 {'、'.join(moved)}（{how}），已拆开")
        args = {**args, **part}
    return args, notes


def swallow_hint(schema, args):
    """修不好的时候点明：缺的字段名出现在别的字符串字段里，多半是那个字段的结尾写错了。"""
    if not isinstance(args, dict):
        return None
    props = schema.get("properties") or {}
    missing = [k for k in (schema.get("required") or []) if k not in args]
    for key, value in args.items():
        if not isinstance(value, str):
            continue
        hit = [k for k in missing if f'name="{k}"' in value or f'"{k}":' in value or f'\\"{k}\\"' in value]
        if hit:
            names = "、".join(hit)
            return (f"你交的 {key} 里混进了 {names}：{key} 这个参数的结尾写错了（比如写成了 </{key}>，"
                    f"或者把后面的字段写进了 {key} 的字符串里），{names} 被当成了 {key} 的正文，所以显示缺 {names}。"
                    f"{key} 只写它自己的文字，{names} 作为单独的参数，再交一次。")
    return None


# 给模型看的字段名：格式里的 summary 在 submit 工具上叫 overview，交上来再改回 summary。
# 真跑里被吞参数的 5 次（11-23～11-28，两个项目）全是 summary 的结尾写成了 </summary>：
# 这个名字正好是模型平时最常写的标签之一。格式文件、流程、卡、测试都不用改。
MODEL_NAMES = {"summary": "overview"}
_BACK = {v: k for k, v in MODEL_NAMES.items()}


# Claude 的工具参数名只认 ^[a-zA-Z0-9_.-]{1,64}$：格式里有中文键（如 record_note 的 状态、正文）时，
# claude 把整个 submit 工具剔掉，模型只能把结果写在回复里（SCRIBE 12-08～12-09 十次调用全失败，
# haiku、sonnet 都一样）。挂给 claude 的格式把这类键换成英文别名（说明里注明原名），交上来按格式逐层换回。
_ASCII_KEY = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")
ALIAS_HINTS = {"状态": "state", "结果": "result", "种类": "kind", "标题": "title", "正文": "body",
               "依据": "evidence", "出处": "source", "原文": "quote", "把握": "confidence",
               "决定": "decision", "说明": "note", "理由": "reason", "问题": "issue", "建议": "advice"}
_SUB_ONE = ("items", "additionalProperties", "if", "then", "else", "not", "contains")
_SUB_MANY = ("allOf", "anyOf", "oneOf", "prefixItems")


def _walk_keys(schema, seen):
    if not isinstance(schema, dict):
        return
    props = schema.get("properties")
    if isinstance(props, dict):
        for k, v in props.items():
            seen.setdefault(k, None)
            _walk_keys(v, seen)
    for k in _SUB_ONE:
        _walk_keys(schema.get(k), seen)
    for k in _SUB_MANY:
        for v in schema.get(k) or []:
            _walk_keys(v, seen)
    for v in (schema.get("$defs") or {}).values():
        _walk_keys(v, seen)


def ascii_names(schema):
    """格式里所有不合 claude 要求的字段名 → 英文别名（整份格式里唯一，不和已有字段名撞）。没有就是空字典。"""
    seen = {}
    _walk_keys(schema, seen)
    taken = {k for k in seen if _ASCII_KEY.fullmatch(k)}
    out, n = {}, 0
    for k in seen:
        if k in taken:
            continue
        alias = ALIAS_HINTS.get(k)
        while not alias or alias in taken:
            n += 1
            alias = f"f{n}"
        taken.add(alias)
        out[k] = alias
    return out


def _rename_schema(s, names):
    if isinstance(s, list):
        return [_rename_schema(x, names) for x in s]
    if not isinstance(s, dict):
        return s
    out = {}
    for k, v in s.items():
        if k == "properties" and isinstance(v, dict):
            nv = {}
            for pk, pv in v.items():
                pv = _rename_schema(pv, names)
                if pk in names:
                    pv = dict(pv) if isinstance(pv, dict) else {}
                    d = pv.get("description") or ""
                    pv["description"] = (d.rstrip("。") + "。" if d else "") + f"（即「{pk}」字段）"
                nv[names.get(pk, pk)] = pv
            out[k] = nv
        elif k == "required" and isinstance(v, list):
            out[k] = [names.get(x, x) if isinstance(x, str) else x for x in v]
        elif k in ("enum", "const", "default", "examples"):
            out[k] = v
        else:
            out[k] = _rename_schema(v, names)
    return out


def _props_of(schema):
    props = {}
    if not isinstance(schema, dict):
        return props
    for k in ("allOf", "anyOf", "oneOf"):
        for sub in schema.get(k) or []:
            props.update(_props_of(sub))
    for k in ("then", "else"):
        props.update(_props_of(schema.get(k)))
    if isinstance(schema.get("properties"), dict):
        props.update(schema["properties"])
    return props


def _back(schema, value, rev):
    """按格式逐层把别名换回原字段名；原名和别名都交了以原名为准。"""
    if isinstance(value, dict) and isinstance(schema, dict):
        props = _props_of(schema)
        out = {}
        for k, v in value.items():
            orig = rev.get(k)
            name = orig if orig and orig in props and orig not in value else k
            sub = props.get(name)
            if sub is None and isinstance(schema.get("additionalProperties"), dict):
                sub = schema["additionalProperties"]
            out[name] = _back(sub, v, rev)
        return out
    if isinstance(value, list) and isinstance(schema, dict) and isinstance(schema.get("items"), dict):
        return [_back(schema["items"], v, rev) for v in value]
    return value


def model_schema(schema, ascii=False):
    """声明给模型的格式：顶层字段按 MODEL_NAMES 改名（required 跟着改），说明里注明对应的旧名。
    只改顶层；条件规则（if/then）里引用到改名字段的，校验仍按原格式，不影响。
    ascii=True（挂给 claude）：再把各层的中文字段名换成英文别名（见 ascii_names）。"""
    out = _model_schema(schema)
    if ascii:
        names = ascii_names(out)
        if names:
            out = _rename_schema(out, names)
    return out


def _model_schema(schema):
    props = schema.get("properties")
    if not isinstance(props, dict) or not any(k in props for k in MODEL_NAMES):
        return schema
    new_props = {}
    for k, v in props.items():
        if k in MODEL_NAMES and MODEL_NAMES[k] not in props:
            v = dict(v) if isinstance(v, dict) else {}
            v["description"] = ((v.get("description") or "").rstrip("。") + "。" if v.get("description") else "") \
                + f"（任务说明和技能里说的 {k} 就是这个字段）"
            new_props[MODEL_NAMES[k]] = v
        else:
            new_props[k] = v
    out = dict(schema, properties=new_props)
    if isinstance(schema.get("required"), list):
        out["required"] = [MODEL_NAMES[k] if k in MODEL_NAMES and MODEL_NAMES[k] not in props else k
                           for k in schema["required"]]
    return out


def from_model(schema, args, ascii=False):
    """模型交上来的参数 → 格式里的字段名（overview → summary）。模型照技能直接写了 summary 的也收；
    两个都写了以 overview 为准。ascii=True：先把英文别名逐层换回中文原名（见 model_schema）。"""
    props = schema.get("properties") or {}
    if not isinstance(args, dict):
        return args
    if ascii:
        names = ascii_names(_model_schema(schema))
        if names:
            # 嵌套的数组 / 对象写成 JSON 字符串时先解开，才换得到里面的键
            args = coerce(model_schema(schema, ascii=True), args)
            args = _back(_model_schema(schema), args, {v: k for k, v in names.items()})
    out = {}
    for k, v in args.items():
        old = _BACK.get(k)
        if old and old in props and k not in props:
            out[old] = v
        elif k in MODEL_NAMES and k in props and MODEL_NAMES[k] in args:
            continue
        else:
            out[k] = v
    return out


def to_model_text(schema, text, ascii=False):
    """回给模型的错误信息里，字段名换成它看到的名字。ascii=True：中文字段名不在正文里替换
    （会和普通的字撞），在末尾附一行对照。"""
    props = schema.get("properties") or {}
    for old, new in MODEL_NAMES.items():
        if old in props and new not in props:
            text = re.sub(rf"(?<![\w]){old}(?![\w])", new, text)
    if ascii:
        names = {k: v for k, v in ascii_names(_model_schema(schema)).items() if k in text}
        if names:
            text += "\n（字段名对照：" + "，".join(f"{k} 就是 {v}" for k, v in names.items()) + "）"
    return text


class SubmitError(RuntimeError):
    pass


class SubmitChannel:
    """一次调用用一个：临时目录里放格式、结果文件、错误记录。用完 close()。"""

    def __init__(self, schema, max_tries=3):
        self.dir = Path(tempfile.mkdtemp(prefix="wf_submit_"))
        self.schema_path = self.dir / "schema.json"
        self.schema_path.write_text(json.dumps(schema, ensure_ascii=False), encoding="utf-8")
        self.out = self.dir / "result.json"
        self.log = self.dir / "errors.jsonl"
        self.max_tries = max_tries

    def env(self):
        return {"WF_SCHEMA": str(self.schema_path), "WF_OUT": str(self.out),
                "WF_LOG": str(self.log), "WF_MAX_TRIES": str(self.max_tries)}

    def claude_args(self, extra=None):
        """claude -p 用：挂提交工具这个 MCP 服务（extra 里可以再加别的，如 gsb 探针）。"""
        # WF_ASCII_KEYS：claude 不收中文参数名，提交工具改用英文别名（见 model_schema）
        cfg = {"mcpServers": {"wf": {"command": sys.executable, "args": [str(SERVER)],
                                     "env": {**self.env(), "WF_ASCII_KEYS": "1"}}, **(extra or {})}}
        return ["--strict-mcp-config", "--mcp-config", json.dumps(cfg, ensure_ascii=False)]

    def goose_extension(self):
        """goose run --with-extension 用：「名字:环境变量… 命令」（路径都是临时目录，没有空格）。"""
        envs = " ".join(f"{k}={v}" for k, v in self.env().items())
        return f"wf_submit:{envs} {sys.executable} {SERVER}"

    def run(self, cmd, cwd, env, stdin_text, timeout, label, grace=0):
        """跑 cmd；结果文件一出现就结束进程组。返回 (结果 dict 或 None, 进程输出)。

        grace：结果出现后再等进程自己退出的秒数。claude -p --output-format json 只在退出时打印
        本次的费用和用量，立刻杀掉就拿不到；记账要用时给个 30 左右，等不到照样杀。"""
        t0 = time.time()
        with tempfile.TemporaryFile("w+", encoding="utf-8") as so, \
                tempfile.TemporaryFile("w+", encoding="utf-8") as se:
            proc = subprocess.Popen(cmd, cwd=str(cwd), env=env,
                                    stdin=subprocess.PIPE if stdin_text is not None else subprocess.DEVNULL,
                                    stdout=so, stderr=se, text=True, encoding="utf-8",
                                    errors="replace", start_new_session=True)
            if stdin_text is not None:
                try:
                    proc.stdin.write(stdin_text)
                    proc.stdin.close()
                except BrokenPipeError:
                    pass
            done = False
            while True:
                if self.out.exists():
                    done = True
                    time.sleep(0.3)        # 让工具把「已提交」回完，进程退不退都收
                    end = time.time() + grace
                    while proc.poll() is None and time.time() < end:
                        time.sleep(0.2)
                    break
                if proc.poll() is not None:
                    break
                if time.time() - t0 > timeout:
                    _kill(proc)
                    raise SubmitError(f"{label} 超过 {timeout} 秒没有提交")
                time.sleep(0.2)
            if proc.poll() is None:
                _kill(proc)
            so.seek(0)
            se.seek(0)
            self.stdout = so.read()          # 完整的标准输出：记账要从 claude 的最终 JSON 里读费用
            output = self.stdout[-20000:] + ("\n[stderr]\n" + se.read()[-4000:])
        if done or self.out.exists():
            return json.loads(self.out.read_text(encoding="utf-8")), output
        return None, output

    def errors(self):
        """模型交错过的记录：[{"try", "errors", "arguments"}…]"""
        if not self.log.is_file():
            return []
        return [json.loads(x) for x in self.log.read_text(encoding="utf-8").splitlines() if x.strip()]

    def close(self):
        # 交错过的，把每次交的参数和错误留一份（临时目录马上要删）：以后再出「连错三次」能看到它到底交了什么
        # （JSON 被截断？数组写成了字符串？交成了一项？）。目录 data/submit_fails，WF_SUBMIT_FAILS 可改，空串不留
        keep = os.environ.get("WF_SUBMIT_FAILS", str(ROOT / "data" / "submit_fails"))
        if keep and self.log.is_file():
            try:
                d = Path(keep)
                d.mkdir(parents=True, exist_ok=True)
                rows = []
                for row in self.errors():
                    a = json.dumps(row.get("arguments"), ensure_ascii=False)
                    rows.append(dict(row, arguments=row.get("arguments") if len(a) <= 50000 else a[:50000] + "…（已截断）",
                                     submitted=self.out.exists()))
                name = time.strftime("%Y%m%d-%H%M%S") + "_" + self.dir.name + ".jsonl"
                (d / name).write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
            except (OSError, ValueError):
                pass
        shutil.rmtree(self.dir, ignore_errors=True)


def _kill(proc):
    try:
        os.killpg(proc.pid, signal.SIGTERM)
        try:
            proc.wait(5)
        except subprocess.TimeoutExpired:
            os.killpg(proc.pid, signal.SIGKILL)
            proc.wait(5)
    except ProcessLookupError:
        pass
