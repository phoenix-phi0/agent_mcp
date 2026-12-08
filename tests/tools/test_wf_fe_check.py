import sys as _sys, pathlib as _pl
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[2]))  # 项目根，run_all 不设 PYTHONPATH
"""前端检查流程（workflow_demo/fe_check.wf）：在临时目录的小站上真跑指令节点（起停、每页巡检、交互复跑、抽查依据），
模型步骤（摸底、看图、交互检查、汇总）用假回复。核对步骤顺序、谁上场、每步看得到什么、确认和重判、停下交给人的几种情况。

1. 正常：摸底 → 起服务 → 每页巡检 + 看图 → 交互检查 → 每个脚本复跑 → 停服务 → 汇总（停下等人确认）→ 确认后抽查依据通过 → 结束。
2. 依据对不上：确认后抽查失败 → 依据重判（同一张卡，看得到上一版和对不上的地方）→ 再停下等确认 → 结束；整份把握低 → 交给人判。
3. 摸底没做成：停在 HUMAN 摸底卡住，不起服务。
4. 服务起不来（没有 serve.sh）：停在 HUMAN 起不来，不巡检、不调后面的模型。
没装 playwright（/opt/kg_pw_venv）时跳过真跑。
"""
import json
import shutil
import socket
import uuid
from pathlib import Path

from dsl.client import ScriptClient
from tools import workflow_ctl as wc

ROOT = Path(__file__).resolve().parents[2]
PW = Path("/opt/kg_pw_venv/bin/python")

_here = str(Path(__file__).resolve().parent)
if _here not in _sys.path:
    _sys.path.insert(0, _here)
from test_fe_tools import make_site   # noqa: E402  同一个有毛病的小站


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


def client(replies):
    c = ScriptClient(list(replies))
    c.offline = True
    return c


def setup(tmp, with_serve=True):
    demo = tmp / 'workflow_demo'
    shutil.copytree(ROOT / 'workflow_demo', demo, ignore=shutil.ignore_patterns('runs', 'work', '*.bak-*', '__pycache__'))
    site_dir = demo / 'work' / 'fe_site'
    site_dir.mkdir(parents=True)
    site = make_site(site_dir, free_port())
    if not with_serve:
        (site_dir / 'fe_check' / 'serve.sh').unlink()
    return demo, site_dir, site


def survey(site, status='完成'):
    return {'status': status, 'summary': '三个静态页的小站，python http.server 起', 'base_url': site['base_url'],
            'login': site['login'], 'accounts': site['accounts'], 'pages': [
                {'name': p['name'], 'path': p['path'], 'role': p['role'], 'purpose': '检查用', **({'ready': p['ready']} if p.get('ready') else {})}
                for p in site['pages']],
            'residue': [], 'skip': [], 'blockers': [] if status == '完成' else ['端口被占用']}


def review(page, shot):
    return {'summary': f'{page} 看过了', 'checked': [shot], 'findings': [], 'dismissed': []}


INTERACT = {'status': '完成', 'summary': '写了保存按钮的检查', 'scripts': [{'name': 'save', 'page': '后台', 'covers': ['点保存的反馈']}],
            'verification': {'executed': True, 'method': 'fe_tools.py interact', 'result': '1 通过 1 失败'},
            'findings': [], 'open_issues': []}


def findings(evid, grade='高'):
    return {'decide': '有问题', 'summary': '两条', '把握': grade, 'dropped': [],
            'findings': [{'id': 'F1', 'title': '点保存没有任何反馈', 'page': '后台', 'viewport': 0, 'kind': '交互', 'severity': '中',
                          'what': '点保存以后页面上什么都没变', 'expect': '要有成功或失败的提示', '把握': grade,
                          '依据': evid}],
            'task': '1. 后台点保存以后要有提示（F1）：现在什么都不显示；应该显示成功或失败；验证：点保存后 #msg 有文字'}


def start(demo, site_dir, c):
    return wc.start(demo, entry='run_fe_check.zs', mode='auto', wait=True, client=c,
                    vars={'project': 'fe_site', 'wt': '关', 'wt_root': str(demo / 'work'), 'viewports': '390,1280',
                          'content': '测试用的小站'})


def names(s):
    return [x['name'] for x in s['steps']]


def run():
    if not PW.is_file():
        print('  - 跳过：没有装了 playwright 的 python（/opt/kg_pw_venv）')
        print('wf fe check passed')
        return
    tmp = ROOT / 'data/tmp' / f'wf_fe_{uuid.uuid4().hex[:6]}'
    tmp.mkdir(parents=True)
    try:
        # 1. 正常走完
        demo, site_dir, site = setup(tmp / 'a')
        sv = survey(site)
        c = client([sv, review('坏页面', 'fe_check/shots/坏页面_390.png'), review('好页面', 'fe_check/shots/好页面_390.png'),
                    review('后台', 'fe_check/shots/后台_390.png'), INTERACT,
                    findings([{'出处': 'interact:save', '原文': '点保存以后要有提示'}])])
        s = start(demo, site_dir, c)
        pd = s.get('pending', {})
        check(s['status'] == 'waiting' and pd.get('name') == '汇总' and pd.get('phase') == 'after',
              f'汇总写了「确认 之后」：清单出来先停下等人看（{s["status"]} {pd.get("name")} {s.get("error")}）')
        want = ['页面摸底', '起服务'] + ['巡检', '看图'] * 3 + ['交互检查', '复跑交互', '停服务', '汇总']
        check(names(s) == want, f'步骤顺序：{names(s)}')
        roles = [x['role'] for x in s['steps']]
        check(roles[0] == 'FE_SURVEYOR' and roles[3] == 'FE_INSPECTOR' and 'FE_INTERACTOR' in roles and roles[-1] == 'FE_QA'
              and len(c.calls) == 6, f'谁上场：摸底、看图×3、交互、汇总，指令节点不消耗模型回复（{roles}）')
        scan = json.loads((site_dir / 'fe_check' / 'scan.json').read_text(encoding='utf-8'))
        check({r['page'] for r in scan['rows']} == {'坏页面', '好页面', '后台'} and len({p['id'] for p in scan['problems']}) == len(scan['problems']),
              '每页巡检一次，都并进 scan.json，编号不重复')
        look = c.calls[1]['prompt']
        check('坏页面_390.png' in look and '坏页面_1280.png' in look and 'boom' in look and '好页面_390.png' not in look,
              '看图的人看得到这一页两个宽度的截图和机器报的问题，看不到别的页的截图')
        check('save' in json.dumps(json.loads((site_dir / 'fe_check' / 'interact.json').read_text(encoding='utf-8')), ensure_ascii=False),
              '交互脚本由机器人复跑了一次，结果写进 interact.json')
        last = c.calls[-1]['prompt']
        check('reviews' in last and '坏页面 看过了' in last and 'interact' in last and 'scan.json' in last,
              '汇总的人看得到每页的看图结果、交互检查记录，任务里写了读 scan.json')
        check(not (site_dir / 'fe_check' / 'server.pid').exists(), '汇总之前把服务停了')
        s2 = wc.approve(s['run'], attempt=pd['attempt'], wait=True, client=c)
        s2 = wc.status(s['run']) if s2.get('status') == 'running' else s2
        check(s2['status'] == 'done' and names(s2)[-1] == '抽查依据' and s2['steps'][-1]['status'] == 'ok',
              f'人确认后抽查依据对得上，流程结束（{s2["status"]} {names(s2)[-2:]}）')

        # 2. 依据对不上 → 重判；重判后整份把握低 → 人判
        demo, site_dir, site = setup(tmp / 'b')
        sv = survey(site)
        bad = findings([{'出处': 'interact:save', '原文': '瞎编的检查说明'}])
        fixed_low = findings([{'出处': 'interact:save', '原文': '点保存以后要有提示'}], grade='低')
        c = client([sv] + [review(p['name'], 'x.png') for p in site['pages']] + [INTERACT, bad, fixed_low])
        s = start(demo, site_dir, c)
        s = wc.approve(s['run'], attempt=s['pending']['attempt'], wait=True, client=c)
        pd = s.get('pending', {})
        check(s['status'] == 'waiting' and pd.get('name') == '依据重判' and pd.get('phase') == 'after'
              and names(s)[-2:] == ['抽查依据', '依据重判'], f'依据对不上：重判后再停下等确认（{names(s)[-3:]}）')
        p = c.calls[-1]['prompt']
        check('瞎编的检查说明' in p and 'bad' in p and 'previous' in p, '重判的人看得到上一版清单和哪几条对不上')
        s = wc.approve(s['run'], attempt=pd['attempt'], wait=True, client=c)
        check(s['status'] == 'waiting' and s['pending']['name'] == '人判清单' and s['pending']['role'] == 'HUMAN',
              f'重判后整份把握低：交给人判（{s.get("pending", {}).get("name")}）')

        # 3. 摸底没做成
        demo, site_dir, site = setup(tmp / 'c')
        c = client([survey(site, status='无法完成')])
        s = start(demo, site_dir, c)
        check(s['status'] == 'waiting' and s['pending']['name'] == '摸底卡住' and names(s) == ['页面摸底', '摸底卡住'],
              f'摸底没做成：停下交给人，不起服务（{names(s)}）')

        # 4. 起不来
        demo, site_dir, site = setup(tmp / 'd', with_serve=False)
        c = client([survey(site)])
        s = start(demo, site_dir, c)
        check(s['status'] == 'waiting' and s['pending']['name'] == '起不来' and names(s) == ['页面摸底', '起服务', '起不来']
              and len(c.calls) == 1, f'服务起不来：停下交给人，不巡检、不调后面的模型（{names(s)}）')

        # 格式的规矩
        from tools import wf_submit
        fmt = lambda n: wf_submit.load_format(ROOT / 'workflow_demo', n)
        ok = findings([{'出处': 'scan#3', '原文': 'boom'}])
        check(not wf_submit.validate(fmt('fe_findings'), ok), 'fe_findings：合格的能过')
        check(wf_submit.validate(fmt('fe_findings'), {k: v for k, v in ok.items() if k != 'task'}), 'fe_findings：有问题没写 task，不收')
        check(wf_submit.validate(fmt('fe_findings'), dict(ok, decide='没问题')), 'fe_findings：说没问题却列了问题，不收')
        check(wf_submit.validate(fmt('fe_findings'), dict(ok, findings=[dict(ok['findings'][0], 把握='低')])),
              'fe_findings：有一条把握低、整份却写高，不收')
        check(wf_submit.validate(fmt('fe_findings'), dict(ok, findings=[dict(ok['findings'][0], 依据=[])])), 'fe_findings：没有依据，不收')
        sv_bad = dict(survey({'base_url': 'http://example.com/', 'login': None, 'accounts': {}, 'pages': [
            {'name': 'a', 'path': '/', 'role': ''}]}))
        check(wf_submit.validate(fmt('fe_survey'), sv_bad), 'fe_survey：base_url 不是本机，不收')
        check(wf_submit.validate(fmt('fe_survey'), dict(survey(site), blockers=['x'])), 'fe_survey：说完成却有 blockers，不收')
        check(not wf_submit.validate(fmt('fe_survey'), dict(survey(site), login=None)), 'fe_survey：不用登录写 null，能过')

        # 入口：参数声明、默认开工作树
        entry = (ROOT / 'workflow_demo' / 'run_fe_check.zs').read_text(encoding='utf-8')
        check('# 参数：content? project? wt? repo?' in entry and '设 wt = {wt 或 开}' in entry and 'app.db' in entry,
              '入口：默认开工作树（没有真实数据库），默认说明里写了不碰 kg_v4/app.db')
        print('wf fe check passed')
    finally:
        for pid in tmp.glob('*/workflow_demo/work/fe_site/fe_check/server.pid'):
            import subprocess
            subprocess.run(['bash', '-c', f'kill -TERM -$(cat {pid})'], capture_output=True)
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == '__main__':
    run()
