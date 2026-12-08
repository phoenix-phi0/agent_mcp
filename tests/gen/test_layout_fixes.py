"""构建临时项目，检查生成器的响应式布局和对比度。"""

from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import re
import subprocess
import sys
from threading import Thread

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from gen.project import build, init  # noqa: E402

PLAYWRIGHT = Path("/opt/kg_pw_venv/bin/python")
FORM = """\
  文案 请填写账号信息
  显示 status 当前状态
  分组 建账号 横排 对齐 flex-end
    字段 username 宽 100px 用户名
    动作 save 提交 远程 创建
  结束
  分组 重置密码 横排
    字段 password 控件 密码 宽 100px 新密码
  结束
  分组 选项
    字段 enabled 控件 开关 账号启用
  结束
  布局 占满
    区域 明细
      列表 记录 绑 records
        列 short 八个字
        列 long 九个字
        列 url 地址 href 链接
        列 active 布尔 启用
        动作 save 远程 带 short 编辑
      结束
    结束
  结束
  分组 底栏 横排 底栏
    字段 content 控件 多行 单行高 提示 问老师
    动作 save 提交 远程 发送
  结束
"""


@pytest.fixture(scope="module")
def site(tmp_path_factory):
    project = tmp_path_factory.mktemp("layout_fixes")
    init(project)
    (project / "entities/layout.entity").write_text(
        "实体 layout_record 布局记录\n"
        + "".join(f"  字段 {name} 文本\n" for name in ("username", "password", "short", "long", "url", "content"))
        + "  字段 enabled 布尔\n  字段 active 布尔\n结束\n",
        encoding="utf-8",
    )
    screens = []
    for end, names in (
        ("学生", ["做题", "学习记录", "阅读教材", "查阅知识点", "课堂活动", "学习进度"]),
        ("教师", ["学生管理", "班级学习情况", "阅读教材管理", "教材与课文维护",
                  "教师助手", "课程管理", "知识图谱管理", "人工智能老师设定", "课堂教学材料"]),
    ):
        screens.append(f"界面 自定义 {names[0]} 端 {end} 序 1\n{FORM}结束\n")
        for name in names[1:]:
            side = " 侧 管理" if end == "教师" else ""
            screens.append(f"界面 自定义 {name} 端 {end}{side}\n  文案 关于\n结束\n")
    screens.append("界面 自定义 改密码\n  文案 改密码\n结束\n")
    (project / "ui/main.ui").write_text("".join(screens), encoding="utf-8")
    (project / "routes/layout.zs").write_text(
        "认证 角色 teacher 教师\n认证 角色 student 学生\n"
        + "".join(f"接口 POST /{name} 动作 {name}\n  返回 {{}}\n结束\n"
                  for name in ("auth_me", "auth_logout", "subject_switch", "account_lang", "save")),
        encoding="utf-8",
    )
    (project / "i18n").mkdir(exist_ok=True)
    (project / "i18n/ja.tsv").write_text("教师助手\t先生のアシスタント\n", encoding="utf-8")
    build_log = build(project, entry="做题", title="布局测试")
    web = project / "web"
    assert (web / "style.css").is_file(), build_log
    return web, (web / "style.css").read_text(), (web / "app.js").read_text()


def rules(css):
    clean = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
    return [(selector.strip(), body) for selector, body in re.findall(r"([^{}]+)\{([^{}]*)\}", clean)]


def declarations(css, selector):
    return " ".join(body for selectors, body in rules(css)
                    if selector in (s.strip() for s in selectors.split(",")))


def test_navigation(site):
    web, css, _ = site
    assert 'href="./style.css"' in (web / "index.html").read_text()
    assert 'href="./teacher.css"' in (web / "teacher.html").read_text()
    assert "flex-wrap:wrap" in declarations(css, "nav")
    for selector in ("nav > *", "nav a", "nav button", ".nav-side > *", ".nav-user > *", ".nav-lang > *"):
        rule = declarations(css, selector)
        assert "white-space:nowrap" in rule and "flex:none" in rule, selector
    for selector, body in rules(css):
        if re.search(r"\bnav\b", selector):
            assert "overflow-x:auto" not in body, selector


def test_table(site):
    _, css, js = site
    for selector in ("th", ".cell-short"):
        assert "white-space:nowrap" in declarations(css, selector)
    wrap = declarations(css, ".table-wrap")
    assert "overflow-x:auto" in wrap
    assert "linear-gradient" in wrap and "local" in wrap
    assert "radial-gradient" in wrap and "scroll" in wrap
    assert re.search(r"<tr v-for=[^>]+v-cell-short", js)
    assert '_app.directive("cell-short", { mounted: markShortCells, updated: markShortCells })' in js
    assert 'cell.classList.toggle("cell-short", Array.from(cell.textContent).length <= 8)' in js


def test_toast(site):
    _, css, js = site
    assert "bottom:calc(var(--toast-bar-offset, 16px) + 12px)" in declarations(css, ".toast")
    assert 'querySelectorAll(".screen .bar-bottom")' in js
    assert '"--toast-bar-offset"' in js and "getBoundingClientRect()" in js


def test_row_form(site):
    _, css, js = site
    assert "flex-wrap:wrap" in declarations(css, ".group.row")
    assert "flex:0 0 100%" in declarations(css, ".group.row > h3")
    assert '<h3>建账号</h3>' in js and '<h3>重置密码</h3>' in js
    assert "align-self:flex-end" in declarations(css, ".btn-primary")
    stretch = [s for s, body in rules(css) if ".btn-primary" in s and "align-self:stretch" in body]
    assert stretch == [".bar-bottom .btn-primary"]


def test_checkbox(site):
    _, css, js = site
    assert 'class="field field-switch"' in js and 'type="checkbox"' in js
    switch = declarations(css, ".field-switch")
    assert "flex-direction:row" in switch and "align-items:center" in switch
    assert "flex:none" in declarations(css, ".field-switch > input")


def test_copy_and_display(site):
    _, css, js = site
    assert 'class="copy"' in js and 'class="dyn"' in js
    assert "auto" not in declarations(css, ".copy")
    assert "auto" in declarations(css, ".stream-body")
    dyn = declarations(css, ".screen > .dyn")
    assert "padding:0 12px" in dyn and "padding:0 20px" in dyn


def contrast(a, b):
    def luminance(color):
        code = color.removeprefix("#")
        if len(code) == 3:
            code = "".join(c * 2 for c in code)
        rgb = [int(code[i:i + 2], 16) / 255 for i in (0, 2, 4)]
        linear = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in rgb]
        return sum(c * weight for c, weight in zip(linear, (0.2126, 0.7152, 0.0722)))

    dark, light = sorted((luminance(a), luminance(b)))
    return (light + 0.05) / (dark + 0.05)


def test_contrast(site):
    _, css, _ = site
    colors = dict(re.findall(r"(--[\w-]+):\s*(#[0-9a-fA-F]+)", declarations(css, ":root")))
    for name in ("--dim", "--muted", "--teacher-accent"):
        for background in ("#fff", colors["--bg"], "#fbf3e6"):
            ratio = contrast(colors[name], background)
            assert ratio >= 4.5, (name, background, ratio)
    for selector in ("nav.nav-role-teacher", "nav.nav-role-teacher .nav-badge",
                     "nav.nav-role-teacher a.active", ".page-end"):
        assert "var(--teacher-accent)" in declarations(css, selector)
    assert "color:var(--dim)" in declarations(css, ".nav-lang a")


@pytest.mark.parametrize("selector", (".kg-legend", ".kg-sub"))
def test_kg_dim_color(site, selector):
    _, css, _ = site
    assert re.findall(r"(?:^|;)\s*color:\s*([^;]+)", declarations(css, selector)) == ["var(--dim)"]


BROWSER_CHECKS = r"""
import sys
from playwright.sync_api import sync_playwright

origin = sys.argv[1]
with sync_playwright() as pw, pw.chromium.launch() as browser:
    for filename, role, lang in (("index.html", "student", "ja"), ("teacher.html", "teacher", "zh"),
                                 ("teacher.html", "teacher", "ja")):
        for width in (390, 768, 1280, 1440):
            page = browser.new_page(viewport={"width": width, "height": 1000})
            def route_request(route):
                url = route.request.url
                if not url.startswith(origin + "/"):
                    route.abort()
                elif url == origin + "/auth_me":
                    route.fulfill(json={"user": "layout", "label": "布局测试用户", "role": role,
                                        "role_label": "学生" if role == "student" else "教师",
                                        "badge": "学生端" if role == "student" else "教师端",
                                        "lang": lang, "subjects": [{"id": 1, "name": "日语"},
                                                                    {"id": 2, "name": "英语"}],
                                        "subject": 1})
                elif url == origin + "/save":
                    route.fulfill(json={"messages": [{"text": "保存完成"}], "lists": {"records": [
                        {"short": "一二三四五六七八", "long": "一二三四五六七八九",
                         "url": "八个字以内", "href": "#", "active": True}]}})
                else:
                    route.continue_()
            page.route("**/*", route_request)
            page.goto(f"{origin}/{filename}")
            for selector in (".nav-user-name", ".nav-subject", ".nav-logout", ".nav-lang .on"):
                page.locator(selector).wait_for()
            if role == "teacher":
                for selector in (".nav-badge", ".nav-home"):
                    page.locator(selector).wait_for()
                page.locator(".nav-side-h").wait_for(state="attached")
                assert page.locator(".nav-side-h").is_visible() == (lang == "zh" or width == 390)
            result = page.evaluate('''() => {
                const bounds = el => el.getBoundingClientRect();
                const nav = document.querySelector("nav");
                const items = [...nav.querySelectorAll("a, button, .nav-side-h, .nav-user-name, .nav-lang-sep, .nav-badge, .nav-subject")]
                    .filter(el => el.getClientRects().length);
                const overflow = items.filter(el => {
                    const style = getComputedStyle(el);
                    const rect = bounds(el);
                    const line = parseFloat(style.lineHeight) || parseFloat(style.fontSize) * 1.2;
                    const vertical = ["paddingTop", "paddingBottom", "borderTopWidth", "borderBottomWidth"]
                        .reduce((sum, key) => sum + parseFloat(style[key]), 0);
                    return style.whiteSpace !== "nowrap" || !rect.width || rect.left < -0.5 || rect.right > innerWidth + 0.5 ||
                           rect.height - vertical > line * 1.5;
                }).map(el => el.textContent.trim());
                const centers = items.map(el => bounds(el).top + bounds(el).height / 2);
                const spread = Math.max(...centers) - Math.min(...centers);
                const [first, second] = document.querySelectorAll(".group.row:not(.bar-bottom)");
                const input = bounds(first.querySelector("input"));
                const button = bounds(first.querySelector(".btn-primary"));
                const label = document.querySelector(".field-switch .lbl");
                const text = document.createRange();
                text.selectNodeContents(label);
                const labelText = text.getBoundingClientRect();
                const checkbox = bounds(label.parentElement.querySelector("input"));
                const gap = Math.max(checkbox.left - labelText.right, labelText.left - checkbox.right);
                return {
                    nav: items.length >= 10 && overflow.length === 0 && nav.scrollWidth <= nav.clientWidth,
                    navLine: innerWidth >= 1280 ? spread <= 3 : spread > 3,
                    details: {items: items.map(el => el.textContent.trim()), overflow, spread,
                              scrollWidth: nav.scrollWidth, width: innerWidth},
                    button: button.height <= input.height + 8 &&
                            (button.top >= input.bottom || Math.abs(button.bottom - input.bottom) <= 1),
                    headings: [first, second].every(group =>
                        bounds(group.querySelector("h3")).bottom <= bounds(group.querySelector(".field")).top),
                    groups: input.left === bounds(second.querySelector("input")).left,
                    copy: document.querySelector(".screen > .copy").getBoundingClientRect().left +
                          parseFloat(getComputedStyle(document.querySelector(".copy")).paddingLeft) === input.left,
                    display: bounds(document.querySelector(".screen > .dyn .lbl")).left === input.left,
                    checkbox: gap >= 0 && gap <= 40 && checkbox.top < labelText.bottom && labelText.top < checkbox.bottom,
                };
            }''')
            assert all(value for key, value in result.items() if key != "details"), (role, lang, width, result)
            if width == 390:
                assert page.locator(".table-wrap").evaluate("el => el.scrollWidth > el.clientWidth")
            page.locator(".bar-bottom .btn-primary").click()
            toast = page.locator(".toast")
            toast.wait_for()
            assert toast.evaluate("el => el.getBoundingClientRect().bottom") <= (
                page.locator(".bar-bottom").evaluate("el => el.getBoundingClientRect().top") - 11
            ), (role, width, "toast")
            assert page.locator(".table-wrap td:not(.row-acts)").evaluate_all(
                "cells => cells.map(el => getComputedStyle(el).whiteSpace)"
            ) == ["nowrap", "normal", "nowrap", "nowrap"], (role, width, "cells")
            if width == 390:
                assert page.locator(".table-wrap th .sr-only").count() == 1
                assert page.evaluate("Math.max(document.documentElement.scrollWidth, document.body.scrollWidth) <= innerWidth + 1")
            page.get_by_role("link", name="学习记录" if role == "student" else "班级学习情况").click()
            page.locator(".bar-bottom").wait_for(state="detached")
            assert toast.evaluate("el => getComputedStyle(el).bottom") == "28px", (role, width, "toast reset")
            page.close()
            print(f"{role} {lang} {width}px 通过", flush=True)
"""


def test_browser_layout(site):
    if not PLAYWRIGHT.is_file() or subprocess.run(
        [str(PLAYWRIGHT), "-c", "import playwright"], capture_output=True, timeout=10,
    ).returncode:
        print("SKIP: /opt/kg_pw_venv/bin/python 无法导入 Playwright")
        return

    web, _, _ = site
    handler = partial(SimpleHTTPRequestHandler, directory=str(web))
    with ThreadingHTTPServer(("127.0.0.1", 0), handler) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            origin = f"http://127.0.0.1:{server.server_port}"
            browser = subprocess.run([str(PLAYWRIGHT), "-c", BROWSER_CHECKS, origin], timeout=90)
            assert browser.returncode == 0, "Playwright 布局检查失败"
        finally:
            server.shutdown()
            thread.join()


if __name__ == "__main__":
    raise SystemExit(pytest.main(["-q", "-s", __file__]))
