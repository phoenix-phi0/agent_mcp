import sys as _sys, pathlib as _pl
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[2]))  # 项目根，run_all 不设 PYTHONPATH
"""前端检查的机器指令（scripts/cmd/fe_tools.py）：在 data/tmp 下造一个有毛病的小站，真起 Chromium 跑。

1. scan：控制台报错、接口 404、图片 404、横向滚动条、文字被截掉、超出右边界、残留（undefined、{{x}}）、
   死链、外部请求被挡；登录后才能看的页面先登录；每页每个宽度一张截图；最后一行摘要，全量在 scan.json。
   没毛病的页面不报；起不来、base_url 不是本机、目录不在允许的地方：退出码 2。
2. interact：跑 fe_check/interact/ 下的脚本，check 的通过/失败、出错时截图、结果写 interact.json。
3. verify：问题清单的依据（scan#编号、interact:脚本、截图、文件:行）对得上的不报，对不上的列出来。
4. 命令表：fe_scan / fe_interact / fe_verify 给 workflow 放行。
没装 playwright（/opt/kg_pw_venv 不在）时跳过真跑的部分。
"""
import json
import os
import shutil
import socket
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PW = os.environ.get("FE_PW_PYTHON") or "/opt/kg_pw_venv/bin/python"
TOOL = ROOT / "scripts" / "cmd" / "fe_tools.py"


def check(cond, msg):
    if not cond:
        raise AssertionError(msg)
    print('  ✓', msg)


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


PAGE_BAD = """<!doctype html><html><head><meta charset="utf-8"><title>坏页面</title></head><body>
<h1>新闻</h1>
<div style="width:1500px;background:#eee">这一块写死了 1500px 宽</div>
<div id="box" style="width:120px;overflow:hidden;white-space:nowrap">这是一段很长很长很长很长很长很长的标题文字</div>
<p>价格：undefined 元，欢迎 {{user.name}}</p>
<img src="/missing.png" alt="">
<a href="/nope.html">坏链接</a> <a href="/ok.html">好链接</a>
<script src="https://cdn.example.com/x.js"></script>
<script>fetch('/api/data').then(r => r.status); console.error('boom 加载失败');</script>
</body></html>"""
PAGE_OK = """<!doctype html><html lang="zh"><head><meta charset="utf-8"><title>好页面</title>
<meta name="viewport" content="width=device-width,initial-scale=1"></head><body><main><h1>你好</h1><p>正常的内容。</p></main></body></html>"""
PAGE_LOGIN = """<!doctype html><html><head><meta charset="utf-8"><title>登录</title></head><body>
<form onsubmit="event.preventDefault(); document.cookie='u='+document.getElementById('u').value+';path=/'; location.href='/admin.html'">
<input id="u"><input id="p" type="password"><button id="go">登录</button></form></body></html>"""
PAGE_ADMIN = """<!doctype html><html><head><meta charset="utf-8"><title>后台</title></head><body>
<div id="who"></div><button id="save">保存</button><div id="msg"></div>
<script>
if (!document.cookie.includes('u=')) location.href = '/login.html';
document.getElementById('who').textContent = '当前：' + document.cookie;
document.getElementById('save').onclick = () => {};      // 点了没有任何反馈
</script></body></html>"""
INTERACT = """
def run(page, ctx):
    ctx.login('管理员')
    ctx.go('/admin.html')
    ctx.check(page.locator('#who').inner_text().startswith('当前'), '登录后顶上显示当前用户')
    page.click('#save')
    page.wait_for_timeout(300)
    ctx.check(page.locator('#msg').inner_text().strip() != '', '点保存以后要有提示')
    ctx.shot('点完保存')
"""
INTERACT_BROKEN = "def run(page, ctx):\n    ctx.go('/ok.html')\n    page.click('#not-there', timeout=1000)\n"


def make_site(d, port):
    (d / "fe_check" / "interact").mkdir(parents=True)
    site = d / "site"
    site.mkdir()
    for name, html in (("bad.html", PAGE_BAD), ("ok.html", PAGE_OK), ("login.html", PAGE_LOGIN),
                       ("admin.html", PAGE_ADMIN)):
        (site / name).write_text(html, encoding="utf-8")
    sh = d / "fe_check" / "serve.sh"
    sh.write_text(f"""#!/bin/bash
cd "$(dirname "$0")/.."
case "$1" in
  start) (setsid python3 -m http.server {port} --bind 127.0.0.1 --directory site > fe_check/server.log 2>&1 & echo $! > fe_check/server.pid) ;;
  stop) [ -f fe_check/server.pid ] && kill -TERM -"$(cat fe_check/server.pid)" 2>/dev/null; rm -f fe_check/server.pid ;;
esac
""", encoding="utf-8")
    sh.chmod(0o755)
    (d / "fe_check" / "interact" / "save.py").write_text(INTERACT, encoding="utf-8")
    (d / "fe_check" / "interact" / "broken.py").write_text(INTERACT_BROKEN, encoding="utf-8")
    return {"base_url": f"http://127.0.0.1:{port}/",
            "login": {"path": "/login.html", "user": "#u", "password": "#p", "submit": "#go", "success": "#who"},
            "accounts": {"管理员": {"user": "admin_test", "password": "fake-pass-1"}},
            "pages": [{"name": "坏页面", "path": "/bad.html", "role": ""},
                      {"name": "好页面", "path": "/ok.html", "role": "", "ready": "main h1"},
                      {"name": "后台", "path": "/admin.html", "role": "管理员", "ready": "#who"}],
            "residue": []}


def run_tool(*args):
    r = subprocess.run([PW, str(TOOL), *args], capture_output=True, text=True, timeout=300)
    last = (r.stdout.strip().splitlines() or ["{}"])[-1]
    try:
        return r.returncode, json.loads(last), r.stdout + r.stderr
    except ValueError:
        return r.returncode, {}, r.stdout + r.stderr


def test_table():
    t = json.loads((ROOT / "tools" / "cmd_table.json").read_text(encoding="utf-8"))
    cmds = {c["name"]: c for c in t["commands"]}
    allow = t["callers"]["workflow"]["allow"]
    for n in ("fe_serve", "fe_scan", "fe_interact", "fe_verify"):
        check(n in cmds and n in allow and "fe_tools.py" in cmds[n]["steps"][0], f"命令表有 {n}，workflow 放行")
    check(cmds["fe_scan"]["params"]["dir"]["roots"] == ["/workspace/agent_mcp/workflow_demo/work",
                                                       "/workspace/agent_mcp/data/tmp"],
          "fe_scan 的目录只能在 workflow_demo/work 或 data/tmp 下")


def test_real():
    if not Path(PW).is_file():
        print("  - 跳过真跑：没有装了 playwright 的 python（FE_PW_PYTHON 或 /opt/kg_pw_venv）")
        return
    tmp = Path(tempfile.mkdtemp(prefix="fe_tools_", dir=ROOT / "data" / "tmp"))
    try:
        port = free_port()
        site = make_site(tmp, port)
        code, res, raw = run_tool("scan", str(tmp), json.dumps(site, ensure_ascii=False), "390,1280")
        check(code == 1 and res.get("ok"), f"scan：发现问题，退出码 1（{raw[-300:] if code != 1 else ''}）")
        probs = res["problems"]
        bad = [p for p in probs if p["page"] == "坏页面"]
        txt = json.dumps(bad, ensure_ascii=False)
        check("boom 加载失败" in txt, "控制台报错")
        check("404 GET" in txt and "/api/data" in txt and "/missing.png" in txt, "接口 404、图片 404")
        check(any("横向滚动条" in p["what"] for p in bad), "横向滚动条")
        check(any(p["kind"] == "布局" and "文字被截掉" in p["what"] and "#box" in p["where"] for p in bad), "文字被截掉（带选择器）")
        check(any("超出右边界" in p["what"] for p in bad), "超出右边界")
        check(any("undefined" in p["what"] for p in bad) and any("{{user.name}}" in p["what"] for p in bad),
              "残留：undefined、{{user.name}}")
        check(any("死链 404" in p["what"] and "nope.html" in p["what"] for p in probs)
              and not any("ok.html" in p["what"] and "死链" in p["what"] for p in probs), "死链只报坏的那个")
        check(any("cdn.example.com" in p["what"] for p in probs), "外部请求被挡掉并记下来（测试不访问外网）")
        check(not [p for p in probs if p["page"] == "好页面" and p["kind"] in ("运行错误", "布局", "文字")],
              "没毛病的页面不报运行错误、布局、文字")
        check(not [p for p in probs if p["page"] == "（登录）"] and any(r["page"] == "后台" for r in json.loads(
            (tmp / "fe_check" / "scan.json").read_text(encoding="utf-8"))["rows"]), "要登录的页面：先登录再看")
        shots = res["shots"]
        check(len(shots) == 6 and all((tmp / s).is_file() for s in shots), "每页每个宽度一张截图（3 页 × 2 宽度）")
        check((tmp / "fe_check" / "scan.json").is_file() and res["file"] == "fe_check/scan.json", "全量写进 scan.json")
        check(not (tmp / "fe_check" / "server.pid").exists(), "跑完把服务停了")
        if res.get("axe"):
            check(any(p["kind"] == "可访问性" for p in probs), "装了 axe：扫出可访问性问题（img 没有替代文字等）")

        code, res, raw = run_tool("interact", str(tmp), json.dumps(site, ensure_ascii=False))
        rows = {Path(r["script"]).stem: r for r in res.get("results", [])}
        check(code == 1 and rows["save"]["passed"] == 1 and rows["save"]["failed"] == 1
              and any("要有提示" in c["msg"] and not c["ok"] for c in rows["save"]["checks"]),
              f"interact：登录后的检查通过、点保存没反馈判失败（{raw[-300:] if code != 1 else ''}）")
        check(rows["broken"]["error"] and rows["broken"]["shots"], "脚本出错：记下错误，截一张出错时的图")
        check((tmp / "fe_check" / "interact.json").is_file(), "结果写进 interact.json")

        scan_p = json.loads((tmp / "fe_check" / "scan.json").read_text(encoding="utf-8"))["problems"]
        boom = next(p for p in scan_p if "boom" in p["what"])
        rec = {"findings": [
            {"title": "控制台报错", "依据": [{"出处": f"scan#{boom['id']}", "原文": "boom 加载失败"},
                                       {"出处": shots[0], "原文": "截图"}]},
            {"title": "保存没反馈", "依据": [{"出处": "interact:save", "原文": "点保存以后要有提示"},
                                       {"出处": "site/admin.html:6", "原文": "onclick = () => {}"}]}]}
        code, res, raw = run_tool("verify", str(tmp), json.dumps(rec, ensure_ascii=False))
        check(code == 0 and res["checked"] == 4 and res["bad"] == [], "verify：四种出处都对得上")
        rec["findings"][0]["依据"][0]["原文"] = "瞎编的报错"
        rec["findings"][1]["依据"][1]["出处"] = "site/admin.html:1"
        rec["findings"][1]["依据"].append({"出处": "fe_check/shots/没有.png", "原文": "x"})
        code, res, raw = run_tool("verify", str(tmp), json.dumps(rec, ensure_ascii=False))
        check(code == 1 and len(res["bad"]) == 3, "verify：原文对不上、行号不对、截图不在，都列出来")

        # 流程里的用法：先 serve start，一页一次 scan、一个脚本一次 interact，最后 serve stop
        code, res, raw = run_tool("serve", str(tmp), "start", json.dumps(site, ensure_ascii=False))
        check(code == 0 and res["started"] and (tmp / "fe_check" / "server.pid").is_file(), f"serve start：起来了（{raw[-200:]}）")
        before = json.loads((tmp / "fe_check" / "scan.json").read_text(encoding="utf-8"))
        n_bad = len([p for p in before["problems"] if p["page"] == "坏页面"])
        code, res, raw = run_tool("scan", str(tmp), json.dumps(site, ensure_ascii=False), "390,1280", "坏页面")
        after = json.loads((tmp / "fe_check" / "scan.json").read_text(encoding="utf-8"))
        ids = [p["id"] for p in after["problems"]]
        check(code == 1 and res["pages"] == ["坏页面"] and len(ids) == len(set(ids))
              and any(p["page"] == "后台" for p in after["rows"])
              and len([p for p in after["problems"] if p["page"] == "坏页面"]) == n_bad,
              "只巡检一页：并进 scan.json，换掉这一页上次的，别的页留着，编号不重复")
        check((tmp / "fe_check" / "server.pid").is_file(), "服务是外面起的：scan 用完不停")
        code, res, _ = run_tool("scan", str(tmp), json.dumps(site, ensure_ascii=False), "390", "没这页")
        check(code == 2 and "没有" in res["error"], "页面名不在 pages 里：报错")
        code, res, _ = run_tool("interact", str(tmp), json.dumps(site, ensure_ascii=False), "save")
        inter = json.loads((tmp / "fe_check" / "interact.json").read_text(encoding="utf-8"))["results"]
        check(len(res["results"]) == 1 and {Path(r["script"]).stem for r in inter} == {"save", "broken"},
              "一次跑一个脚本：interact.json 里换掉这个脚本的结果，另一个留着")
        code, res, _ = run_tool("serve", str(tmp), "stop")
        check(code == 0 and not (tmp / "fe_check" / "server.pid").exists(), "serve stop：停了")

        site2 = dict(site, base_url="http://example.com/")
        code, res, _ = run_tool("scan", str(tmp), json.dumps(site2))
        check(code == 2 and "本机" in res["error"], "base_url 不是本机：拒绝")
        code, res, _ = run_tool("scan", "/etc", json.dumps(site))
        check(code == 2 and "目录" in res["error"], "目录不在 workflow_demo/work、data/tmp 下：拒绝")
        (tmp / "fe_check" / "serve.sh").unlink()
        code, res, _ = run_tool("scan", str(tmp), json.dumps(site))
        check(code == 2 and "serve.sh" in res["error"], "没有 serve.sh：说清楚，退出码 2")
    finally:
        subprocess.run(["bash", "-c", f"[ -f {tmp}/fe_check/server.pid ] && kill -TERM -$(cat {tmp}/fe_check/server.pid)"],
                       capture_output=True)
        shutil.rmtree(tmp, ignore_errors=True)


def run():
    for t in (test_table, test_real):
        print(t.__name__)
        t()
    print("fe tools passed")


if __name__ == "__main__":
    run()
