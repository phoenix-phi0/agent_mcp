import sys as _sys, pathlib as _pl
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[2]))  # 项目根，run_all 不设 PYTHONPATH
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parent))
"""测试流程（workflow_demo/testing_workflow.wf）：给老站补特征测试。
环境搭建 → 环境核对 → 现状摸底 → 测试范围 → 范围审查 → 按测试项写测试和验收 → 端到端场景 → 稳定性检查
→ 约定整理 → 约定核对；入口跑完写 CONTRACT.json（带 test_cmd、serve），改项目流程从约定里读测试命令。
用假模型回复跑真实的角色卡和格式，不调模型。"""
import json
import shutil
import tempfile
from pathlib import Path

from dsl.client import ScriptClient
from tools.dsl import DSLEngine
from wf_fixtures import impl, review
from test_wf_project import arch as project_arch

ROOT = Path(__file__).resolve().parents[2]
CARDS = ('SITE_TESTER', 'SITE_SURVEYOR', 'SITE_QA')


def check(cond, msg):
    if not cond:
        raise AssertionError(msg)
    print('  ✓', msg)


def env(status='完成', v='v1'):
    r = {"status": status, "summary": f"本机副本 {v}",
         "site": {"stack": "PHP 7.4 + MySQL 5.7 + jQuery 1.12", "encoding": "UTF-8（news/ 下有 Shift_JIS）",
                  "entry_url": "http://127.0.0.1:18080/"},
         "serve": {"start": "./tests_char/serve.sh start", "stop": "./tests_char/serve.sh stop",
                   "health": "GET / 返回 200", "notes": "docker compose，端口 18080"},
         "test_cmd": "./tests_char/run.sh",
         "harness": {"http": "pytest + requests", "browser": "Playwright + Chromium", "screenshots": "tests_char/shots，阈值 0.1%",
                     "layout": [{"path": "tests_char/", "purpose": "全部测试"}]},
         "data": {"source": "tests_char/db/schema.sql + seed.sql（假数据）", "reset": "每个测试前重灌 seed",
                  "accounts": [{"role": "管理员", "how": "seed 里的 admin_test"}]},
         "stubs": [{"what": "Google Analytics", "how": "浏览器里拦截"}],
         "files": [{"path": "tests_char/serve.sh", "purpose": "起停"}, {"path": "tests_char/run.sh", "purpose": "整体测试"}],
         "verification": {"executed": True, "method": "./tests_char/run.sh", "result": "1 passed"},
         "blockers": []}
    if status != '完成':
        r["blockers"] = ["缺 MySQL 镜像"]
        r["verification"] = {"executed": False, "method": "", "result": "未执行"}
    return r


def mcheck(decide, task=None):
    r = {"decide": decide, "summary": f"验收：{decide}",
         "checked": [{"item": "测试命令", "result": "满足" if decide == "通过" else "不满足", "evidence": "run.sh: 3 passed"}],
         "not_verified": [], "deviations": [] if decide == "通过" else ["少了确认页的浏览器用例"]}
    if task:
        r["task"] = task
    return r


def survey():
    return {"summary": "公司网站", "stack": "PHP 7.4", "encoding": "UTF-8",
            "auth": {"method": "admin/login.php 表单", "roles": ["游客", "管理员"], "session": "PHPSESSID，无 CSRF token"},
            "entries": [
                {"name": "contact", "title": "问合せ入力", "kind": "页面", "method": "GET,POST", "path": "/contact/",
                 "files": ["contact/index.php"], "params": ["name form 姓名"], "auth": "公开", "effects": [],
                 "risk": "高", "notes": ""},
                {"name": "admin_login", "title": "后台登录", "kind": "表单提交", "method": "POST", "path": "/admin/login.php",
                 "files": ["admin/login.php"], "params": ["id form", "pw form"], "auth": "公开", "effects": ["写会话"],
                 "risk": "高", "notes": ""}],
            "flows": [{"name": "问合せ", "steps": ["contact 填写", "contact_confirm 送信"], "expect": "显示受付完了"}],
            "data_model": [{"name": "inquiry", "fields": ["id int"], "notes": ""}],
            "external": ["Google Analytics"], "volatile": ["页脚的年份"], "unknowns": []}


def tplan(v='v1', changes=False):
    r = {"summary": f"范围 {v}", "normalize": ["页脚年份换成 <YEAR>"], "conventions": ["测试放 tests_char/test_*.py"],
         "items": [
             {"name": "contact", "title": "问合せ", "entries": ["contact"], "http_cases": ["POST 正常数据跳到确认页"],
              "browser_cases": ["留空姓名看到提示"], "screenshots": ["入力页"], "files": ["tests_char/test_contact.py"],
              "acceptance": ["用例全过"]},
             {"name": "admin", "title": "后台登录", "entries": ["admin_login"], "http_cases": ["正确账号登录跳到后台首页"],
              "browser_cases": [], "screenshots": [], "files": ["tests_char/test_admin.py"], "acceptance": ["用例全过"]}],
         "flows": [{"name": "问合せ", "steps": ["填写", "确认", "送信"], "expect": "受付完了"}],
         "out_of_scope": ["新闻 RSS：外部读取"], "risks": []}
    if changes:
        r["changes"] = [{"issue": "漏了后台", "action": "已修改", "detail": "加 admin"}]
    return r


def stab(decide):
    ok = {"summary_line": "5 passed", "passed": 5, "failed": 0, "failing_tests": []}
    bad = {"summary_line": "4 passed, 1 failed", "passed": 4, "failed": 1, "failing_tests": ["test_contact_shot"]}
    r = {"decide": decide, "summary": f"稳定性：{decide}", "runs": [ok, ok, ok] if decide == "通过" else [ok, bad, ok],
         "flaky": [] if decide == "通过" else ["test_contact_shot：第 2 次失败，疑在动画没停"]}
    if decide != "通过":
        r["task"] = "截图前等动画停下"
    return r


def demo_copy(tmp):
    dst = tmp / 'workflow_demo'
    shutil.copytree(ROOT / 'workflow_demo', dst,
                    ignore=shutil.ignore_patterns('runs', 'work', '*.bak-*', '__pycache__'))
    return dst


def run_demo(demo, entry, replies):
    client = ScriptClient(list(replies))
    client.offline = True
    engine = DSLEngine(client=client, workdir=demo, verbs_root=ROOT / 'verbs', verbose=False)
    error = None
    try:
        engine.run_file(entry)
    except Exception as e:      # noqa: BLE001  出错的情况也要看过程记录
        error = e
    files = sorted((demo / 'runs').glob('*.json'))
    trace = json.loads(files[-1].read_text(encoding='utf-8')) if files else None
    return client, trace, error


def run():
    tmp = Path(tempfile.mkdtemp())
    try:
        # 0. 三张卡：只放行 tests_char 里的两个脚本和本机地址；说明不超过 300 字；技能文件在
        for name in CARDS:
            d = json.loads((ROOT / f'workflow_demo/agents/{name}/agent.json').read_text(encoding='utf-8'))
            tools = d['agentic']['allowed_tools']
            check(len(d['description']) <= 300 and d.get('cost') and all((ROOT / f'workflow_demo/agents/{name}/{s}').is_file() for s in d['skills'])
                  and 'Bash(./tests_char/serve.sh:*)' in tools
                  and all(not t.startswith('Bash(curl') or '127.0.0.1' in t or 'localhost' in t for t in tools),
                  f'{name}：说明、成本、技能齐；能起停副本；curl 只放行本机')
        for name in ('SITE_SURVEYOR', 'SITE_QA'):
            tools = json.loads((ROOT / f'workflow_demo/agents/{name}/agent.json').read_text(encoding='utf-8'))['agentic']['allowed_tools']
            check('Write' not in tools and 'Edit' not in tools, f'{name}：不能写文件')

        # 1. 正常路径
        demo = demo_copy(tmp / 'a')
        replies = [env(), mcheck('通过'), survey(), tplan('v1'), review('需修改'), tplan('v2', changes=True), review('通过'),
                   impl('contact 测试'), mcheck('需修改', '补确认页的浏览器用例'), impl('补确认页', fix_for='补确认页的浏览器用例'),
                   mcheck('通过'), impl('admin 测试'), mcheck('通过'),
                   impl('端到端'), stab('需修改'), impl('等动画'), stab('通过'),
                   project_arch('v1'), review('通过')]
        replies[7]['open_issues'] = ['contact_confirm：& 被双重转义']
        client, t, err = run_demo(demo, 'run_testing.zs', replies)
        check(err is None and t['status'] == 'done', f'跑完：{err}')
        check(len(client.calls) == 19, f'19 次调用（实际 {len(client.calls)}）')
        tasks = [e for e in t['events'] if e['type'] == 'task']
        names = [e['name'] for e in tasks]
        check(names == ['环境搭建', '环境核对', '现状摸底', '测试范围', '范围审查', '范围修改', '范围审查',
                        '测试编写', '测试验收', '测试返工', '测试验收', '测试编写', '测试验收',
                        '端到端场景', '稳定性检查', '稳定修复', '稳定性检查', '约定整理', '约定核对'], f'节点顺序：{names}')
        roles = {e['name']: e['role'] for e in tasks}
        check(roles['环境搭建'] == 'SITE_TESTER' and roles['环境核对'] == 'SITE_QA' and roles['现状摸底'] == 'SITE_SURVEYOR'
              and roles['测试范围'] == 'ARCHITECT' and roles['范围审查'] == 'REVIEWER_GPT' and roles['测试编写'] == 'SITE_TESTER'
              and roles['稳定性检查'] == 'SITE_QA' and roles['约定整理'] == 'ARCHITECT', f'角色：{roles}')
        check('./tests_char/run.sh' in tasks[0]['task'] and 'tests_char' in tasks[0]['task'] and '假数据' in tasks[0]['task'],
              '环境搭建：任务里有固定的测试命令、测试目录和假数据要求')
        check(tasks[2]['context']['serve']['start'] == './tests_char/serve.sh start' and '攻击' in tasks[2]['task'],
              '现状摸底拿到测试环境记录，提示不发攻击输入')
        check(tasks[3]['context']['survey'] == survey(), '测试范围拿到现状摸底')
        check(tasks[7]['context']['current_item']['name'] == 'contact' and tasks[7]['context']['entries'] == survey()['entries']
              and tasks[7]['context']['normalize'] == ['页脚年份换成 <YEAR>'] and tasks[7]['context']['env']['test_cmd'] == './tests_char/run.sh',
              '第一个测试项：拿到本项范围、摸底的入口、规整规则和测试环境（用的是修改后的范围）')
        check(len(tasks[10]['context']['results']) == 2 and tasks[9]['task'].startswith('补确认页的浏览器用例'),
              '返工把 QA 的 task 交给测试工程师，再验收时看到两份实现记录')
        check(tasks[11]['context']['current_item']['name'] == 'admin' and len(tasks[12]['context']['results']) == 1,
              '第二个测试项从头记实现记录')
        check(tasks[13]['context']['flows'] == tplan('v2')['flows'] and set(tasks[13]['context']['items'][0]) == {'name', 'title', 'entries', 'files'},
              '端到端场景拿到 flows 和测试项的概要')
        check(tasks[15]['task'].startswith('截图前等动画停下') and '删掉测试' in tasks[15]['task'], '稳定修复：照 QA 的要求修，不许删测试掩盖')
        cu = tasks[17]['context']
        issues = cu['issues_found']
        check(any(i['item'] == 'contact' and 'contact_confirm：& 被双重转义' in i['issues'] for i in issues)
              and 'risks' in tasks[17]['task'] and 'test_harness' in tasks[17]['task'],
              f'约定整理：拿到写测试时发现的问题清单，要求写进 risks、第一个模块是测试框架：{issues}')
        ct = json.loads((demo / 'work/legacy_site1/CONTRACT.json').read_text(encoding='utf-8'))
        check(ct['source'] == '测试流程' and ct['architecture']['test_cmd'] == './tests_char/run.sh'
              and ct['architecture']['serve'] == './tests_char/serve.sh' and ct['contract_notes'] == [],
              '跑完写了 CONTRACT.json，记了测试命令和起停脚本')

        # 2. 环境一直起不来：返工 2 次后第 3 次跳转报错停下
        demo = demo_copy(tmp / 'b')
        replies = [env('无法完成'), mcheck('需修改', '装 MySQL'), env('无法完成'), mcheck('需修改', '装 MySQL'),
                   env('无法完成'), mcheck('需修改', '装 MySQL'), env('无法完成')]
        client, t, err = run_demo(demo, 'run_testing.zs', replies)
        check(err is not None and '跳转 e 超过最大 2 次' in str(err) and t['status'] == 'error',
              f'环境起不来：返工 2 次后停下，不往下摸底（{str(err)[:60]}）')
        check(len(client.calls) == 7 and not (demo / 'work/legacy_site1/CONTRACT.json').exists(), '7 次调用，没写约定')

        # 3. 交接：改项目流程从约定里读测试命令
        demo = demo_copy(tmp / 'c')
        (demo / 'work/todo_site1').mkdir(parents=True)
        a = project_arch('v0')
        a['test_cmd'] = './tests_char/run.sh'
        (demo / 'work/todo_site1/CONTRACT.json').write_text(json.dumps(
            {'version': 1, 'source': '测试流程', 'architecture': a, 'contract_notes': [], 'history': [], 'warnings': []},
            ensure_ascii=False), encoding='utf-8')
        client, t, err = run_demo(demo, 'run_change.zs', [])
        first = [e for e in t['events'] if e['type'] == 'task'][0]
        check(first['name'] == '基线核对' and './tests_char/run.sh' in first['task'] and 'pytest' not in first['task'],
              '改项目流程：基线核对用约定里的测试命令')
        demo = demo_copy(tmp / 'd')
        (demo / 'work/todo_site1').mkdir(parents=True)
        (demo / 'work/todo_site1/CONTRACT.json').write_text(json.dumps(
            {'version': 1, 'source': '整项目流程', 'architecture': project_arch('v0'), 'contract_notes': [], 'history': [], 'warnings': []},
            ensure_ascii=False), encoding='utf-8')
        client, t, err = run_demo(demo, 'run_change.zs', [])
        first = [e for e in t['events'] if e['type'] == 'task'][0]
        check('.venv/bin/python -m pytest -q' in first['task'], '约定里没记测试命令：照旧用默认的 pytest')
        print('wf testing passed')
    finally:
        shutil.rmtree(tmp)


if __name__ == '__main__':
    run()
