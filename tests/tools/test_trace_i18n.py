import sys as _sys, pathlib as _pl
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[2]))  # 项目根，run_all 不设 PYTHONPATH
"""查看器（tools/trace_view.html）的日语界面。

Python 这半（不要 node）：从页面里抠出 I18N 字典，检查 ja 覆盖 zh 的全部键、没有空值、模板参数一致；
默认语言仍是中文（<html lang="zh-CN">、静态文字照旧），语言选择用和会议页共用的 localStorage 键 ui_lang。

jsdom 这半（tests/e2e/trace_i18n_check.js）：?lang=ja 打开，渲染运行列表、新建运行、停住 / 待确认 / 交给 Muse /
轮到人 / 运行中 / 已完成 / 已中止 / 出错的假运行（带会议步骤「发言」「追问」），逐个点节点、点按钮出提示，
扫描所有文字和 title / aria-label / placeholder：字典里出现过的中文界面文字一条都不能留下；步骤名、模型结果、
服务端错误照旧原样；切回中文不刷新页面、选中的运行和节点不变。

jsdom 找的是 NODE_PATH（run_all 会设成 tests/e2e/node_modules）或项目根的 node_modules；没装就只跑 Python 这一半，并说明跳过了。
"""
import json
import os
import re
import shutil
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
VIEW = ROOT / 'tools' / 'trace_view.html'
CHECK = ROOT / 'tests' / 'e2e' / 'trace_i18n_check.js'


def check(cond, msg):
    if not cond:
        raise AssertionError(msg)
    print('  ✓', msg)


def load_dict(html):
    m = re.search(r'  var I18N = (\{.*?\n  \});  // I18N end', html, re.S)
    assert m, '页面里找不到 I18N 字典'
    body = re.sub(r'^(\s+)(zh|ja): \{', r'\1"\2": {', m.group(1), flags=re.M)
    return json.loads(body)


def jsdom_env():
    env = dict(os.environ)
    paths = [p for p in (env.get('NODE_PATH', ''), str(ROOT / 'node_modules')) if p]
    env['NODE_PATH'] = os.pathsep.join(paths)
    node = shutil.which('node')
    if not node:
        return None, env
    r = subprocess.run([node, '-e', "require('jsdom')"], env=env, capture_output=True, text=True)
    return (node if r.returncode == 0 else None), env


def run():
    html = VIEW.read_text(encoding='utf-8')
    d = load_dict(html)
    zh, ja = d['zh'], d['ja']
    check(set(ja) == set(zh), f'字典：ja 和 zh 的键一样（{len(zh)} 条）')
    check(all(isinstance(v, str) and v.strip() for v in list(zh.values()) + list(ja.values())), '字典：没有空值')
    params = lambda s: sorted(re.findall(r'\{\w+\}', s))
    bad = [k for k in zh if k != 'wait.museDone' and params(zh[k]) != params(ja[k])]
    check(not bad, '字典：模板参数 {…} 中日一致' + (f'（不一致：{bad}）' if bad else ''))
    check('<html lang="zh-CN">' in html and '<h1 data-i18n="app.title">编排过程查看器</h1>' in html,
          '默认中文：<html lang="zh-CN">，静态文字照旧（切到日语时才换）')
    check('LANG_KEY = "ui_lang"' in html and 'get("lang")' in html, '语言记在 localStorage 的 ui_lang（和会议页共用），地址里的 ?lang= 优先')
    # 静态 HTML 里挂了 data-i18n 的元素，原文必须和字典里的中文一字不差（否则默认中文时一加载就被改掉）
    diff = []
    for key, text in re.findall(r'data-i18n="([\w.]+)"[^>]*>([^<]*)<', html):
        if zh.get(key) != text:
            diff.append((key, text, zh.get(key)))
    check(not diff, '静态 HTML 的中文原文和字典 zh 一致' + (f'（不一致：{diff}）' if diff else ''))

    node, env = jsdom_env()
    if not node:
        print('  - 跳过页面渲染：没有 node 或 jsdom（装到项目 node_modules，或设 NODE_PATH）')
        print('trace i18n passed（只跑了 Python 部分）')
        return
    r = subprocess.run([node, str(CHECK), str(VIEW)], env=env, capture_output=True, text=True, timeout=300)
    print(r.stdout, end='')
    if r.returncode != 0:
        print(r.stderr[-4000:])
        raise AssertionError('jsdom 日语界面检查失败（tests/e2e/trace_i18n_check.js）')
    check(True, 'jsdom：日语界面没有中文界面文字残留，数据原样，切换语言不刷新')
    print('trace i18n passed')


if __name__ == '__main__':
    run()
