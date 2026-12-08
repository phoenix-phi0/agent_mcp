# -*- coding: utf-8 -*-
"""节点图的三个库文件放本地：gen/project.py 的 GRAPH_LIBS。

    .venv/bin/python tests/gen/test_graph_local_assets.py

零、常量里的三个 CDN 地址和 templates/frontend/index.html.j2 里的默认值逐字一致
一、有节点图的项目：主页面 html 引用 ./vue-flow-core.iife.js、
    ./vue-flow-core.css、./dagre.min.js，不再出现两个 CDN 地址；三个文件
    在 web/ 里，和 app2/assets 里的逐字节一致
二、没有节点图的项目：web/ 里没有这三个文件，html 也不引用
三、按端拆页：非主页面的 html 同样替换
四、本地文件不在时：保留 CDN 地址，并给一条提示，不往 web/ 里复制
"""

import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

import gen.project as pj  # noqa: E402
from gen.project import build, init  # noqa: E402

passed = failed = 0


def check(ok, msg):
    global passed, failed
    if ok:
        passed += 1
    else:
        failed += 1
    print(("  ✓ " if ok else "  ✗ ") + msg)


GRAPH_FILES = ("vue-flow-core.iife.js", "vue-flow-core.css", "dagre.min.js")
GRAPH_CDNS = (pj.GRAPH_JS_CDN, pj.GRAPH_CSS_CDN, pj.DAGRE_CDN)

UI_GRAPH = """\
界面 自定义 图谱 端 学生
  文案 图
  节点图 kg 绑 graph 选中 sel 占满 方向 纵向
结束
界面 自定义 图谱教师 端 教师
  文案 图
  节点图 kg 绑 graph 选中 sel 占满 方向 纵向
结束
"""

UI_PLAIN = """\
界面 自定义 关于
  文案 没写端
结束
"""


def make_proj(tmp, name, ui_text):
    proj = tmp / name
    init(proj)  # 建目录 + 放 entities/sample.entity
    (proj / "ui" / "main.ui").write_text(ui_text, encoding="utf-8")
    return proj


def check_html_local(html_text, name):
    for f in GRAPH_FILES:
        check(f"./{f}" in html_text, f"{name} 引用 ./{f}")
    for c in GRAPH_CDNS:
        check(c not in html_text, f"{name} 不再出现 CDN {c}")


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="test_graph_local_"))
    try:
        print("零、常量和模板默认值一致")
        tpl = (ROOT / "templates" / "frontend" / "index.html.j2").read_text(
            encoding="utf-8")
        for c in GRAPH_CDNS:
            check(c in tpl, f"CDN 地址和模板默认值逐字一致：{c}")

        print("一、有节点图的项目（主页面）")
        proj = make_proj(tmp, "with_graph", UI_GRAPH)
        build(proj, title="图测")
        web = proj / "web"
        htmls = sorted(web.glob("*.html"))
        check(len(htmls) == 2, f"拆成两页：{[h.name for h in htmls]}")
        main_html = (web / "index.html").read_text(encoding="utf-8")
        check_html_local(main_html, "index.html")
        for f in GRAPH_FILES:
            check((web / f).is_file(), f"web/ 里有 {f}")
            check((web / f).read_bytes() == (ROOT / "app2" / "assets" / f).read_bytes(),
                  f"{f} 和 app2/assets 逐字节一致")

        print("二、没有节点图的项目")
        proj2 = make_proj(tmp, "plain", UI_PLAIN)
        build(proj2, title="平测")
        web2 = proj2 / "web"
        check(sorted(p.name for p in web2.glob("*.html")) == ["index.html"],
              f"没拆页：{sorted(p.name for p in web2.glob('*.html'))}")
        for f in GRAPH_FILES:
            check(not (web2 / f).exists(), f"没节点图的 web/ 里没有 {f}")
        plain_html = (web2 / "index.html").read_text(encoding="utf-8")
        for f in GRAPH_FILES:
            check(f"./{f}" not in plain_html, f"没节点图的 html 不引用 ./{f}")
        for c in GRAPH_CDNS:
            check(c not in plain_html, f"没节点图的 html 不出现 CDN {c}")
        check("vue-flow" not in plain_html and "dagre" not in plain_html,
              "没节点图的 html 不提节点图的库")

        print("三、非主页面同样替换")
        others = [h for h in htmls if h.name != "index.html"]
        check(len(others) == 1, f"非主页面正好一页：{[h.name for h in others]}")
        if others:
            check_html_local(others[0].read_text(encoding="utf-8"), others[0].name)

        print("四、本地文件不在时保留 CDN 并提示")
        saved = (pj.GRAPH_JS_LOCAL, pj.GRAPH_CSS_LOCAL, pj.DAGRE_LOCAL,
                 pj.GRAPH_LIBS)
        missing = tmp / "nope"
        pj.GRAPH_JS_LOCAL = missing / "vue-flow-core.iife.js"
        pj.GRAPH_CSS_LOCAL = missing / "vue-flow-core.css"
        pj.DAGRE_LOCAL = missing / "dagre.min.js"
        pj.GRAPH_LIBS = ((pj.GRAPH_JS_LOCAL, pj.GRAPH_JS_CDN),
                         (pj.GRAPH_CSS_LOCAL, pj.GRAPH_CSS_CDN),
                         (pj.DAGRE_LOCAL, pj.DAGRE_CDN))
        try:
            proj3 = make_proj(tmp, "missing_local", UI_GRAPH)
            lines = build(proj3, title="缺测")
            html3 = (proj3 / "web" / "index.html").read_text(encoding="utf-8")
            for c in GRAPH_CDNS:
                check(c in html3, f"本地文件不在：保留 CDN {c}")
            check(any("没有本地" in x for x in lines),
                  f"本地文件不在：给了提示：{[x for x in lines if '没有本地' in x]}")
            for f in GRAPH_FILES:
                check(not (proj3 / "web" / f).exists(),
                      f"本地文件不在：web/ 里没有 {f}")
        finally:
            (pj.GRAPH_JS_LOCAL, pj.GRAPH_CSS_LOCAL, pj.DAGRE_LOCAL,
             pj.GRAPH_LIBS) = saved
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print(f"{passed} 通过，{failed} 失败")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())

