import sys as _sys, pathlib as _pl
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[2]))  # 项目根，run_all 不设 PYTHONPATH
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parent))
"""实验任务流程 v4（workflow_demo/exp_task_v4.wf，入口 run_exp_task_v4.zs）的离线剧本测试。

模型步骤用 ScriptClient 假回复；exprun_* 指令真走 cmd 指令表（tools/cmd.py → exprun.py 子进程），但用临时 CMD_TABLE：
exprun_* 的 steps 里 --state-dir 换成本测试的临时目录、exprun.py 用本仓库的那份，平台用 exprun 的 stub
（tools/exprun/exprun/platforms/stub.py，远端就是 <state>/stub_remote/ 下的文件）。
不碰 data/tmp/exprun_state，不调真实平台，不读凭证；CMD_TABLE / CMD_HOME 跑完还原。

a. 规划后停下让人看提纲，之前 exprun 什么都没跑。
b. 一件花钱子任务的完整路径：manifest_build → manifest_verify → preflight → prereg_check → 停在花钱确认（exp_spend_v4）
   → 人同意（cost_cap_cny=10）→ exprun_confirm → submit → watch / status → fetch → stop → 账本，记进 done；
   之后调度问人（停下再推进，exprun 节点回放、不重跑），最后整体验收与收尾走完；核对步骤顺序和 exprun 状态、账本。
c. 人不同意 → 不调 confirm / submit，直接收尾（中止）；同意却不写 cost_cap_cny：格式不收，仍停在花钱确认。
d. 没有同意的花钱确认记录，exprun_confirm 不放行、exprun_submit 不会发生；流程里 confirm 失败（预检没过）就不提交。
e. 同意时按已提交的 exp_spend_v4 格式交 cost_cap_cny=10（不依赖默认值），账本预留就是 10。
f. v4.wf 没有「二级调度派花钱提交就拦下」这条规则（只拦预登记冻结、判线、碰留出数据）：二级调度派的花钱提交照样停在花钱确认，
   人不同意就不提交。
另：没冻结预登记就提交运行 → 核对预登记报错停下，不问花钱、没有预留和提交。
"""
import copy
import json
import os
import shlex
import shutil
import sys
import uuid

from tools import cmd
from tools import workflow_ctl as wc
import test_wf_exp_task as v1
import test_wf_exp_task_v3 as v3

ROOT = v1.ROOT
check, client, st, plan, done, acc, ledger, REPORT, names, roles, rows = (
    v1.check, v1.client, v1.st, v1.plan, v1.done, v1.acc, v1.ledger, v1.REPORT, v1.names, v1.roles, v1.rows)
job, finish, ask, settle, submit = v3.job, v3.finish, v3.ask, v3.settle, v3.submit

REAL_STATE = '/workspace/agent_mcp/data/tmp/exprun_state'
EXPRUN_PY = ROOT / 'tools' / 'exprun' / 'exprun.py'
EXPRUN_NAMES = {'exprun_manifest_build', 'exprun_manifest_verify', 'exprun_preflight', 'exprun_prereg_check',
                'exprun_status', 'exprun_watch', 'exprun_ledger', 'exprun_confirm', 'exprun_submit',
                'exprun_retry', 'exprun_fetch', 'exprun_stop'}
JOB = 'r9-stub-train'
SPEC = {'job': JOB, 'platform': 'stub', 'entry': 'train.py', 'args': [],
        'runs': [{'arm': 'base', 'seed': 1, 'eval_sets': ['dev']}], 'max_hours': 1, 'self_stop': False, 'resources': {}}
METRICS = '{"acc_new": 0.734, "acc_base": 0.701}\n'
AGREE = {'decide': '同意', 'note': '上限 10 元', 'cost_cap_cny': 10}
SPEND_CHAIN = ['执行前检查', '生成清单', '核对清单', '运行预检', '核对预登记', '花钱确认']
AFTER_AGREE = ['确认预留', '提交运行', '等待运行', '查询状态', '取回结果', '停止任务', '查询账本', '执行后检查']
FREEZE = ['调度', '执行前检查', '执行', '执行后检查', '验收', '抽查依据']


def use_table(tmp):
    """真实指令表的副本：exprun_* 的 steps 换成本仓库 exprun.py + 临时 --state-dir，cwd 换成临时目录；返回状态目录。"""
    tmp.mkdir(parents=True, exist_ok=True)
    state = tmp / 'exprun_state'
    table = json.loads(cmd.TABLE.read_text(encoding='utf-8'))
    seen, odd = set(), []
    for c in table['commands']:
        if not c['name'].startswith('exprun_'):
            continue
        steps = []
        for s in c['steps']:
            head, sep, rest = s.partition(f' --state-dir {REAL_STATE} ')
            if not (sep and head.endswith('exprun.py')):
                odd.append(c['name'])
            steps.append(f'{shlex.quote(sys.executable)} {shlex.quote(str(EXPRUN_PY))} '
                         f'--state-dir {shlex.quote(str(state))} {rest}')
        c['steps'] = steps
        c['cwd'] = str(tmp)
        seen.add(c['name'])
    check(seen == EXPRUN_NAMES and not odd,
          f'临时表换掉了全部 12 个 exprun_* 指令的 exprun.py 和 --state-dir（缺 {sorted(EXPRUN_NAMES - seen)}，没认出 {odd}）')
    check(REAL_STATE not in json.dumps(table), '临时表里不再出现 data/tmp/exprun_state')
    path = tmp / 'cmd_table.json'
    path.write_text(json.dumps(table, ensure_ascii=False), encoding='utf-8')
    os.environ['CMD_TABLE'] = str(path)
    os.environ['CMD_HOME'] = str(tmp / 'cmd_home')
    return state


def setup(tmp, lock=True):
    """v1 的临时实验目录，另加 exprun 要的：PREREG 带 eval_scope.by_set、jobs/<job>/job_spec.json 和 requirements.lock。"""
    demo, d = v1.setup(tmp)
    (d / 'PREREG.json').write_text(json.dumps(dict(v1.PREREG, eval_scope={'by_set': {'dev': ['base@1']}}),
                                              ensure_ascii=False), encoding='utf-8')
    jd = d / 'jobs' / JOB
    jd.mkdir(parents=True)
    (jd / 'job_spec.json').write_text(json.dumps(SPEC, ensure_ascii=False), encoding='utf-8')
    if lock:
        (jd / 'requirements.lock').write_text('numpy==2.0.0\n', encoding='utf-8')
    return demo, d


def remote_done(state):
    """stub 远端：第 1 次提交的那次运行已经跑完（DONE），产出 metrics.json。submit 认领它，watch / status 不用真等。"""
    run = state / 'stub_remote' / 'runs' / f'stub-{JOB}-1'
    (run / 'outputs').mkdir(parents=True)
    (run / 'run.json').write_text(json.dumps({'job': JOB, 'attempt': 1, 'phase': 'DONE', 'instance_alive': True,
                                              'self_stop': False}), encoding='utf-8')
    (run / 'outputs' / 'metrics.json').write_text(METRICS, encoding='utf-8')


def spend_step(name='提交 stub 训练'):
    s = st(name, '提交运行', ['metrics.json'], spend='是', cost='¥8', platform='stub')
    s['job_spec'] = copy.deepcopy(SPEC)
    return s


def freeze():
    return [job(st('冻结预登记', '预登记冻结', ['PREREG.json'])), done('冻结', ['PREREG.json']), acc()]


def start(demo, c):
    return wc.start(demo, entry='run_exp_task_v4.zs', mode='auto', wait=True, client=c,
                    vars={'content': '测试需求：验证新模型', 'exp_dir': v1.EXP, 'exp_root': str(demo / 'work')})


def trace_path(s):
    """流程记录文件（引擎给 exprun_confirm 的 {workflow_trace} 就是它）。"""
    p = _pl.Path(s['run'])
    return p if p.is_absolute() else wc.ROOT / p


def records(s, name):
    """某个节点的结果记录（指令节点是 {状态, 结果, data, …}），按先后。"""
    return [x['result'] for x in wc.status(s['run'], detail=True)['steps'] if x['name'] == name and 'result' in x]


def job_record(state):
    p = state / 'jobs' / JOB / 'job.json'
    return json.loads(p.read_text(encoding='utf-8')) if p.is_file() else None


def ledger_entries(state):
    r = cmd.run_as('workflow', 'exprun_ledger', {'job': JOB})
    return json.loads(r['output'].strip().splitlines()[-1])['detail']['entries']


def last_json(res):
    return json.loads(res['output'].strip().splitlines()[-1])


OUTLINE = plan([st('冻结预登记', '预登记冻结', ['PREREG.json']),       # 提纲（exp_plan）不带 job_spec
                st('提交 stub 训练', '提交运行', ['metrics.json'], spend='是', cost='¥8', platform='stub'),
                st('判线', '判线')])


def run():
    (ROOT / 'data/tmp').mkdir(parents=True, exist_ok=True)
    tmp = ROOT / 'data/tmp' / f'wf_exp4_{uuid.uuid4().hex[:6]}'
    tmp.mkdir(parents=True)
    old_env = {k: os.environ.get(k) for k in ('CMD_TABLE', 'CMD_HOME')}
    real_state = _pl.Path(REAL_STATE)
    real_before = sorted(p.name for p in real_state.iterdir()) if real_state.is_dir() else None
    try:
        # a + b + e：规划停下 → 冻结预登记 → 一件花钱子任务走完整条 exprun 路径 → 问人（回放不重跑）→ 完成、整体验收、收尾
        state = use_table(tmp / 'b')
        demo, d = setup(tmp / 'b')
        remote_done(state)
        c = client([OUTLINE] + freeze() + [job(spend_step()), ask('要不要再跑一个种子？'),
                                           finish(), acc(), ledger(), REPORT])
        s = start(demo, c)
        check(names(s) == ['规划'] and len(c.calls) == 1 and job_record(state) is None,
              f'(a) 先只规划、停下等人看提纲，exprun 什么都没跑（{names(s)} {s.get("error")}）')
        s = v3.go(s, c)
        pd = s.get('pending', {})
        check(s['status'] == 'waiting' and pd.get('name') == '花钱确认' and pd.get('role') == 'HUMAN'
              and pd.get('format') == 'exp_spend_v4', f'(b) 花钱的提交运行停在花钱确认，等人按 exp_spend_v4 交（{pd.get("name")} {s.get("error")}）')
        check(names(s) == ['规划'] + FREEZE + ['调度'] + SPEND_CHAIN, f'(b) 停下前按顺序跑了生成清单→核对清单→预检→核对预登记（{names(s)}）')
        for n in ('生成清单', '核对清单', '运行预检', '核对预登记'):
            r = records(s, n)[-1]
            check(r['状态'] == '成功' and r['data']['ok'] is True, f'(b) {n} 成功（{r["data"]}）')
        check(job_record(state)['state'] == 'NEW' and not ledger_entries(state),
              '(b) 人确认前：job 还是 NEW，账本没有预留，没有提交')
        s = submit(s, AGREE, c)
        pd = s.get('pending', {})
        check(s['status'] == 'waiting' and pd.get('name') == '问人', f'(b) 同意后一路跑到调度问人（{pd.get("name")} {s.get("error")} {names(s)}）')
        s = submit(s, done('人定：不用再跑'), c)
        check(s['status'] == 'done', f'(b) 人答了接着做完（{s["status"]} {s.get("error")} {names(s)}）')
        want = (['规划'] + FREEZE + ['调度'] + SPEND_CHAIN + AFTER_AGREE
                + ['调度', '问人', '调度', '整体验收', '收尾', '总表查凭证', '写报告', '报告查凭证'])
        check(names(s) == want, f'(b) 步骤顺序：{names(s)}')
        check(roles(s)[names(s).index('花钱确认')] == 'HUMAN' and len(c.calls) == 10,
              f'(b) 花钱确认是人；模型调用 10 次（{len(c.calls)}）')
        cf, sb, wt_, stt, ft, stp, ldg = (records(s, n)[-1] for n in
                                          ('确认预留', '提交运行', '等待运行', '查询状态', '取回结果', '停止任务', '查询账本'))
        check(cf['状态'] == '成功' and cf['data']['detail']['state'] == 'CONFIRMED' and cf['data']['detail']['reserved_cny'] == 10,
              f'(b)(e) exprun_confirm 按人交的 cost_cap_cny=10 预留（{cf["data"]}）')
        check(sb['状态'] == '成功' and sb['data']['detail']['remote_id'] == f'stub-{JOB}-1' and sb['data']['detail']['platform'] == 'stub',
              f'(b) exprun_submit 提交到 stub 平台（{sb["data"]}）')
        check(wt_['data']['detail']['phase'] == 'DONE' and stt['data']['detail']['state'] == 'DONE',
              '(b) watch 看到远端跑完，status 落成 DONE')
        check(ft['data']['code'] == 'OK' and (d / 'metrics.json').read_text(encoding='utf-8') == METRICS,
              '(b) exprun_fetch 把远端产出取回实验目录')
        check(stp['状态'] == '成功' and stp['data']['detail']['state'] == 'STOPPED', '(b) 取回后 exprun_stop 停机')
        ents = ldg['data']['detail']['entries']
        check(ldg['状态'] == '成功' and len(ents) == 1 and ents[0]['state'] == 'SETTLED', f'(b) 账本一条、已结算（{ents}）')
        jr = job_record(state)
        check(jr['state'] == 'STOPPED' and jr['fetched'] is True and jr['attempt'] == 1 and len(ledger_entries(state)) == 1,
              f'(b) 问人后推进：exprun 节点回放、不重跑（只提交 1 次、账本 1 条）（{jr}）')
        disp = c.calls[5]['prompt']
        check('SETTLED' in disp and 'CONFIRMED' in disp and '上限 10 元' in disp,
              '(b) 花钱子任务做完：调度在 done 里看得到确认、账本，在 rulings 里看得到人的确认')
        r = rows(d)
        check(len(r) == 1 and r[0]['status'] == '完成' and r[0]['prereg_sha256'], '(b) 整体验收过、收尾写了实验总表')

        # c + e：同意但上限超 1000 元 → 格式不收、仍停在花钱确认；人不同意 → 不调 confirm / submit，直接收尾
        state = use_table(tmp / 'c')
        demo, d = setup(tmp / 'c')
        remote_done(state)
        c = client([OUTLINE] + freeze() + [job(spend_step()), ledger(status='中止'), REPORT])
        s = v3.go(start(demo, c), c)
        check(s['status'] == 'waiting' and s['pending'].get('name') == '花钱确认', '(c) 停在花钱确认')
        try:
            # 上限可不填（默认 10 元，见 exprun 的 test_trace / test_formats）；这里改测超硬上限 1000 元不收
            s2 = submit(s, {'decide': '同意', 'note': '上限超硬上限', 'cost_cap_cny': 1000.01}, c)
        except Exception as e:      # 不合格式：交不进去
            s2 = {'status': 'waiting', 'pending': {'name': '花钱确认'}, 'error': str(e)}
        before_finish = {p for p in d.rglob('*') if p.is_file()}
        s = wc.status(s['run'])
        check(s['status'] == 'waiting' and s['pending'].get('name') == '花钱确认' and '确认预留' not in names(s),
              f'(e) 同意但 cost_cap_cny 超硬上限 1000：exp_spend_v4 不收，仍停在花钱确认（{str(s2.get("error"))[:80]}）')
        s = submit(s, {'decide': '不同意', 'note': '太贵，不跑'}, c)
        ns = names(s)
        check(s['status'] == 'done' and ns[-4:] == ['收尾', '总表查凭证', '写报告', '报告查凭证']
              and not {'确认预留', '提交运行', '重试提交', '等待运行', '取回结果'} & set(ns),
              f'(c) 人不同意：不调 confirm / submit，直接收尾（{ns}）')
        check(job_record(state)['state'] == 'NEW' and not ledger_entries(state)
              and not (state / 'stub_remote' / 'calls.jsonl').exists() and not (d / 'metrics.json').exists(),
              '(c) exprun 状态还是 NEW、账本空、stub 平台没收到提交')
        check(rows(d)[0]['status'] == '中止', '(c) 总表记中止')

        # d：没有同意的花钱确认记录 → confirm 不放行、submit 不发生（用 c 这次真实的流程记录在指令表上直接试）
        tr = str(trace_path(s))
        for p in [p for p in d.rglob('*') if p.is_file()]:
            if p not in before_finish:      # 收尾写的总表和报告：删掉，实验目录回到清单生成时的样子（否则 confirm 先报 MANIFEST_MISMATCH）
                p.unlink()
        res = last_json(cmd.run_as('workflow', 'exprun_confirm', {'job': JOB, 'trace': tr}))
        check(res['code'] == 'SPEND_NOT_APPROVED' and res['detail'].get('reason') == 'not_agreed',
              f'(d) 流程记录里人写的是不同意：exprun_confirm 不放行（{res["code"]} {res["detail"]}）')
        data = json.loads(open(tr, encoding='utf-8').read())
        data['events'] = [e for e in data['events'] if e.get('format') != 'exp_spend_v4']
        bare = tmp / 'c' / 'trace_without_spend.json'
        bare.write_text(json.dumps(data, ensure_ascii=False), encoding='utf-8')
        res = last_json(cmd.run_as('workflow', 'exprun_confirm', {'job': JOB, 'trace': str(bare)}))
        check(res['code'] == 'SPEND_NOT_APPROVED' and res['detail'].get('reason') == 'no_spend_event',
              f'(d) 流程记录里没有花钱确认：exprun_confirm 不放行（{res["code"]} {res["detail"]}）')
        res = last_json(cmd.run_as('workflow', 'exprun_submit', {'job': JOB}))
        check(res['code'] == 'JOB_STATE_CONFLICT' and res['action'] == 'confirm' and job_record(state)['state'] == 'NEW'
              and not (state / 'stub_remote' / 'calls.jsonl').exists(),
              f'(d) 没确认就 submit：exprun 拒绝（要先 confirm），平台没收到提交（{res["code"]}）')
        #    流程里 confirm 失败（依赖锁文件没写，preflight 没过 → confirm 报 PREFLIGHT_STALE）→ 不提交，结果交回调度
        state = use_table(tmp / 'd')
        demo, d = setup(tmp / 'd', lock=False)
        remote_done(state)
        c = client([OUTLINE] + freeze() + [job(spend_step()), finish('提交没成，答不了'), acc(), ledger(status='中止'), REPORT])
        s = v3.go(start(demo, c), c)
        check(s['pending'].get('name') == '花钱确认' and records(s, '运行预检')[-1]['状态'] == '失败',
              '(d) 预检没过（缺依赖锁文件），照样停在花钱确认由人看')
        s = submit(s, AGREE, c)
        ns = names(s)
        cf = records(s, '确认预留')[-1]
        check(s['status'] == 'done' and '确认预留' in ns and cf['状态'] == '失败' and cf['data']['code'] == 'PREFLIGHT_STALE'
              and not {'提交运行', '重试提交', '等待运行', '取回结果', '停止任务'} & set(ns),
              f'(d) 人同意了但 exprun_confirm 失败：不调 submit（{cf["data"]["code"]} {ns}）')
        check(job_record(state)['state'] == 'NEW' and not ledger_entries(state)
              and not (state / 'stub_remote' / 'calls.jsonl').exists(), '(d) 没有预留、没有提交')
        check('PREFLIGHT_STALE' in c.calls[5]['prompt'], '(d) 调度在 done 里看得到 confirm 为什么没过')

        # f：二级调度派花钱提交 —— v4.wf 不拦（只拦预登记冻结、判线、碰留出数据），照样先停在花钱确认，人不同意就不提交
        state = use_table(tmp / 'f')
        demo, d = setup(tmp / 'f')
        remote_done(state)
        big = st('跑一次 stub 训练并取回', '汇总', ['metrics.json'])
        c = client([OUTLINE] + freeze() + [dict(job(big), complexity='复杂'), job(spend_step()), ledger(status='中止'), REPORT])
        s = v3.go(start(demo, c), c)
        pd = s.get('pending', {})
        ns = names(s)
        check(s['status'] == 'waiting' and pd.get('name') == '花钱确认' and '二级调度' in ns
              and roles(s)[ns.index('二级调度')] == 'EXP_PLANNER',
              f'(f) 二级调度派的花钱提交：流程不拦，但照样停在花钱确认等人（{pd.get("name")} {ns}）')
        s = submit(s, {'decide': '不同意', 'note': '二级调度派的，不跑'}, c)
        check(s['status'] == 'done' and '提交运行' not in names(s) and job_record(state)['state'] == 'NEW',
              f'(f) 人不同意：不提交，收尾（{names(s)}）')

        # 没冻结预登记就提交运行：核对预登记报错停下（不碰留出数据的清单不带 prereg），不问花钱、没有预留和提交
        state = use_table(tmp / 'g')
        demo, d = setup(tmp / 'g')
        c = client([OUTLINE, job(spend_step())])
        s = v3.go(start(demo, c), c)
        bad, err, at = v1.failed(s, 'frozen')
        check(bad and at == '核对预登记' and '花钱确认' not in names(s) and len(c.calls) == 2
              and job_record(state)['state'] == 'NEW' and not ledger_entries(state),
              f'没冻结预登记就提交运行：核对预登记报错停下，不问花钱、不预留不提交（{at}：{err[:120]}）')

        if real_before is not None:
            check(sorted(p.name for p in real_state.iterdir()) == real_before, 'data/tmp/exprun_state 没被动过')
        print('wf exp_task v4 passed')
    finally:
        for k, v in old_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == '__main__':
    run()
