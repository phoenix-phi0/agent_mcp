import sys as _sys, pathlib as _pl
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[2]))  # 项目根，run_all 不设 PYTHONPATH
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parent))
"""实验任务流程 v2（workflow_demo/exp_task_v2.wf，入口 run_exp_task_v2.zs）的离线剧本测试：只测和 v1 不同的地方。

1. 花钱同意后：工程师看得到花钱确认（上限）；监控取回不停，取回员直接去取。
2. 验收员判需裁决 → 高档裁决判通过 → 往下走，不停给人。
3. 高档裁决判需修改 → 按裁决返工一次 → 再验收通过。
4. 高档裁决也判需裁决 → 交人；人判需修改 → 按人返工 → 再验收通过，不收尾。
5. 人判需裁决 → 到此停下收尾（总表记中止）。
6. 碰留出数据的步骤：高档裁决判需修改也不返工，交人。
另：v1 的流程文件没动（在跑的老运行按 v1 回放）。
"""
import shutil
import uuid

from tools import workflow_ctl as wc
import test_wf_exp_task as v1

ROOT = v1.ROOT
check, client, setup, st, plan, done, acc, ledger, REPORT, names, roles, rows = (
    v1.check, v1.client, v1.setup, v1.st, v1.plan, v1.done, v1.acc, v1.ledger, v1.REPORT, v1.names, v1.roles, v1.rows)


def start(demo, c):
    return wc.start(demo, entry='run_exp_task_v2.zs', mode='auto', wait=True, client=c,
                    vars={'content': '测试需求：验证新模型', 'exp_dir': v1.EXP, 'exp_root': str(demo / 'work')})


def go(s, c, **kw):
    pd = s.get('pending', {})
    check(s['status'] == 'waiting' and pd.get('name') == '规划' and pd.get('phase') == 'after',
          f'规划完先停下让人看清单（{s["status"]} {pd.get("name")} {s.get("error")}）')
    s = wc.approve(s['run'], attempt=pd['attempt'], wait=True, client=c, **kw)
    return settle(s)


def settle(s):
    return wc.status(s['run']) if s.get('status') == 'running' else s


def submit(s, result, c):
    return settle(wc.submit(s['run'], result, wait=True, client=c))


def run():
    (ROOT / 'data/tmp').mkdir(parents=True, exist_ok=True)
    tmp = ROOT / 'data/tmp' / f'wf_exp2_{uuid.uuid4().hex[:6]}'
    tmp.mkdir(parents=True)
    try:
        # 1. 花钱同意 → 工程师看得到确认；监控取回不停
        demo, d = setup(tmp / 'a')
        steps = [st('提交 Colab', '提交运行', ['colab:job'], spend='是', cost='¥12', platform='Colab'),
                 st('取回结果', '监控取回', ['results.json'], platform='Colab')]
        c = client([plan(steps), done('提交', status='等待中'), acc(), done('取回', ['results.json']), acc(), ledger(), REPORT])
        s = go(start(demo, c), c)
        check(s['status'] == 'waiting' and s['pending'].get('name') == '花钱确认', f'花钱的步骤照旧先停下等人（{s.get("pending", {}).get("name")}）')
        s = submit(s, {'decide': '同意', 'note': '上限 ¥15，直接提交'}, c)
        check(s['status'] == 'done' and names(s).count('监控取回') == 1, f'同意后一路跑完，监控取回不再停（{s["status"]} {s.get("error")} {names(s)}）')
        check('上限 ¥15' in c.calls[1]['prompt'] and 'spend' in c.calls[1]['prompt'], '执行的工程师看得到花钱确认和上限')
        check('测试需求：验证新模型' in c.calls[1]['prompt'] and 'rulings' in c.calls[1]['prompt'] and '新模型比基线高 2 个点' in c.calls[1]['prompt'],
              '执行的工程师看得到需求原文、已定口径 rulings 和本轮假设')
        check('上限 ¥15' in c.calls[2]['prompt'] and '测试需求：验证新模型' in c.calls[2]['prompt'],
              '验收员看得到需求原文和已定口径（花钱确认进了 rulings）')
        check('上限 ¥15' in c.calls[3]['prompt'], '后面的步骤（取回员）也看得到前面定下的口径')
        rs = roles(s)
        check(rs[names(s).index('监控取回')] == 'EXP_FETCHER', '监控取回交取回员')

        # 2. 需裁决 → 高档裁决通过
        demo, d = setup(tmp / 'b')
        c = client([plan([st('写训练脚本', '写代码', ['train.py'])]), done('写代码', ['train.py']),
                    acc('需裁决'), acc('通过'), ledger(), REPORT])
        s = go(start(demo, c), c)
        check(s['status'] == 'done' and '高档裁决' in names(s) and '验收交给人' not in names(s) and '返工' not in names(s),
              f'验收员判需裁决：高档裁决判通过就往下走，不停给人（{names(s)}）')
        i = names(s).index('高档裁决')
        check(roles(s)[i] == 'ACCEPTOR_SENIOR' and '测试需求：验证新模型' in c.calls[3]['prompt'],
              '高档裁决是 ACCEPTOR_SENIOR，看得到需求原文')
        check(rows(d)[0]['status'] == '完成', '总表记完成')

        # 3. 高档裁决需修改 → 裁决返工 → 通过
        demo, d = setup(tmp / 'c')
        c = client([plan([st('写训练脚本', '写代码', ['train.py'])]), done('写代码', ['train.py']),
                    acc('需裁决'), acc('需修改', task='按口径A改：train.py 加日志'), done('裁决返工', ['train.py']), acc(),
                    ledger(), REPORT])
        s = go(start(demo, c), c)
        check(s['status'] == 'done' and names(s).count('裁决返工') == 1 and '验收交给人' not in names(s),
              f'高档裁决需修改：按裁决返工一次再验收，过了往下走（{names(s)}）')
        check('按口径A改' in c.calls[4]['prompt'], '返工的工程师看得到裁决要改什么')

        # 4. 高档裁决也需裁决 → 人；人需修改 → 按人返工 → 通过
        demo, d = setup(tmp / 'd')
        c = client([plan([st('写训练脚本', '写代码', ['train.py']), st('收个尾', '汇总')]), done('写代码', ['train.py']),
                    acc('需裁决'), acc('需裁决'), done('按人返工', ['train.py']), acc(),
                    done('收个尾'), acc(), ledger(), REPORT])
        s = go(start(demo, c), c)
        pd = s.get('pending', {})
        check(s['status'] == 'waiting' and pd.get('name') == '验收交给人' and '高档裁决' in names(s),
              f'高档裁决定不了才交人（{pd.get("name")} {names(s)}）')
        s = submit(s, acc('需修改', task='人定口径B：train.py 改成B'), c)
        check(s['status'] == 'done' and names(s).count('按人返工') == 1 and names(s).count('执行') == 2,
              f'人判需修改：照着返工、再验收通过，接着做后面的步骤（{s["status"]} {s.get("error")} {names(s)}）')
        check('人定口径B' in c.calls[4]['prompt'], '返工的工程师看得到人要改什么')
        check('人定口径B' in c.calls[6]['prompt'] and 'human' in c.calls[6]['prompt'],
              '人定的口径进了 rulings：后面一步的工程师也看得到')
        check('人定口径B' in c.calls[7]['prompt'], '后面一步的验收员也看得到人定的口径')
        t = wc.status(s['run'], detail=True)
        led = [x for x in t['steps'] if x['name'] == '收尾']
        check(led and '人定口径B' in c.calls[8]['prompt'], '收尾写总表时看得到本轮定下的口径')

        # 5. 人判需裁决 → 收尾
        demo, d = setup(tmp / 'e')
        c = client([plan([st('写训练脚本', '写代码', ['train.py']), st('判线', '判线')]), done('写代码', ['train.py']),
                    acc('需裁决'), acc('需裁决'), ledger(status='中止'), REPORT])
        s = go(start(demo, c), c)
        s = submit(s, acc('需裁决'), c)
        check(s['status'] == 'done' and names(s).count('执行') == 1 and rows(d)[0]['status'] == '中止',
              f'人判需裁决：到此停下，收尾（{names(s)}）')

        # 6. 碰留出数据：高档裁决需修改也不返工，交人
        demo, d = setup(tmp / 'f')
        steps = [st('冻结预登记', '预登记冻结', ['PREREG.json']), st('评留出集', '汇总', ['results.json'], holdout='是')]
        c = client([plan(steps), done('冻结', ['PREREG.json']), acc(), done('评留出集', ['results.json']),
                    acc('需修改', task='重评'), acc('需修改', task='重评')])
        s = go(start(demo, c), c)
        pd = s.get('pending', {})
        check(s['status'] == 'waiting' and pd.get('name') == '验收交给人' and '裁决返工' not in names(s) and '返工' not in names(s),
              f'碰留出数据的步骤不重跑：高档裁决后直接交人（{pd.get("name")} {names(s)}）')

        # v1 没动
        v1wf = (ROOT / 'workflow_demo' / 'exp_task_workflow.wf').read_text(encoding='utf-8')
        check('高档裁决' not in v1wf and '编排执行 exp_task_workflow.wf' in (ROOT / 'workflow_demo' / 'run_exp_task.zs').read_text(encoding='utf-8'),
              'v1 流程和入口没动')
        print('wf exp_task v2 passed')
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == '__main__':
    run()
