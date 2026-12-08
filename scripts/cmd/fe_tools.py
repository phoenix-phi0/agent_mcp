# -*- coding: utf-8 -*-
"""前端检查用的机器指令（fe_check.wf 的指令节点调，也给交互检查的工程师直接调）。

    fe_tools.py serve    <dir> start|stop [site_json]       起停本机副本（start 等 base_url 能打开）
    fe_tools.py scan     <dir> <site_json> [viewports] [页面名]   机器巡检：每页 × 每个宽度；给页面名只巡检这一页，并进 scan.json
    fe_tools.py interact <dir> <site_json> [script]         跑 fe_check/interact/ 下的交互脚本（不给 script 就全跑）
    fe_tools.py verify   <dir> <record_json>                抽查问题清单里每条依据的出处对不对得上

流程里先 serve start，再一页一次 scan、一个脚本一次 interact（每次都在命令时限 170 秒内），最后 serve stop：
服务已经起着时 scan / interact 直接用，不重复起、用完也不停。serve.sh start 只管起服务要快，
准备数据（建库、灌假数据、建测试账号）放在 serve.sh prepare 里，摸底那一步跑一次。

<dir> 是站点所在目录（workflow_demo/work 或 data/tmp 下），检查用的东西都放在 <dir>/fe_check/：
    serve.sh   start|stop：起停本机副本（摸底那一步写）。这里的指令只调这个固定名字的脚本
    shots/     截图（scan 写；interact 失败时也截）
    scan.json  巡检全量结果（最后一行只放摘要，全量在这里）
    interact/  交互脚本（交互检查那一步写），interact.json 是最近一次的结果

<site_json> 是摸底结果（fe_survey 格式）的 JSON：base_url、login、accounts、pages、residue。
    login 为 null 表示不用登录；pages 的 role 对应 accounts 里的账号，空串或「游客」不登录。

最后一行是 JSON。退出码：0 没发现问题，1 发现了问题（或交互脚本有失败、依据对不上），2 出错（起不来、参数不对）。
只访问 base_url 所在的本机地址；页面上指向别的主机的请求不发（挡掉，记一笔），死链也只查同源。
"""
import glob
import json
import os
import re
import runpy
import subprocess
import sys
import time
import traceback
from pathlib import Path
from urllib.parse import urljoin, urlparse

WORK_ROOTS = ("/workspace/agent_mcp/workflow_demo/work", "/workspace/agent_mcp/data/tmp")
AXE = os.environ.get("FE_AXE") or "/workspace/agent_mcp/data/tmp/fe_vendor/node_modules/axe-core/axe.min.js"
DEFAULT_RESIDUE = [r"\{\{\s*[\w.]+\s*\}\}", r"\bundefined\b", r"\bNaN\b", r"\[object Object\]"]
LOCAL_HOSTS = ("127.0.0.1", "localhost", "::1")
MAX_PROBLEMS = 200


def out(obj, code):
    print(json.dumps(obj, ensure_ascii=False))
    sys.exit(code)


def fail(msg):
    out({"ok": False, "error": msg}, 2)


def check_dir(d):
    p = Path(d).resolve()
    if not any(str(p) == r or str(p).startswith(r + "/") for r in WORK_ROOTS) or not p.is_dir():
        fail(f"目录要在 {' 或 '.join(WORK_ROOTS)} 下，而且存在：{d}")
    return p


def load_site(text):
    try:
        site = json.loads(text)
    except ValueError as e:
        fail(f"site_json 不是 JSON：{e}")
    if not isinstance(site, dict):
        fail("site_json 要是对象")
    base = site.get("base_url") or ""
    u = urlparse(base)
    if u.scheme not in ("http", "https") or u.hostname not in LOCAL_HOSTS:
        fail(f"base_url 只能是本机地址（127.0.0.1 / localhost）：{base!r}")
    pages = site.get("pages")
    if not isinstance(pages, list) or not pages:
        fail("pages 要是非空列表")
    for p in pages:
        if not isinstance(p, dict) or not isinstance(p.get("name"), str) or not isinstance(p.get("path"), str):
            fail("pages 每项要有 name 和 path")
    return site


def slug(s):
    return re.sub(r"[^\w\-]+", "_", s, flags=re.UNICODE).strip("_")[:60] or "page"


# ---------------------------------------------------------------- 起停
class Server:
    def __init__(self, d, base):
        self.d, self.base, self.started = d, base, False

    def __enter__(self):
        sh = self.d / "fe_check" / "serve.sh"
        if not sh.is_file():
            raise RuntimeError("没有 fe_check/serve.sh（摸底那一步要写好它）")
        if self.up():
            return self              # 已经起着（交互检查的工程师自己起的）：用完也不停
        r = subprocess.run(["bash", str(sh), "start"], cwd=self.d, capture_output=True, text=True, timeout=300)
        if r.returncode != 0:
            raise RuntimeError(f"serve.sh start 退出码 {r.returncode}：{(r.stdout + r.stderr)[-600:]}")
        self.started = True
        end = time.time() + 90
        while time.time() < end:
            if self.up():
                return self
            time.sleep(0.5)
        raise RuntimeError(f"serve.sh start 之后 90 秒 {self.base} 还打不开")

    def up(self):
        import urllib.request
        try:
            urllib.request.urlopen(self.base, timeout=2)
            return True
        except Exception as e:
            return hasattr(e, "code")        # 有 HTTP 状态码（401、404…）也算起来了

    def __exit__(self, *a):
        if self.started:
            subprocess.run(["bash", str(self.d / "fe_check" / "serve.sh"), "stop"], cwd=self.d,
                           capture_output=True, text=True, timeout=120)


# ---------------------------------------------------------------- 浏览器
def same_origin(url, base):
    a, b = urlparse(url), urlparse(base)
    return (a.scheme, a.hostname, a.port) == (b.scheme, b.hostname, b.port)


def guard(context, base, blocked):
    """只放行本机副本的请求；别的主机（统计、字体、CDN、外部接口）挡掉并记下来。"""
    def handler(route):
        url = route.request.url
        if same_origin(url, base) or url.startswith(("data:", "blob:", "about:")):
            route.continue_()
        else:
            blocked.append(url[:200])
            route.abort()
    context.route("**/*", handler)


def login(page, site, role):
    lg, acc = site.get("login"), (site.get("accounts") or {})
    if not role or role == "游客" or not lg:
        return
    a = acc.get(role)
    if not isinstance(a, dict):
        raise RuntimeError(f"accounts 里没有角色 {role}")
    page.goto(urljoin(site["base_url"], lg.get("path") or "/"), wait_until="domcontentloaded")
    page.wait_for_selector(lg["user"], timeout=20000)
    page.fill(lg["user"], a["user"])
    page.fill(lg["password"], a["password"])
    page.click(lg["submit"])
    if lg.get("success"):
        page.wait_for_selector(lg["success"], timeout=20000)
    else:
        page.wait_for_load_state("networkidle", timeout=20000)


PROBE_JS = r"""
(maxItems) => {
  const vw = document.documentElement.clientWidth;
  const out = {hscroll: document.documentElement.scrollWidth > vw + 1, scrollWidth: document.documentElement.scrollWidth,
               viewport: vw, clipped: [], offscreen: [], text: document.body ? document.body.innerText : ''};
  const path = (el) => {
    const parts = [];
    while (el && el.nodeType === 1 && parts.length < 4) {
      let s = el.tagName.toLowerCase();
      if (el.id) { s += '#' + el.id; parts.unshift(s); break; }
      const cls = (el.className && typeof el.className === 'string') ? el.className.trim().split(/\s+/).slice(0, 2) : [];
      if (cls.length) s += '.' + cls.join('.');
      parts.unshift(s);
      el = el.parentElement;
    }
    return parts.join(' > ');
  };
  for (const el of document.querySelectorAll('body *')) {
    const st = getComputedStyle(el);
    if (st.display === 'none' || st.visibility === 'hidden') continue;
    const r = el.getBoundingClientRect();
    if (r.width === 0 || r.height === 0) continue;
    const own = Array.from(el.childNodes).some(n => n.nodeType === 3 && n.textContent.trim());
    if (own && out.clipped.length < maxItems && el.scrollWidth > el.clientWidth + 2 &&
        ['hidden', 'clip'].includes(st.overflowX) && st.textOverflow !== 'ellipsis') {
      out.clipped.push({where: path(el), text: el.innerText.trim().slice(0, 60)});
    }
    if (own && out.offscreen.length < maxItems && r.right > vw + 2 && st.position !== 'fixed') {
      out.offscreen.push({where: path(el), text: el.innerText.trim().slice(0, 60), right: Math.round(r.right)});
    }
  }
  out.links = Array.from(document.querySelectorAll('a[href]')).map(a => a.href).filter(h => /^https?:/.test(h));
  return out;
}
"""


def scan(d, site, viewports, only=None):
    """only：只巡检这一页（流程里一页一次，每次在命令时限内跑完），结果并进 scan.json（换掉这一页上次的，编号接着往下排）。
    不给就全部页面，scan.json 整个重写。"""
    from playwright.sync_api import sync_playwright
    base = site["base_url"]
    shots = d / "fe_check" / "shots"
    shots.mkdir(parents=True, exist_ok=True)
    residue = [re.compile(p) for p in DEFAULT_RESIDUE + [r for r in (site.get("residue") or []) if isinstance(r, str)]]
    axe = Path(AXE).read_text(encoding="utf-8") if Path(AXE).is_file() else None
    scope = only or "*"
    pages_all = site["pages"]
    if only:
        pages_all = [p for p in pages_all if p["name"] == only]
        if not pages_all:
            raise RuntimeError(f"pages 里没有 {only}")
    scan_f = d / "fe_check" / "scan.json"
    old = {}
    if only and scan_f.is_file():
        try:
            old = json.loads(scan_f.read_text(encoding="utf-8"))
        except ValueError:
            old = {}
        if old.get("base_url") != base:
            old = {}
    kept = [p for p in old.get("problems", []) if p.get("scope") not in (scope, "*")]
    kept_rows = [r for r in old.get("rows", []) if r.get("page") != only]
    next_id = [max([p["id"] for p in old.get("problems", [])] + [0]) + 1]
    rows, problems, blocked, links = [], [], [], set()

    def add(page_name, vw, kind, what, where=""):
        if len(problems) < MAX_PROBLEMS:
            problems.append({"id": next_id[0], "page": page_name, "viewport": vw, "kind": kind,
                             "what": what[:300], "where": where[:200], "scope": scope})
            next_id[0] += 1

    by_role = {}
    for p in pages_all:
        by_role.setdefault(p.get("role") or "", []).append(p)
    with Server(d, base), sync_playwright() as pw:
        browser = pw.chromium.launch()
        try:
            for role, pages in by_role.items():
                ctx = browser.new_context(viewport={"width": max(viewports), "height": 900})
                guard(ctx, base, blocked)
                page = ctx.new_page()
                errs = []
                page.on("console", lambda m: errs.append(("console", m.text)) if m.type == "error" else None)
                page.on("pageerror", lambda e: errs.append(("pageerror", str(e))))
                page.on("response", lambda r: errs.append(("http", f"{r.status} {r.request.method} {r.url}"))
                        if r.status >= 400 and same_origin(r.url, base) else None)
                page.on("requestfailed", lambda r: errs.append(("failed", f"{r.method} {r.url} {r.failure}"))
                        if same_origin(r.url, base) else None)
                try:
                    login(page, site, role)
                except Exception as e:
                    add("（登录）", 0, "运行错误", f"角色 {role or '游客'} 登录失败：{type(e).__name__}: {e}")
                    ctx.close()
                    continue
                for p in pages:
                    for vw in viewports:
                        errs.clear()
                        page.set_viewport_size({"width": vw, "height": 900})
                        row = {"page": p["name"], "path": p["path"], "role": role, "viewport": vw}
                        try:
                            page.goto(urljoin(base, p["path"]), wait_until="domcontentloaded", timeout=30000)
                            if p.get("ready"):
                                page.wait_for_selector(p["ready"], timeout=15000)
                            try:
                                page.wait_for_load_state("networkidle", timeout=8000)
                            except Exception:
                                pass
                            page.wait_for_timeout(400)
                            shot = shots / f"{slug(p['name'])}_{vw}.png"
                            page.screenshot(path=str(shot), full_page=True)
                            row["shot"] = str(shot.relative_to(d))
                            info = page.evaluate(PROBE_JS, 8)
                        except Exception as e:
                            add(p["name"], vw, "运行错误", f"页面没打开或没等到就绪：{type(e).__name__}: {str(e)[:200]}",
                                p.get("ready") or p["path"])
                            rows.append(row)
                            continue
                        for kind, text in errs:
                            add(p["name"], vw, "运行错误", f"{kind}: {text}")
                        if info["hscroll"]:
                            add(p["name"], vw, "布局", f"出现横向滚动条：页面宽 {info['scrollWidth']}，视口 {info['viewport']}")
                        for c in info["clipped"]:
                            add(p["name"], vw, "布局", f"文字被截掉：{c['text']}", c["where"])
                        for c in info["offscreen"]:
                            add(p["name"], vw, "布局", f"超出右边界（到 {c['right']}px）：{c['text']}", c["where"])
                        if vw == max(viewports):
                            for rx in residue:
                                for m in list(rx.finditer(info["text"]))[:3]:
                                    s = info["text"][max(0, m.start() - 20):m.end() + 20].replace("\n", " ")
                                    add(p["name"], vw, "文字", f"残留「{m.group(0)}」：…{s}…", rx.pattern)
                            links.update(h for h in info["links"] if same_origin(h, base))
                            if axe:
                                try:
                                    page.add_script_tag(content=axe)
                                    res = page.evaluate("async () => (await axe.run(document, {resultTypes: ['violations']})).violations"
                                                        ".map(v => ({id: v.id, impact: v.impact, help: v.help, n: v.nodes.length,"
                                                        " target: (v.nodes[0] && v.nodes[0].target || []).join(' ')}))")
                                    for v in res:
                                        add(p["name"], vw, "可访问性", f"{v['impact'] or ''} {v['id']}：{v['help']}（{v['n']} 处）",
                                            v["target"])
                                except Exception as e:
                                    add(p["name"], vw, "可访问性", f"axe 没跑成：{type(e).__name__}: {str(e)[:120]}")
                        rows.append(row)
                # 死链：只查同源、去掉锚点，最多 40 个
                for h in sorted({h.split("#")[0] for h in links})[:40]:
                    try:
                        r = ctx.request.get(h, timeout=10000)
                        if r.status >= 400:
                            add("（链接）", 0, "运行错误", f"死链 {r.status}：{h}")
                    except Exception as e:
                        add("（链接）", 0, "运行错误", f"链接打不开：{h}（{type(e).__name__}）")
                links.clear()
                ctx.close()
        finally:
            browser.close()
    for u in sorted(set(blocked))[:20]:
        add("（外部请求）", 0, "运行错误", f"页面要访问别的主机，测试时挡掉了：{u}")
    full = {"base_url": base, "viewports": viewports, "rows": kept_rows + rows, "problems": kept + problems,
            "axe": bool(axe), "blocked": sorted(set(old.get("blocked", [])) | set(blocked))}
    scan_f.write_text(json.dumps(full, ensure_ascii=False, indent=1), encoding="utf-8")
    counts = {}
    for p in problems:
        counts[p["kind"]] = counts.get(p["kind"], 0) + 1
    summary = {"ok": True, "file": "fe_check/scan.json", "pages": [p["name"] for p in pages_all], "viewports": viewports,
               "shots": [r["shot"] for r in rows if r.get("shot")], "counts": counts, "axe": bool(axe),
               "problems": problems}
    if not axe:
        summary["note"] = "没装 axe-core，可访问性没扫（npm install --prefix data/tmp/fe_vendor axe-core@4）"
    text = json.dumps(summary, ensure_ascii=False)
    while len(text) > 55000 and summary["problems"]:       # 最后一行太长就只带前面的，全量在 scan.json
        summary["problems"] = summary["problems"][: len(summary["problems"]) // 2]
        summary["truncated"] = True
        text = json.dumps(summary, ensure_ascii=False)
    out(summary, 1 if problems else 0)


# ---------------------------------------------------------------- 交互脚本
class Ctx:
    """交给交互脚本的 ctx：ctx.base、ctx.go(path)、ctx.login(role)、ctx.check(条件, 说明)、ctx.shot(名字)。"""

    def __init__(self, d, site, page, name):
        self.d, self.site, self.page, self.name = d, site, page, name
        self.base = site["base_url"]
        self.checks, self.shots = [], []

    def go(self, path):
        self.page.goto(urljoin(self.base, path), wait_until="domcontentloaded")

    def login(self, role):
        login(self.page, self.site, role)

    def check(self, cond, msg):
        self.checks.append({"ok": bool(cond), "msg": str(msg)[:300]})
        return bool(cond)

    def shot(self, label):
        p = self.d / "fe_check" / "shots" / f"interact_{slug(self.name)}_{slug(label)}.png"
        p.parent.mkdir(parents=True, exist_ok=True)
        self.page.screenshot(path=str(p), full_page=True)
        self.shots.append(str(p.relative_to(self.d)))
        return str(p.relative_to(self.d))


def interact(d, site, only=None):
    from playwright.sync_api import sync_playwright
    folder = d / "fe_check" / "interact"
    files = sorted(folder.glob("*.py"))
    if only:
        files = [f for f in files if f.name == only or f.stem == only]
    if not files:
        fail(f"fe_check/interact 下没有脚本{('：' + only) if only else ''}")
    results, base = [], site["base_url"]
    with Server(d, base), sync_playwright() as pw:
        browser = pw.chromium.launch()
        try:
            for f in files:
                blocked, errs = [], []
                ctx_b = browser.new_context(viewport={"width": 1280, "height": 900})
                guard(ctx_b, base, blocked)
                page = ctx_b.new_page()
                page.on("pageerror", lambda e: errs.append(str(e)[:200]))
                c = Ctx(d, site, page, f.stem)
                row = {"script": str(f.relative_to(d)), "error": None}
                try:
                    mod = runpy.run_path(str(f))
                    if "run" not in mod:
                        raise RuntimeError("脚本里要有 def run(page, ctx)")
                    mod["run"](page, c)
                except Exception as e:
                    row["error"] = f"{type(e).__name__}: {e}"[:300]
                    row["trace"] = traceback.format_exc()[-800:]
                    try:
                        c.shot("出错时")
                    except Exception:
                        pass
                row.update(checks=c.checks, shots=c.shots, page_errors=errs[:10], blocked=sorted(set(blocked))[:10],
                           passed=sum(x["ok"] for x in c.checks), failed=sum(not x["ok"] for x in c.checks))
                results.append(row)
                ctx_b.close()
        finally:
            browser.close()
    bad = any(r["error"] or r["failed"] for r in results)
    f_json = d / "fe_check" / "interact.json"
    merged = results
    if only and f_json.is_file():          # 一次一个脚本：换掉这个脚本上次的结果，别的留着
        try:
            prev = json.loads(f_json.read_text(encoding="utf-8")).get("results", [])
        except ValueError:
            prev = []
        names = {r["script"] for r in results}
        merged = [r for r in prev if r.get("script") not in names] + results
    f_json.write_text(json.dumps({"ok": True, "results": merged}, ensure_ascii=False, indent=1), encoding="utf-8")
    out({"ok": True, "results": results, "file": "fe_check/interact.json"}, 1 if bad else 0)


# ---------------------------------------------------------------- 依据抽查
def verify(d, record):
    """问题清单每条依据的出处：scan#<id>（巡检结果里有这条、原文对得上）、interact:<脚本>（交互结果里有这条说明）、
    截图路径（文件在）、文件:行（那一行有原文）。"""
    try:
        rec = json.loads(record)
    except ValueError as e:
        fail(f"record 不是 JSON：{e}")
    scan_j = d / "fe_check" / "scan.json"
    inter_j = d / "fe_check" / "interact.json"
    probs = {p["id"]: p for p in json.loads(scan_j.read_text(encoding="utf-8"))["problems"]} if scan_j.is_file() else {}
    inter = json.loads(inter_j.read_text(encoding="utf-8"))["results"] if inter_j.is_file() else []
    bad, n = [], 0
    for i, f in enumerate(rec.get("findings") or []):
        for ev in f.get("依据") or []:
            n += 1
            src, text = str(ev.get("出处") or ""), str(ev.get("原文") or "").strip()
            why = None
            if src.startswith("scan#"):
                p = probs.get(int(src[5:]) if src[5:].isdigit() else -1)
                if not p:
                    why = "巡检结果里没有这一条"
                elif text and text not in p["what"] and text not in p.get("where", ""):
                    why = f"巡检结果里这一条是：{p['what'][:120]}"
            elif src.startswith("interact:"):
                name = src[len("interact:"):]
                rows = [r for r in inter if Path(r["script"]).stem == Path(name).stem]
                msgs = [c["msg"] for r in rows for c in r["checks"]] + [r["error"] or "" for r in rows]
                if not rows:
                    why = "交互结果里没有这个脚本"
                elif text and not any(text in m for m in msgs):
                    why = "交互结果里找不到这段原文"
            elif src.endswith(".png"):
                if not (d / src).resolve().is_file():
                    why = "截图文件不在"
            elif re.fullmatch(r"[\w./\-]+:\d+", src):
                path, line = src.rsplit(":", 1)
                fp = (d / path).resolve()
                if not str(fp).startswith(str(d)) or not fp.is_file():
                    why = "文件不在"
                else:
                    lines = fp.read_text(encoding="utf-8", errors="replace").splitlines()
                    k = int(line)
                    if not 1 <= k <= len(lines):
                        why = f"文件只有 {len(lines)} 行"
                    elif text and text not in lines[k - 1]:
                        why = f"第 {k} 行是：{lines[k - 1].strip()[:120]}"
            else:
                why = "出处写法不认识（scan#编号、interact:脚本、截图路径、文件:行）"
            if why:
                bad.append({"finding": i, "title": f.get("title"), "出处": src, "why": why})
    out({"ok": True, "checked": n, "bad": bad}, 1 if bad else 0)


def main(argv):
    if len(argv) < 3:
        fail(__doc__.strip().splitlines()[0])
    sub, d = argv[0], check_dir(argv[1])
    if sub == "serve":
        action = argv[2]
        if action not in ("start", "stop"):
            fail("serve 后面是 start 或 stop")
        site = load_site(argv[3]) if len(argv) > 3 and argv[3] else None
        try:
            if action == "start":
                if site is None:
                    fail("serve start 要给 site_json（要知道 base_url 才能等它起来）")
                s = Server(d, site["base_url"]).__enter__()
                out({"ok": True, "base_url": site["base_url"], "started": s.started}, 0)
            r = subprocess.run(["bash", str(d / "fe_check" / "serve.sh"), "stop"], cwd=d,
                               capture_output=True, text=True, timeout=120)
            out({"ok": r.returncode == 0, "stopped": True, "output": (r.stdout + r.stderr)[-300:]},
                0 if r.returncode == 0 else 2)
        except RuntimeError as e:
            fail(str(e))
    elif sub == "scan":
        vps = [int(x) for x in (argv[3] if len(argv) > 3 and argv[3] else "390,768,1280").split(",") if x.strip()]
        if not vps or any(not 240 <= v <= 2560 for v in vps):
            fail("viewports 是逗号分隔的宽度，240–2560")
        site = load_site(argv[2])
        try:
            scan(d, site, sorted(set(vps)), argv[4] if len(argv) > 4 and argv[4] else None)
        except RuntimeError as e:
            fail(str(e))
    elif sub == "interact":
        site = load_site(argv[2])
        try:
            interact(d, site, argv[3] if len(argv) > 3 and argv[3] else None)
        except RuntimeError as e:
            fail(str(e))
    elif sub == "verify":
        verify(d, argv[2])
    else:
        fail(f"不认识的子命令：{sub}")


if __name__ == "__main__":
    main(sys.argv[1:])
