import sys as _sys, pathlib as _pl
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[2]))  # 项目根，run_all 不设 PYTHONPATH
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parent))
"""实验任务流程 v5（workflow_demo/exp_task_v5.wf，入口 run_exp_task_v5.zs）的硬规矩离线剧本测试。

v5 只改上下文（精简 done、各节点白名单，见 test_wf_exp_ctx.py），v4 的硬规矩要原样保留：
1. v4 的全部剧本（tests/tools/test_wf_exp_task_v4.py 的 run：花钱确认、exprun 全链路、不同意 / confirm 不放行就不提交、
   cost_cap_cny、二级调度派花钱提交被拦、COST_LIMIT_EXCEEDED 自动超费停机不重试、stop 报 PLATFORM_UNSUPPORTED 不卡住、
   没冻结预登记就提交运行报错）换成 v5 入口重跑一遍（每次启动都核对跑的是 exp_task_v5.wf）。
2. 预登记冻结：冻结后 PREREG 被改 → 报错停下，不判线；没冻结就判线 → 执行前报错停下，不调工程师。
3. 判线复算：判线写的数和 PREREG 公式算的不一样 → 执行后报错停下；算对了过验收，精简记录里留着机器复算的 decision。
4. 留出集每轮只评一次：第二次碰留出数据 → 执行前报错停下。
5. 二级调度不能派判线、预登记冻结、碰留出数据、花钱（spend=是）：流程拦下、不执行，done 里记 refused / blocked 交回总调度。
"""
import json
import os
import shutil
import uuid

from tools import workflow_ctl as wc
import test_wf_exp_task as v1
import test_wf_exp_task_v3 as v3
import test_wf_exp_task_v4 as v4

ROOT = v1.ROOT
check, st, plan, done, acc, ledger, REPORT, names, roles, DECISION = (
    v1.check, v1.st, v1.plan, v1.done, v1.acc, v1.ledger, v1.REPORT, v1.names, v1.roles, v1.DECISION)
job, finish, submit, go = v3.job, v3.finish, v3.submit, v3.go
STARTED = []


def start(demo, c):
    s = wc.start(demo, entry='run_exp_task_v5.zs', mode='auto', wait=True, client=c,
                 vars={'content': '测试需求：验证新模型', 'exp_dir': v1.EXP, 'exp_root': str(demo / 'work')})
    script = json.loads(v4.trace_path(s).read_text(encoding='utf-8'))['script']
    STARTED.append(script.startswith('# 实验任务流程 v5'))
    return s


def ctx(prompt):
    line = next(x for x in prompt.splitlines() if x.startswith('参考文本：'))
    return json.loads(line[len('参考文本：'):])


def freeze():
    return [job(st('冻结预登记', '预登记冻结', ['PREREG.json'])), done('冻结', ['PREREG.json']), acc()]


OUTLINE = plan([st('冻结预登记', '预登记冻结', ['PREREG.json']), st('判线', '判线')])


def run():
    # 1. v4 的全部剧本换成 v5 入口
    old = v4.start
    v4.start = start
    try:
        v4.run()
    finally:
        v4.start = old
    check(len(STARTED) == 7 and all(STARTED), f'上面 v4 的剧本都是用 run_exp_task_v5.zs 跑的 exp_task_v5.wf（{len(STARTED)} 次启动）')

    (ROOT / 'data/tmp').mkdir(parents=True, exist_ok=True)
    tmp = ROOT / 'data/tmp' / f'wf_exp5_{uuid.uuid4().hex[:6]}'
    tmp.mkdir(parents=True)
    old_home = os.environ.get('CMD_HOME')
    os.environ['CMD_HOME'] = str(tmp / 'cmd_home')        # 指令的审计日志写进临时目录，不进 data/tmp/cmd
    try:
        # 2. 预登记冻结：冻结后被改 → 报错停下；没冻结就判线 → 执行前报错停下
        demo, d = v1.setup(tmp / 'a')
        c = v1.client([OUTLINE] + freeze() + [job(st('看一眼', '人工决定')), job(st('判线', '判线')), done('判线', decision=DECISION)])
        s = go(start(demo, c), c)
        check(s['status'] == 'waiting' and s['pending']['name'] == '人工决定', '冻结后停在人工决定')
        fz = ctx(c.calls[-1]['prompt'])
        check(fz['done'][-1]['name'] == '冻结预登记' and fz['done'][-1]['state'] == '通过'
              and fz['prereg'][0]['path'] == 'PREREG.json' and len(fz['prereg'][0]['sha256']) == 64,
              '冻结这件过了验收，记进 done；调度看得到冻结的 PREREG 路径和 sha256')
        (d / 'PREREG.json').write_text(json.dumps(dict(v1.PREREG, threshold=0.01)), encoding='utf-8')
        s = submit(s, done('看一眼'), c)
        bad, err, at = v1.failed(s, '冻结后被改')
        check(bad and at in ('执行后检查', '执行前检查') and '执行' not in names(s)[names(s).index('人工决定'):],
              f'PREREG 冻结后被改：报错停下，判线的工程师不会被调（{at}：{err[:120]}）')
        demo, d = v1.setup(tmp / 'b')
        c = v1.client([OUTLINE, job(st('判线', '判线')), done('判线', decision=DECISION)])
        s = go(start(demo, c), c)
        bad, err, at = v1.failed(s, '预登记')
        check(bad and at == '执行前检查' and len(c.calls) == 2, f'没冻结预登记就判线：执行前报错停下，不调工程师（{at}：{err[:120]}）')

        # 3. 判线复算：数对不上 → 执行后报错；算对了 → 过验收，精简记录里有机器复算的 decision
        demo, d = v1.setup(tmp / 'c')
        c = v1.client([OUTLINE] + freeze() + [job(st('判线', '判线')), done('判线', decision=dict(DECISION, value=0.05))])
        s = go(start(demo, c), c)
        bad, err, at = v1.failed(s, '公式')
        check(bad and at == '执行后检查', f'判线写的数和 PREREG 公式算的不一样：执行后报错停下（{at}：{err[:120]}）')
        demo, d = v1.setup(tmp / 'c2')
        c = v1.client([OUTLINE] + freeze() + [job(st('判线', '判线')), done('判线', decision=DECISION), acc(),
                                              finish(), acc(), ledger(), REPORT])
        s = go(start(demo, c), c)
        check(s['status'] == 'done' and names(s).count('验收') == 2, f'判线算对：独立验收、整体验收后收尾（{s.get("error")} {names(s)}）')
        check(names(s)[names(s).index('整体验收') - 1] == '调度' and len(c.calls) == 11, f'模型调用 11 次（{len(c.calls)}）')
        jd = ctx(c.calls[8]['prompt'])['done'][-1]
        check(jd['name'] == '判线' and jd['check']['decision']['verdict'] == '过线'
              and abs(jd['check']['decision']['value'] - 0.033) < 1e-9 and jd['result']['decision'] == DECISION,
              f'整体验收在精简记录里看得到工程师的 decision 和机器按 PREREG 复算的结果（{jd["check"]}）')
        check(v1.rows(d)[0]['status'] == '完成' and v1.rows(d)[0]['prereg_sha256'], '总表记完成和 PREREG 哈希')

        # 4. 留出集每轮只评一次
        demo, d = v1.setup(tmp / 'd')
        c = v1.client([OUTLINE] + freeze() + [job(st('评一次', '汇总', ['results.json'], holdout='是')), done('评一次', ['results.json']), acc(),
                                              job(st('再评一次', '汇总', ['results.json'], holdout='是')), done('再评')])
        s = go(start(demo, c), c)
        bad, err, at = v1.failed(s, '只能评一次')
        check(bad and at == '执行前检查' and len(c.calls) == 8, f'同一轮留出集评第二次：执行前报错停下，不调工程师（{at}：{err[:120]}）')

        # 5. 二级调度派判线 / 预登记冻结 / 碰留出数据 / 花钱：都拦下，交回总调度
        demo, d = v1.setup(tmp / 'e')
        big = st('补齐评测', '写代码', ['train.py'])
        bads = [st('二级派判线', '判线'), st('二级派冻结', '预登记冻结', ['PREREG.json']),
                st('二级派留出评测', '汇总', ['results.json'], holdout='是'), st('二级派花钱', '汇总', spend='是', cost='¥3')]
        replies = [OUTLINE]
        for b in bads:
            replies += [dict(job(big), complexity='复杂'), job(b)]
        c = v1.client(replies + [finish('越权的都被拦了，答不了'), acc(), ledger(status='中止'), REPORT])
        s = go(start(demo, c), c)
        ns = names(s)
        check(s['status'] == 'done' and ns[1:9] == ['调度', '二级调度'] * 4
              and not {'执行前检查', '执行', '花钱确认', '生成清单', '执行后检查'} & set(ns),
              f'二级调度派的 4 件越权子任务都没执行、没进花钱确认（{ns}）')
        check([r for n, r in zip(ns, roles(s)) if n == '二级调度'] == ['EXP_PLANNER'] * 4, '二级调度是 EXP_PLANNER')
        last = ctx(c.calls[9]['prompt'])['done']
        refused = [e for e in last if e['state'] == '拦下']
        check([e['name'] for e in refused] == [b['name'] for b in bads]
              and all(e['parent_name'] == '补齐评测' and '二级调度越权已拦下' in e['blocked']
                      and e['refused']['name'] == e['name'] for e in refused),
              '总调度在 done 里看得到每件被拦的子任务（refused、blocked、标量 parent_name）')
        check([e['state'] for e in last] == ['拆分', '拦下'] * 4, f'拆分和拦下各记一条精简条目（{[e["state"] for e in last]}）')
        print('wf exp_task v5 passed')
    finally:
        if old_home is None:
            os.environ.pop('CMD_HOME', None)
        else:
            os.environ['CMD_HOME'] = old_home
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == '__main__':
    run()
