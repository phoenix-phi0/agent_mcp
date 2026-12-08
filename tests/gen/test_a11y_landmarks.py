"""构建临时项目，检查界面地标、标题和操作列表头。"""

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

from gen.project import add_auth, build, init  # noqa: E402

PLAYWRIGHT = Path("/opt/kg_pw_venv/bin/python")
AXE = Path("/workspace/agent_mcp/data/tmp/fe_vendor/node_modules/axe-core/axe.min.js")
UI = """\
界面 自定义 首页 端 学生
  文案 学生首页
结束
界面 列表 记录列表 端 教师 序 1
  动作 load_records 远程 进入时 隐藏 刷新
  显示 reading.body 正文 Markdown
  列表 记录 绑 records
    列 name 名称
    动作 details 打开 记录详情 带 id 查看
  结束
  浮层 记录详情
    文案 记录内容
    动作 save_detail 远程 保存
  结束
结束
界面 列表 消息 端 教师
  动作 load_chat 远程 进入时 隐藏 刷新
  消息流 chat 占满
  分组 底栏 横排 底栏
    字段 content 绑 content 提示 输入消息
    动作 send_chat 提交 远程 发送
  结束
结束
"""


@pytest.fixture(scope="module")
def web(tmp_path_factory):
    project = tmp_path_factory.mktemp("a11y_landmarks")
    init(project, sample=False)
    add_auth(project, roles=["teacher", "student"])
    (project / "entities/chat.entity").write_text(
        "实体 chat 消息\n  字段 content 文本\n  字段 name 文本\n结束\n", encoding="utf-8"
    )
    (project / "ui/main.ui").write_text(UI, encoding="utf-8")
    (project / "routes/a11y.zs").write_text(
        "".join(f"接口 POST /{action} 动作 {action}\n  返回 {{}}\n结束\n"
                for action in ("load_records", "save_detail", "load_chat", "send_chat", "account_lang")),
        encoding="utf-8",
    )
    (project / "i18n").mkdir()
    (project / "i18n/ja.tsv").write_text("教师端\t教師用\n", encoding="utf-8")
    log = build(project, entry="首页", title="无障碍测试")
    output = project / "web"
    assert (output / "teacher.html").is_file(), log
    return output


@pytest.mark.parametrize("html, app", (("index.html", "app.js"), ("teacher.html", "teacher.js")))
def test_main_and_heading(web, html, app):
    source = (web / html).read_text(encoding="utf-8") + (web / app).read_text(encoding="utf-8")
    assert len(re.findall(r"<main\b[^>]*>", source)) == 1
    assert source.count("</main>") == 1
    assert len(re.findall(r"<h1\b[^>]*>", source)) == 1
    assert re.search(r'<main\b[^>]*>\s*<h1 class="sr-only">\s*{{\s*current\.name\s*}}\s*</h1>', source)


def test_operation_column_header(web):
    js = (web / "teacher.js").read_text(encoding="utf-8")
    assert re.search(r'<th\b[^>]*>\s*<span class="sr-only">操作</span>\s*</th>', js)
    assert not re.search(r"<th\b[^>]*>\s*</th>", js)


def test_navigation_label(web):
    js = (web / "teacher.js").read_text(encoding="utf-8")
    assert re.search(r'<nav\b[^>]*\baria-label="[^"]+"', js)


def test_landmark_styles(web):
    css = (web / "style.css").read_text(encoding="utf-8")
    for selector, expected in (
        (r"\.sr-only", {"position": "absolute", "width": "1px", "height": "1px",
                        "overflow": "hidden", "clip": "rect(0 0 0 0)", "white-space": "nowrap"}),
        (r"(?:#app\s*>\s*)?main", {"flex": "1", "min-height": "0",
                                     "display": "flex", "flex-direction": "column"}),
    ):
        rule = re.search(rf"(?m)^{selector}\s*\{{([^}}]+)\}}", css)
        assert rule, selector
        declarations = dict(re.findall(r"([\w-]+)\s*:\s*([^;]+);", rule[1]))
        for name, value in expected.items():
            assert declarations.get(name) == value, (selector, name)


BROWSER_CHECKS = r"""
import sys
from urllib.parse import urlsplit

from playwright.sync_api import Error, expect, sync_playwright

origin, axe_path = sys.argv[1:]
A11Y_RULES = ["landmark-one-main", "page-has-heading-one", "region", "empty-table-header"]
messages = [{"who": "老师", "text": f"消息 {i}"} for i in range(60)]


def check_screen(page, name):
    main = page.locator("main")
    expect(main).to_have_count(1)
    expect(page.locator("h1")).to_have_count(1)
    expect(main.locator("h1")).to_have_count(1)
    expect(main.get_by_role("heading", level=1)).to_have_text(name)
    expect(main.locator("form.screen")).to_have_count(1)


def check_axe(page, screen, width):
    if axe_path:
        if not page.evaluate("Boolean(window.axe)"):
            page.add_script_tag(path=axe_path)
        violations = page.evaluate(
            "async rules => (await axe.run({runOnly: {type: 'rule', values: rules}})).violations",
            A11Y_RULES,
        )
        assert not violations, (screen, width, [(v["id"], [n["target"] for n in v["nodes"]])
                                               for v in violations])


def check_width(browser, width):
    page = browser.new_page(viewport={"width": width, "height": 800})
    page.set_default_timeout(5000)
    account = {}
    responses = {
        "/load_records": {
            "lists": {"records": [{"id": 1, "name": "第一条记录"}]},
            "state": {"reading": {"body": "# Heading\n\n正文内容"}},
        },
        "/save_detail": {"messages": [{"text": "已保存"}]},
        "/load_chat": {"state": {"chat": messages}},
    }

    def route_request(route):
        if not route.request.url.startswith(origin + "/"):
            route.abort()
            return
        path = urlsplit(route.request.url).path
        if path == "/auth/me":
            route.fulfill(json=account)
        elif path == "/auth/login":
            account.update(user="teacher", label="测试教师", role="teacher", role_label="教师")
            route.fulfill(json={"go": "@来处"})
        elif path in responses:
            route.fulfill(json=responses[path])
        else:
            route.continue_()

    page.route("**/*", route_request)
    page.goto(f"{origin}/teacher.html#登录")
    check_screen(page, "登录")
    expect(page.locator("main .auth-lang")).to_be_visible()
    expect(page.locator("main .page-end")).to_have_text("教师端")
    check_axe(page, "登录", width)
    page.get_by_role("button", name="没有账号？注册").click()
    check_screen(page, "注册")
    expect(page.locator("main .auth-lang")).to_be_visible()
    expect(page.locator("main .page-end")).to_have_text("教师端")
    check_axe(page, "注册", width)
    page.get_by_role("button", name="已有账号？登录").click()
    page.locator('input[type="text"]').fill("teacher")
    page.locator('input[type="password"]').fill("example")
    page.get_by_role("button", name="登录", exact=True).click()
    check_screen(page, "记录列表")
    main = page.locator("main")
    nav = page.get_by_role("navigation", name="主导航")
    expect(nav).to_be_visible()
    header = main.get_by_role("columnheader", name="操作")
    expect(header).to_have_count(1)
    row_action = main.get_by_role("button", name="查看")
    expect(row_action).to_be_visible()
    expect(main.get_by_role("heading", name="Heading", level=2)).to_be_visible()
    expect(main.get_by_text("正文内容", exact=True)).to_be_visible()
    check_screen(page, "记录列表")
    assert header.evaluate('''cell => {
        const label = cell.querySelector(".sr-only");
        const width = cell.getBoundingClientRect().width;
        label.hidden = true;
        const emptyWidth = cell.getBoundingClientRect().width;
        label.hidden = false;
        return width === emptyWidth;
    }'''), (width, "操作列表头改变了列宽")
    check_axe(page, "记录列表", width)
    row_action.click()
    overlay = main.locator(".overlay")
    expect(overlay).to_be_visible()
    expect(page.locator("form.screen .overlay")).to_have_count(0)
    overlay.get_by_role("button", name="保存").click()
    expect(main.locator(".toast")).to_have_text("已保存")
    check_axe(page, "记录详情与提示条", width)
    overlay.click(position={"x": 1, "y": 1})
    nav.get_by_role("link", name="消息").click()
    check_screen(page, "消息")
    expect(main.get_by_role("heading", name="Heading")).to_have_count(0)
    bar = main.locator(".bar-bottom")
    assert abs(bar.evaluate("el => el.getBoundingClientRect().bottom - innerHeight")) <= 2
    stream = main.locator(".stream")
    expect(stream.locator(".smsg")).to_have_count(len(messages))
    assert stream.evaluate('''el => el.clientHeight > 0 && el.scrollHeight > el.clientHeight &&
                                    getComputedStyle(el).overflowY === "auto"''')
    check_axe(page, "消息", width)
    page.close()
    axe_result = "，四条 axe 规则违规数为 0" if axe_path else ""
    print(f"{width}px 浏览器检查通过{axe_result}", flush=True)


with sync_playwright() as pw:
    try:
        browser = pw.chromium.launch()
    except Error as exc:
        print(f"SKIP: Chromium 无法启动：{exc}", flush=True)
        sys.exit(77)
    with browser:
        for width in (390, 1280):
            check_width(browser, width)
"""


def test_browser_landmarks(web):
    if not PLAYWRIGHT.is_file() or subprocess.run(
        [str(PLAYWRIGHT), "-c", "import playwright"], capture_output=True, timeout=10,
    ).returncode:
        print("SKIP: /opt/kg_pw_venv/bin/python 无法导入 Playwright")
        pytest.skip("Playwright 不可用")

    axe_path = str(AXE) if AXE.is_file() else ""
    if not axe_path:
        print(f"SKIP: 未找到 {AXE}，跳过 axe 检查")
    handler = partial(SimpleHTTPRequestHandler, directory=str(web))
    with ThreadingHTTPServer(("127.0.0.1", 0), handler) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            origin = f"http://127.0.0.1:{server.server_port}"
            browser = subprocess.run(
                [str(PLAYWRIGHT), "-c", BROWSER_CHECKS, origin, axe_path], timeout=90
            )
            if browser.returncode == 77:
                pytest.skip("Chromium 无法启动")
            assert browser.returncode == 0, "Playwright 无障碍检查失败"
        finally:
            server.shutdown()
            thread.join()


if __name__ == "__main__":
    raise SystemExit(pytest.main(["-q", "-s", __file__]))
