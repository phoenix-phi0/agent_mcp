import sys as _sys, pathlib as _pl
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[2]))  # 项目根，run_all 不设 PYTHONPATH
"""实验任务流程（workflow_demo/exp_task_workflow.wf，入口 run_exp_task.zs）的离线剧本测试：
模型步骤用假回复，指令节点（exp_check、dir_test、check_evidence）在 data/tmp 下的临时实验目录里真跑。

1. 正常一条龙：规划（停下等人看）→ 写代码 → 本机检查（真跑测试）→ 预登记冻结 → 碰留出数据的汇总 → 判线（按 PREREG 复算）
   → 收尾写总表条目 → 报告；EXPERIMENTS.jsonl 一行（PREREG 哈希、留出评了 1 次、运行记录、报告路径）。
2. 规划后人改清单：approve 带改后的清单（删一步、改一步）；执行中停在人工决定时 edit_plan 改没跑的步骤。
3. 花钱步停下等人：不同意 → 这一步和后面的都不做，直接收尾（中止）；标了不花钱却有费用 → 报错停下。
4. 验收不过返工再过；返工 2 次还不过 → 交给人，人不通过就到此停下。
5. 没冻结预登记就判线 → 报错停下，不调工程师。
6. PREREG 冻结后被改 → 判线前报错停下。
另：判线写的数和 PREREG 公式算的不一样 → 报错；同一轮留出集评第二次 → 报错；结果里有凭证 → 报错。
"""
import hashlib
import json
import shutil
import uuid
from pathlib import Path

from dsl.client import ScriptClient
from tools import workflow_ctl as wc

ROOT = Path(__file__).resolve().parents[2]
EXP = 'rigt'


def check(cond, msg):
    if not cond:
        raise AssertionError(msg)
    print('  ✓', msg)


def client(replies):
    c = ScriptClient(list(replies))
    c.offline = True
    return c


def setup(tmp):
    demo = tmp / 'workflow_demo'
    shutil.copytree(ROOT / 'workflow_demo', demo, ignore=shutil.ignore_patterns('runs', 'work', '*.bak-*', '__pycache__'))
    d = demo / 'work' / EXP
    (d / 'tests').mkdir(parents=True)
    (d / 'README.md').write_text('# 测试用实验目录\n', encoding='utf-8')
    (d / 'train.py').write_text('print("train")\n', encoding='utf-8')
    (d / 'tests' / 'test_ok.py').write_text('print("ok")\n', encoding='utf-8')
    (d / 'tests' / 'test_bad.py').write_text('raise SystemExit(1)\n', encoding='utf-8')
    (d / 'PREREG.json').write_text(json.dumps(PREREG, ensure_ascii=False), encoding='utf-8')
    (d / 'results.json').write_text(json.dumps({'acc_new': 0.734, 'acc_base': 0.701}), encoding='utf-8')
    return demo, d


PREREG = {'hypothesis': '新模型比基线高', 'metric': '留出集准确率', 'formula': 'acc_new - acc_base',
          'threshold': 0.02, 'pass_if': '>=', 'splits': '训练 train、验证 dev、留出 test', 'holdout': 'test 只评一次'}


def st(name, kind, outputs=(), spend='否', cost='0', holdout='否', test='', platform='本机'):
    return {'name': name, 'type': kind, 'detail': f'做{name}', 'inputs': [], 'outputs': list(outputs),
            'acceptance': f'{name}的输出都在', 'estimate': {'platform': platform, 'gpu_hours': 0, 'cost': cost},
            'spend': spend, 'holdout': holdout, 'test': test}


def plan(steps, pid='R9'):
    return {'id': pid, 'summary': '测试用的一轮实验', 'hypothesis': '新模型比基线高 2 个点', 'steps': steps}


def done(what, outputs=(), status='完成', decision=None, secret=''):
    r = {'status': status, 'summary': f'做完{what}{secret}', 'outputs': [{'path': p} for p in outputs],
         'logs': [], 'open_issues': []}
    if decision:
        r['decision'] = decision
    return r


def acc(decide='通过', grade='高', task=None):
    r = {'decide': decide, 'summary': f'验收：{decide}', '把握': grade,
         'checked': [{'item': '输出都在', 'result': '满足' if decide == '通过' else '不满足',
                      '依据': [{'出处': 'README.md:1', '原文': '# 测试用实验目录'}], '把握': grade}]}
    if task:
        r['task'] = task
    if decide == '需裁决':
        r['question'] = '验收条件有两种理解'
    return r


def ledger(pid='R9', status='完成'):
    return {'id': pid, 'summary': '测试用的一轮实验', 'hypothesis': '新模型比基线高 2 个点', 'splits': 'train/dev/test',
            'platform': '本机', 'job_ids': [], 'status': status, 'conclusion': '过线，0.033 >= 0.02',
            'cost': '0', 'next': [{'kind': '下一轮需求', 'text': '换更大的数据再验一次'}]}


REPORT = {'状态': '完成', '结果': '写了报告', '种类': '汇总报告', '标题': 'R9 实验报告', '正文': '结论：过线',
          '依据': [{'出处': 'ledger', '原文': '过线'}], '把握': '高'}
DECISION = {'formula': 'acc_new - acc_base', 'inputs': {'acc_new': 0.734, 'acc_base': 0.701}, 'value': 0.033, 'verdict': '过线'}


def start(demo, c, **extra):
    return wc.start(demo, entry='run_exp_task.zs', mode='auto', wait=True, client=c,
                    vars={'content': '测试需求：验证新模型', 'exp_dir': EXP, 'exp_root': str(demo / 'work'), **extra})


def go(s, c, **kw):
    """规划停在「确认 之后」：approve（可带改后的清单）往下走。"""
    pd = s.get('pending', {})
    check(s['status'] == 'waiting' and pd.get('name') == '规划' and pd.get('phase') == 'after',
          f'规划完先停下让人看清单（{s["status"]} {pd.get("name")} {s.get("error")}）')
    s = wc.approve(s['run'], attempt=pd['attempt'], wait=True, client=c, **kw)
    return wc.status(s['run']) if s.get('status') == 'running' else s


def names(s):
    return [x['name'] for x in s['steps']]


def roles(s):
    return [x['role'] for x in s['steps']]


def rows(d):
    p = d / 'EXPERIMENTS.jsonl'
    return [json.loads(x) for x in p.read_text(encoding='utf-8').splitlines()] if p.is_file() else []


def failed(s, word):
    """受控运行里节点报错：停在这一步（pending.reason=error），last_error 写着原因；返回 (是否, 原因, 停在哪一步)。"""
    pd = s.get('pending') or {}
    err = str(pd.get('last_error') or s.get('error') or '')
    return s['status'] == 'waiting' and pd.get('reason') == 'error' and word in err, err, pd.get('name')


def run():
    (ROOT / 'data/tmp').mkdir(parents=True, exist_ok=True)
    tmp = ROOT / 'data/tmp' / f'wf_exp_{uuid.uuid4().hex[:6]}'
    tmp.mkdir(parents=True)
    try:
        # 1. 正常一条龙
        demo, d = setup(tmp / 'a')
        steps = [st('写训练脚本', '写代码', ['train.py']),
                 st('本机测试', '本机检查', ['train.py'], test='tests/test_ok.py'),
                 st('冻结预登记', '预登记冻结', ['PREREG.json']),
                 st('评留出集', '汇总', ['results.json'], holdout='是'),
                 st('判线', '判线')]
        c = client([plan(steps), done('写代码', ['train.py']), acc(), done('冻结', ['PREREG.json']), acc(),
                    done('评留出集', ['results.json']), acc(), done('判线', decision=DECISION), acc(),
                    ledger(), REPORT])
        s = start(demo, c)
        check(names(s) == ['规划'] and roles(s) == ['EXP_PLANNER'] and len(c.calls) == 1, f'先只规划（{names(s)}）')
        check('测试需求：验证新模型' in c.calls[0]['prompt'] and f'work/{EXP}' in c.calls[0]['prompt'],
              '规划的人看得到需求（content）和实验目录（exp_dir）')
        s = go(s, c)
        check(s['status'] == 'done', f'一条龙跑完（{s["status"]} {s.get("error")} {s.get("pending")} {names(s)}）')
        want = (['规划']
                + ['执行前检查', '执行', '执行后检查', '验收', '抽查依据']
                + ['执行前检查', '本机测试', '执行后检查']
                + ['执行前检查', '执行', '执行后检查', '验收', '抽查依据'] * 3
                + ['收尾', '总表查凭证', '写报告', '报告查凭证'])
        check(names(s) == want, f'步骤顺序：{names(s)}')
        rs = roles(s)
        check(rs.count('EXP_ENGINEER') == 4 and rs.count('ACCEPTOR') == 4 and rs[-2] == 'SCRIBE' and rs[-4] == 'EXP_PLANNER'
              and len(c.calls) == 11, f'谁上场：工程师 4 次、验收 4 次、本机检查不调模型、收尾规划员、报告记录员（{len(c.calls)} 次调用）')
        check(rs.count('HUMAN') == 0, '不花钱、没有人工决定：一路不停')
        ex = c.calls[1]['prompt']
        check('写训练脚本' in ex and 'prereg' in ex and 'done' in ex, '工程师看得到这一步、已冻结的预登记、前面的结果')
        jl = c.calls[7]['prompt']
        check('PREREG.json' in jl and hashlib.sha256((d / 'PREREG.json').read_bytes()).hexdigest() in jl,
              '判线的工程师看得到冻结的 PREREG 路径和 sha256')
        tr = wc.status(s['run'], detail=True)
        r = rows(d)
        sha = hashlib.sha256((d / 'PREREG.json').read_bytes()).hexdigest()
        check(len(r) == 1 and r[0]['id'] == 'R9' and r[0]['prereg_sha256'] == sha and r[0]['prereg_path'] == 'PREREG.json'
              and r[0]['holdout_evals'] == 1 and r[0]['run_log'].startswith('runs/') and r[0]['status'] == '完成',
              f'实验总表一行：编号、PREREG 哈希、留出评了 1 次、运行记录（{ {k: r[0].get(k) for k in ("id", "holdout_evals", "run_log")} if r else r}）')
        check(r[0]['report'] and (d / r[0]['report']).is_file() and '过线' in (d / r[0]['report']).read_text(encoding='utf-8')
              and r[0]['next'][0]['kind'] == '下一轮需求', '报告写进 reports/，总表带下一步建议')
        del tr

        # 2. 规划后人改清单：approve 带改后的清单（删掉写代码、改本机检查的测试）
        demo, d = setup(tmp / 'b')
        steps = [st('写训练脚本', '写代码', ['train.py']), st('本机测试', '本机检查', ['train.py'], test='tests/test_bad.py')]
        edited = plan([dict(steps[1], test='tests/test_ok.py')])
        c = client([plan(steps), ledger(), REPORT])
        s = go(start(demo, c), c, result=edited)
        check(s['status'] == 'done' and '执行' not in names(s) and names(s).count('本机测试') == 1
              and len(c.calls) == 3, f'人改过的清单生效：写代码那步删了，本机测试换成能过的（{names(s)}）')
        #    执行中停在人工决定：edit_plan 改后面没跑的步骤
        demo, d = setup(tmp / 'b2')
        steps = [st('写训练脚本', '写代码', ['train.py']), st('选方案', '人工决定'), st('本机测试', '本机检查', test='tests/test_bad.py')]
        c = client([plan(steps), done('写代码', ['train.py']), acc(), ledger(), REPORT])
        s = go(start(demo, c), c)
        pd = s.get('pending', {})
        check(s['status'] == 'waiting' and pd.get('name') == '人工决定' and pd.get('role') == 'HUMAN',
              f'人工决定：停下等人（{pd.get("name")} {s.get("error")}）')
        p = wc.plan(s['run'])
        # 正在等人的那步已经跑过执行前检查（指令节点 ok），plan 里算 done；没开始的是 todo，只有它能改
        check([x['state'] for x in p['rows']] == ['done', 'done', 'todo'] and p['editable'], f'plan 看得到每步状态（{[x["state"] for x in p["rows"]]}）')
        items = [x['item'] for x in p['rows']]
        s = wc.edit_plan(s['run'], tasks=items[:2] + [dict(items[2], name='本机测试改', test='tests/test_ok.py')], client=c)
        s = wc.submit(s['run'], done('选方案'), wait=True, client=c)
        s = wc.status(s['run']) if s.get('status') == 'running' else s
        check(s['status'] == 'done' and '本机测试' in names(s), f'edit_plan 改了没跑的步骤，人交决定后接着跑完（{s["status"]} {s.get("error")}）')
        t = json.loads(Path(s['run']).read_text(encoding='utf-8'))
        test_ev = [e for e in t['events'] if e.get('type') == 'task' and e.get('name') == '本机测试']
        check(test_ev and test_ev[-1]['result']['状态'] == '成功', '跑的是改后的测试（tests/test_ok.py）')

        # 3. 花钱步停下等人
        demo, d = setup(tmp / 'c')
        steps = [st('提交 Colab', '提交运行', ['colab:job'], spend='是', cost='¥12', platform='Colab'), st('判线', '判线')]
        c = client([plan(steps), ledger(status='中止'), REPORT])
        s = go(start(demo, c), c)
        pd = s.get('pending', {})
        check(s['status'] == 'waiting' and pd.get('name') == '花钱确认' and pd.get('role') == 'HUMAN' and len(c.calls) == 1,
              f'花钱的步骤执行前停下等人，不调工程师（{pd.get("name")} {s.get("error")}）')
        s = wc.submit(s['run'], {'decide': '不同意', 'note': '这周没预算'}, wait=True, client=c)
        s = wc.status(s['run']) if s.get('status') == 'running' else s
        check(s['status'] == 'done' and '执行' not in names(s) and names(s).count('执行前检查') == 1 and names(s)[-4] == '收尾',
              f'不同意：这一步和后面的判线都不做，直接收尾（{names(s)}）')
        check('这周没预算' in c.calls[1]['prompt'] and rows(d)[0]['status'] == '中止', '收尾看得到中止原因，总表记中止')
        #    同意就执行
        demo, d = setup(tmp / 'c2')
        c = client([plan([steps[0], st('取回结果', '监控取回', ['results.json'], platform='Colab')]),
                    done('提交', status='等待中'), acc(), acc(), ledger(), REPORT])
        s = go(start(demo, c), c)
        s = wc.submit(s['run'], {'decide': '同意', 'note': '上限 ¥15'}, wait=True, client=c)
        s = wc.status(s['run']) if s.get('status') == 'running' else s
        pd = s.get('pending', {})
        check(s['status'] == 'waiting' and names(s).count('执行') == 1 and pd.get('name') == '监控取回' and pd.get('phase') == 'before',
              f'同意：执行，提交运行可以交等待中；监控取回开始前停下（{pd.get("name")} {s.get("error")}）')
        s = wc.submit(s['run'], done('人看了平台、取回了', ['results.json']), wait=True, client=c)
        s = wc.status(s['run']) if s.get('status') == 'running' else s
        check(s['status'] == 'done' and len(c.calls) == 6 and names(s).count('验收') == 2,
              f'监控取回由人直接交结果，照常查输出、验收，不调工程师（{s.get("error")} {len(c.calls)}）')
        #    标了不花钱却有费用
        demo, d = setup(tmp / 'c3')
        c = client([plan([st('偷偷花钱', '提交运行', spend='否', cost='¥5')]), done('x')])
        s = go(start(demo, c), c)
        bad, err, at = failed(s, '花钱')
        check(bad and at == '执行前检查' and len(c.calls) == 1, f'预计 ¥5 却标不花钱：执行前报错停下（{at}：{err[:160]}）')

        # 4. 验收不过返工再过
        demo, d = setup(tmp / 'd')
        c = client([plan([st('写训练脚本', '写代码', ['train.py'])]), done('写代码', ['train.py']),
                    acc('需修改', task='train.py 要打印损失'), done('返工', ['train.py']), acc(), ledger(), REPORT])
        s = go(start(demo, c), c)
        check(s['status'] == 'done' and names(s)[1:9] == ['执行前检查', '执行', '执行后检查', '验收', '抽查依据', '返工', '执行后检查', '验收'],
              f'验收不过 → 返工 → 再查再验收，过了往下走（{names(s)}）')
        check('train.py 要打印损失' in c.calls[3]['prompt'] and 'bad' in c.calls[3]['prompt'], '返工的工程师看得到验收提的要求')
        #    输出缺了（机器查出来）也返工；返工 2 次还不过 → 交给人，人不通过就停下
        demo, d = setup(tmp / 'd2')
        c = client([plan([st('写模型', '写代码', ['model.py']), st('判线', '判线')]),
                    done('写模型'), done('返工1'), done('返工2'), ledger(status='中止'), REPORT])
        s = go(start(demo, c), c)
        pd = s.get('pending', {})
        check(s['status'] == 'waiting' and pd.get('name') == '验收交给人' and names(s).count('返工') == 2
              and '验收' not in names(s), f'输出 model.py 一直不在：机器查出来返工 2 次，再交给人（{names(s)}）')
        s = wc.submit(s['run'], dict(acc('需修改', task='还是没有 model.py')), wait=True, client=c)
        s = wc.status(s['run']) if s.get('status') == 'running' else s
        check(s['status'] == 'done' and names(s).count('执行前检查') == 1 and rows(d)[0]['status'] == '中止',
              f'人判不通过：后面的判线不做，收尾（{names(s)}）')

        # 5. 没冻结预登记就判线
        demo, d = setup(tmp / 'e')
        c = client([plan([st('判线', '判线')]), done('判线', decision=DECISION)])
        s = go(start(demo, c), c)
        bad, err, at = failed(s, '预登记')
        check(bad and at == '执行前检查' and len(c.calls) == 1,
              f'没冻结预登记就判线：执行前报错停下，不调工程师（{at}：{err[:160]}）')
        check(not rows(d), '报错停下：不写实验总表')

        # 6. PREREG 冻结后被改
        demo, d = setup(tmp / 'f')
        steps = [st('冻结预登记', '预登记冻结', ['PREREG.json']), st('看一眼', '人工决定'), st('判线', '判线')]
        c = client([plan(steps), done('冻结', ['PREREG.json']), acc(), done('判线', decision=DECISION)])
        s = go(start(demo, c), c)
        check(s['status'] == 'waiting' and s['pending']['name'] == '人工决定', '冻结后停在人工决定')
        (d / 'PREREG.json').write_text(json.dumps(dict(PREREG, threshold=0.01)), encoding='utf-8')
        s = wc.submit(s['run'], done('看一眼'), wait=True, client=c)
        s = wc.status(s['run']) if s.get('status') == 'running' else s
        bad, err, at = failed(s, '冻结后被改')
        # 冻结之后的每次检查都核对哈希：改完后的第一次检查（人工决定这步的执行后检查）就报错，判线的工程师不会被调
        check(bad and at in ('执行后检查', '执行前检查') and len(c.calls) == 3, f'PREREG 被改：报错停下，不判线（{at}：{err[:160]}）')

        # 另：判线的数和公式对不上；同一轮留出集评两次；结果里有凭证
        demo, d = setup(tmp / 'g')
        steps = [st('冻结预登记', '预登记冻结', ['PREREG.json']), st('判线', '判线')]
        c = client([plan(steps), done('冻结', ['PREREG.json']), acc(), done('判线', decision=dict(DECISION, value=0.05))])
        s = go(start(demo, c), c)
        bad, err, at = failed(s, '公式')
        check(bad and at == '执行后检查', f'判线写的数和 PREREG 公式算的不一样：执行后报错停下（{at}：{err[:160]}）')
        demo, d = setup(tmp / 'h')
        steps = [st('冻结预登记', '预登记冻结', ['PREREG.json']), st('评一次', '汇总', holdout='是'), st('再评一次', '汇总', holdout='是')]
        c = client([plan(steps), done('冻结', ['PREREG.json']), acc(), done('评一次'), acc(), done('再评')])
        s = go(start(demo, c), c)
        bad, err, at = failed(s, '只能评一次')
        check(bad and at == '执行前检查' and len(c.calls) == 5, f'同一轮留出集评第二次：执行前报错停下（{at}：{err[:160]}）')
        demo, d = setup(tmp / 'i')
        c = client([plan([st('写训练脚本', '写代码', ['train.py'])]),
                    done('写代码', ['train.py'], secret=' token: ghp_' + 'a1B2' * 9)])
        s = go(start(demo, c), c)
        bad, err, at = failed(s, '凭证')
        check(bad and at == '执行后检查' and 'ghp_' not in err, f'结果里有凭证：执行后报错停下，报错里不打印（{at}：{err[:160]}）')

        # 入口：参数声明用 exp_dir，不用 project（会议室「交给流程」会把 project 默认填成新目录）
        entry = (ROOT / 'workflow_demo' / 'run_exp_task.zs').read_text(encoding='utf-8')
        decl = next(x for x in entry.splitlines() if x.startswith('# 参数：'))
        check('content?' in decl and 'exp_dir?' in decl and 'planner?' in decl and 'budget?' in decl and 'project' not in decl
              and '设 exp_dir = {exp_dir 或 rig}' in entry, f'入口参数：{decl}')
        print('wf exp_task passed')
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == '__main__':
    run()
