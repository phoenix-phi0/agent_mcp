# -*- coding: utf-8 -*-
"""前端提交：服务端回 error 时恢复输入、不关浮层（kg_v4 F2）。

    cd /workspace/agent_mcp && .venv/bin/python tests/gen/test_form_keep_on_error.py

templates/frontend/app.js.j2 的 submitTo 先 snapshot、再 clearFields 清空输入、
再发请求。服务端回了带 error 的结果（409 用户名已存在、400 校验不过）时，
以前照样当成功：输入不恢复，closeAfter 时还关浮层，用户填的内容全丢了。
现在：结果里有 error 时和抛异常一样调 restore() 恢复输入、不关浮层；
没有 error 时照旧（清空、成功才关浮层）。错误提示由 applyResponse 显示
一次，submitTo 不再重复弹。先清空再发请求的顺序不变。

返工：响应同时带 error 和 overlay: null 时，applyResponse 先关了浮层，
submitTo 再恢复输入也晚了——浮层已经关了。现在 _submitTo 在带 error
的响应上先拿掉 overlay 键再调 applyResponse，浮层保持打开，closeAfter
为 true 也不关；overlay 是名字时也不切换，留在当前浮层里改了重试；
错误提示仍只显示一次。

node 行为：从编译产物里切出 submitTo / _submitTo / applyResponse /
snapshot / clearFields / echoInput / closeOverlay 的真实现（不是替身），
只把外围的 ref、postTo、showNotice 等桩掉，核对五种返回下的表单与浮层。
"""
import json
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from tools.ui import compile_ui    # noqa: E402

passed = failed = 0


def check(msg, ok, extra=""):
    global passed, failed
    if ok:
        passed += 1
    else:
        failed += 1
    print(("  ✓ " if ok else "  ✗ ") + msg + ("" if ok else " :: " + str(extra)[:300]))


UI = ("界面 自定义 用户管理\n"
      "  浮层 新建用户\n"
      "    字段 用户名 文本 用户名\n"
      "    动作 save 提交 远程 关闭 清空 保存\n"
      "  结束\n"
      "结束\n")


def build():
    r = compile_ui(UI, backend="vue", options={"endpoints": {"save": "/save"}})
    assert not r.get("issues"), r.get("issues")
    return r["result"]["files"]["app.js"]


js = build()

print("一、编译产物：接线")
check("浮层里的保存按钮调 submitTo('save', true)（远程 关闭）",
      "submitTo('save', true)" in js)
check("clears 里 save 管 用户名", '"save": ["用户名"]' in js)
check("submitTo 里有 error 分支：恢复输入后返回", "if (r && r.error)" in js
      and "restore();" in js)
check("_submitTo 把服务端响应返回给 submitTo 判断",
      "return resp;" in js[js.find("    async function _submitTo(name, drop, payload, withFiles) {"):
                           js.find("    async function _submitTo(name, drop, payload, withFiles) {") + 800])
check("没有 error 时才关浮层（closeAfter 在 error 分支之后）",
      js.find("if (r && r.error)") < js.find("if (closeAfter) closeOverlay();"))


def slice_fn(text, start_marker):
    """从 start_marker 起切出一个完整的函数定义（按花括号配对，跳过字符串与注释）。"""
    i = text.find(start_marker)
    assert i >= 0, start_marker
    j = text.find("{", i)
    depth = 0
    k = j
    s = d = t = lc = bc = False
    esc = False
    while k < len(text):
        c = text[k]
        n = text[k + 1] if k + 1 < len(text) else ""
        if lc:
            if c == "\n":
                lc = False
        elif bc:
            if c == "*" and n == "/":
                bc = False
                k += 1
        elif s:
            if esc:
                esc = False
            elif c == "\\":
                esc = True
            elif c == "'":
                s = False
        elif d:
            if esc:
                esc = False
            elif c == "\\":
                esc = True
            elif c == '"':
                d = False
        elif t:
            if esc:
                esc = False
            elif c == "\\":
                esc = True
            elif c == "`":
                t = False
        else:
            if c == "/" and n == "/":
                lc = True
            elif c == "/" and n == "*":
                bc = True
            elif c == "'":
                s = True
            elif c == '"':
                d = True
            elif c == "`":
                t = True
            elif c == "{":
                depth += 1
            elif c == "}":
                depth -= 1
                if depth == 0:
                    return text[i:k + 1]
        k += 1
    raise AssertionError("unbalanced " + start_marker)


def const_src(text, name):
    """切出 `const <name> = <字面量>;` 这一整行。"""
    i = text.find("const %s = " % name)
    assert i >= 0, name
    j = text.find("=", i) + 1
    while text[j] in " \t":
        j += 1
    assert text[j] in "{[", name
    open_c, close_c = text[j], ("}" if text[j] == "{" else "]")
    depth = 0
    k = j
    s = d = False
    esc = False
    while k < len(text):
        c = text[k]
        if s:
            if esc:
                esc = False
            elif c == "\\":
                esc = True
            elif c == "'":
                s = False
        elif d:
            if esc:
                esc = False
            elif c == "\\":
                esc = True
            elif c == '"':
                d = False
        else:
            if c == "'":
                s = True
            elif c == '"':
                d = True
            elif c == open_c:
                depth += 1
            elif c == close_c:
                depth -= 1
                if depth == 0:
                    return text[i:k + 1]
        k += 1
    raise AssertionError("unbalanced const " + name)


node = shutil.which("node") or "/usr/local/bin/node"
if not (node and Path(node).exists()):
    print("  - 没有 node，跳过行为检查")
else:
    print("二、node：五种返回下的表单与浮层")
    pieces = []
    for name in ("screens", "blank", "clears", "echoes", "screenStream", "endpoints"):
        pieces.append(const_src(js, name))
    for marker in ("    function snapshot(name) {",
                   "    function echoInput(name) {",
                   "    function clearFields(name) {",
                   "    function applyResponse(resp) {",
                   "    function closeOverlay() {",
                   "    async function submitTo(name, closeAfter) {",
                   "    async function _submitTo(name, drop, payload, withFiles) {"):
        pieces.append(slice_fn(js, marker))
    harness = (
        "const ref = v => ({ value: v });\n"
        "const computed = fn => ({ get value() { return fn(); } });\n"
        "const Vue = { nextTick: fn => { try { fn(); } catch (e) {} } };\n"
        "const document = { querySelector: () => null, querySelectorAll: () => [] };\n"
        + "\n".join(pieces) + "\n"
        "const route = ref(screens[0].name);\n"
        "const params = ref({});\n"
        "const forms = ref(JSON.parse(JSON.stringify(blank)));\n"
        "const current = computed(() => screens.find(s => s.name === route.value) || screens[0]);\n"
        "const form = computed(() => forms.value[current.value.name] || {});\n"
        "const inflight = ref({});\n"
        "const shared = ref({});\n"
        "const lists = ref({});\n"
        "const notice = ref(null);\n"
        "let overlayBase = null;\n"
        "const openOverlay = ref(null);\n"
        "const myStream = () => screenStream[current.value.name] || '';\n"
        "const notices = [];\n"
        "const posts = [];\n"
        "const goCalls = [];\n"
        "let scripted = null;\n"
        "const showNotice = (m, k) => notices.push([m, k]);\n"
        "const pushMessages = (s, ms) => {};\n"
        "const go = (...a) => goCalls.push(a);\n"
        "const followGo = () => {};\n"
        "const showOverlay = n => { openOverlay.value = n; };\n"
        "const fillForm = (s, r) => {};\n"
        "const postTo = async (u, p) => {\n"
        "  posts.push([u, p, forms.value[current.value.name]['用户名']]);\n"
        "  if (scripted.throw) throw new Error(scripted.throw);\n"
        "  return scripted.resp;\n"
        "};\n"
        "async function scenario(resp, throwMsg) {\n"
        "  forms.value = JSON.parse(JSON.stringify(blank));\n"
        "  forms.value[current.value.name]['用户名'] = '小明';\n"
        "  openOverlay.value = '新建用户';\n"
        "  notices.length = 0; posts.length = 0; goCalls.length = 0;\n"
        "  scripted = throwMsg ? { throw: throwMsg } : { resp };\n"
        "  await submitTo('save', true);\n"
        "  return { user: forms.value[current.value.name]['用户名'],\n"
        "           overlay: openOverlay.value,\n"
        "           notices: JSON.parse(JSON.stringify(notices)),\n"
        "           posts: JSON.parse(JSON.stringify(posts)),\n"
        "           inflight: { ...inflight.value } };\n"
        "}\n"
        "(async () => {\n"
        "  const out = {};\n"
        "  out.err = await scenario({ error: '用户名已存在' });\n"
        "  out.errNull = await scenario({ error: '用户名已存在', overlay: null });\n"
        "  out.errOther = await scenario({ error: '用户名已存在', overlay: '新建用户' });\n"
        "  out.ok = await scenario({ ok: true });\n"
        "  out.exc = await scenario(null, '网络断了');\n"
        "  console.log(JSON.stringify(out));\n"
        "})();\n")
    tmp = Path(tempfile.mkdtemp(prefix="k73ui_"))
    try:
        f = tmp / "app_check.js"
        f.write_text(harness, encoding="utf-8")
        p = subprocess.run([node, "--check", str(f)], capture_output=True, text=True, timeout=30)
        check("切出来的函数拼起来能过 node --check", p.returncode == 0, p.stderr[-200:])
        p = subprocess.run([node, str(f)], capture_output=True, text=True, timeout=30)
        try:
            out = json.loads(p.stdout.strip().splitlines()[-1])
        except Exception:
            out = {"错误": (p.stdout + p.stderr)[-400:]}
        err, ok, exc = out.get("err", {}), out.get("ok", {}), out.get("exc", {})
        check("服务端回 error：输入恢复成提交前的样子", err.get("user") == "小明", out.get("错误", err))
        check("服务端回 error：浮层没关（还能改了重试）", err.get("overlay") == "新建用户", err)
        check("服务端回 error：提示只弹一次", err.get("notices") == [["用户名已存在", "no"]], err)
        errNull = out.get("errNull", {})
        check("服务端回 error + overlay: null：输入恢复成提交前的样子", errNull.get("user") == "小明", errNull)
        check("服务端回 error + overlay: null：浮层没关（closeAfter 也不关）", errNull.get("overlay") == "新建用户", errNull)
        check("服务端回 error + overlay: null：提示只弹一次", errNull.get("notices") == [["用户名已存在", "no"]], errNull)
        errOther = out.get("errOther", {})
        check("服务端回 error + overlay: 名字：浮层不切换、留在当前浮层", errOther.get("overlay") == "新建用户", errOther)
        check("服务端回 error + overlay: 名字：输入恢复、提示只弹一次", errOther.get("user") == "小明" and errOther.get("notices") == [["用户名已存在", "no"]], errOther)
        check("服务端回 error：发出去的还是提交前的内容",
              err.get("posts") and err["posts"][0][1] == {"action": "save", "form": {"用户名": "小明"}}, err)
        check("服务端回 error：发请求时输入已经先清空了（顺序不变）",
              err.get("posts") and err["posts"][0][2] == "", err)
        check("成功：输入清空", ok.get("user") == "", ok)
        check("成功：浮层关了", ok.get("overlay") is None, ok)
        check("成功：不弹错误提示", ok.get("notices") == [], ok)
        check("抛异常：输入恢复（旧行为不变）", exc.get("user") == "小明", exc)
        check("抛异常：浮层没关（旧行为不变）", exc.get("overlay") == "新建用户", exc)
        check("抛异常：提示一次", len(exc.get("notices", [])) == 1, exc)
        check("五轮跑完 inflight 都清掉了（不锁按钮）",
              err.get("inflight") == {} and ok.get("inflight") == {}
              and exc.get("inflight") == {} and errNull.get("inflight") == {}
              and errOther.get("inflight") == {},
              (err, ok, exc, errNull, errOther))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

print(f"\n通过 {passed}，失败 {failed}")
sys.exit(1 if failed else 0)


