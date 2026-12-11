import sys as _sys, pathlib as _pl
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[2]))  # 项目根，run_all 不设 PYTHONPATH
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parent))
"""实验任务流程 v3（workflow_demo/exp_task_v3.wf，入口 run_exp_task_v3.zs）：调度循环，做到任务做完为止。

1. 一路顺：调度派写代码 → 预登记冻结（验收）→ 判线（验收、按 PREREG 复算）→ 调度说完成 → 整体验收通过 → 收尾；中间不停给人。
2. 子任务没过不自动返工：结果和没过的地方记进 done，调度看了重新派；整体验收不过，意见交回调度接着做。
3. 调度问人：停下等人，人的决定记进 rulings，后面的调度看得到。
4. 花钱的子任务先停下等人确认，工程师看得到确认和上限。
5. 连着 5 件没过：卡住裁决（ACCEPTOR_SENIOR）出场，定下的口径记进 rulings。
6. 预登记的硬关口照旧：没冻结就判线，执行前报错停下。
"""
import json
import shutil
import uuid

from tools import workflow_ctl as wc
import test_wf_exp_task as v1

ROOT = v1.ROOT
check, client, setup, st, plan, done, acc, ledger, REPORT, names, roles, rows, DECISION = (
    v1.check, v1.client, v1.setup, v1.st, v1.plan, v1.done, v1.acc, v1.ledger, v1.REPORT, v1.names, v1.roles, v1.rows, v1.DECISION)


def start(demo, c):
    return wc.start(demo, entry='run_exp_task_v3.zs', mode='auto', wait=True, client=c,
                    vars={'content': '测试需求：验证新模型', 'exp_dir': v1.EXP, 'exp_root': str(demo / 'work')})


def settle(s):
    return wc.status(s['run']) if s.get('status') == 'running' else s


def go(s, c):
    pd = s.get('pending', {})
    check(s['status'] == 'waiting' and pd.get('name') == '规划' and pd.get('phase') == 'after',
          f'规划完先停下让人看提纲（{s["status"]} {pd.get("name")} {s.get("error")}）')
    return settle(wc.approve(s['run'], attempt=pd['attempt'], wait=True, client=c))


def submit(s, result, c):
    return settle(wc.submit(s['run'], result, wait=True, client=c))


def job(step, verify='否', why='接着做'):
    return {'action': '派活', 'why': why, 'progress': '进行中', 'verify': verify, 'step': step}


def finish(text='过线 0.033 >= 0.02'):
    return {'action': '完成', 'why': '判线做完了', 'progress': '都做完了', 'conclusion': text}


def ask(q):
    return {'action': '问人', 'why': '要人拍板', 'progress': '卡在取舍', 'question': q}


OUTLINE = plan([st('写训练脚本', '写代码', ['train.py']), st('冻结预登记', '预登记冻结', ['PREREG.json']), st('判线', '判线')])


def run():
    (ROOT / 'data/tmp').mkdir(parents=True, exist_ok=True)
    tmp = ROOT / 'data/tmp' / f'wf_exp3_{uuid.uuid4().hex[:6]}'
    tmp.mkdir(parents=True)
    try:
        # 1. 一路顺
        demo, d = setup(tmp / 'a')
        c = client([OUTLINE,
                    job(st('写训练脚本并冒烟', '写代码', ['train.py'])), done('写代码', ['train.py']),
                    job(st('冻结预登记', '预登记冻结', ['PREREG.json'])), done('冻结', ['PREREG.json']), acc(),
                    job(st('判线', '判线')), done('判线', decision=DECISION), acc(),
                    finish(), acc(), ledger(), REPORT])
        s = go(start(demo, c), c)
        check(s['status'] == 'done', f'一路跑完（{s["status"]} {s.get("error")} {s.get("pending")} {names(s)}）')
        ns = names(s)
        check(ns.count('调度') == 4 and ns.count('执行') == 3 and ns.count('验收') == 2 and '整体验收' in ns,
              f'调度 4 次、执行 3 件、只有冻结和判线做独立验收、最后整体验收（{ns}）')
        check(roles(s).count('HUMAN') == 0, '中间不停给人')
        check('做完写代码' in c.calls[3]['prompt'], '调度看得到前面子任务的结果（done）')
        check('测试需求：验证新模型' in c.calls[2]['prompt'] and 'next' in c.calls[2]['prompt'], '工程师看得到需求原文和调度为什么派这件')
        check(rows(d)[0]['status'] == '完成' and rows(d)[0]['prereg_sha256'], '总表记完成和 PREREG 哈希')

        # 2. 没过不自动返工，调度重新派；整体验收不过，意见交回调度
        demo, d = setup(tmp / 'b')
        c = client([OUTLINE,
                    job(st('写模型', '写代码', ['model.py'])), done('写模型'),
                    job(st('写训练脚本', '写代码', ['train.py']), why='model.py 没写出来，换个做法'), done('写代码', ['train.py']),
                    finish(), acc('需修改', task='补上训练损失的数字'),
                    job(st('补数字', '汇总', ['results.json'])), done('补数字', ['results.json']),
                    finish(), acc(), ledger(), REPORT])
        s = go(start(demo, c), c)
        ns = names(s)
        check(s['status'] == 'done' and '返工' not in ns and ns.count('整体验收') == 2,
              f'没过不自动返工；整体验收不过就回到调度，再完成再验收（{s.get("error")} {ns}）')
        check('model.py' in c.calls[3]['prompt'] and '声明的输出不在' in c.calls[3]['prompt'], '调度看得到上一件没过的地方（bad）')
        check('补上训练损失的数字' in c.calls[7]['prompt'], '调度看得到整体验收的意见（feedback）')

        # 3. 调度问人
        demo, d = setup(tmp / 'c')
        c = client([OUTLINE, ask('用口径A还是口径B？'), job(st('写训练脚本', '写代码', ['train.py'])), done('写代码', ['train.py']),
                    finish(), acc(), ledger(), REPORT])
        s = go(start(demo, c), c)
        pd = s.get('pending', {})
        check(s['status'] == 'waiting' and pd.get('name') == '问人' and pd.get('role') == 'HUMAN', f'调度问人：停下等人（{pd.get("name")}）')
        s = submit(s, done('人定口径A'), c)
        check(s['status'] == 'done', f'人答了接着做完（{s.get("error")} {names(s)}）')
        check('人定口径A' in c.calls[2]['prompt'] and '人定口径A' in c.calls[3]['prompt'], '人的决定进了 rulings：后面的调度和工程师都看得到')

        # 4. 花钱先确认
        demo, d = setup(tmp / 'e')
        c = client([OUTLINE, job(st('提交 Colab', '提交运行', ['colab:job'], spend='是', cost='¥12', platform='Colab')),
                    done('提交', status='等待中'), finish('等结果'), acc(), ledger(), REPORT])
        s = go(start(demo, c), c)
        check(s['status'] == 'waiting' and s['pending'].get('name') == '花钱确认', '花钱的子任务先停下等人确认')
        s = submit(s, {'decide': '同意', 'note': '上限 ¥15'}, c)
        check(s['status'] == 'done' and '上限 ¥15' in c.calls[2]['prompt'], f'同意后工程师看得到上限并接着做完（{s.get("error")}）')

        # 5. 连着 5 件没过 → 卡住裁决
        demo, d = setup(tmp / 'f')
        bad_jobs = []
        for i in range(5):
            bad_jobs += [job(st(f'写模型{i}', '写代码', ['model.py'])), done(f'写模型{i}')]
        c = client([OUTLINE] + bad_jobs + [acc('需修改', task='口径定为只写 train.py'),
                    job(st('写训练脚本', '写代码', ['train.py'])), done('写代码', ['train.py']), finish(), acc(), ledger(), REPORT])
        s = go(start(demo, c), c)
        ns = names(s)
        check(s['status'] == 'done' and ns.count('卡住裁决') == 1 and roles(s)[ns.index('卡住裁决')] == 'ACCEPTOR_SENIOR',
              f'连着 5 件没过：卡住裁决出场，之后接着做完（{s.get("error")} {ns}）')
        check('口径定为只写 train.py' in c.calls[12]['prompt'], '卡住裁决定下的口径进了 rulings，调度看得到')

        # 6. 没冻结就判线：硬关口照旧
        demo, d = setup(tmp / 'g')
        c = client([OUTLINE, job(st('判线', '判线')), done('判线', decision=DECISION)])
        s = go(start(demo, c), c)
        bad, err, at = v1.failed(s, '预登记')
        check(bad and at == '执行前检查' and len(c.calls) == 2, f'没冻结预登记就判线：执行前报错停下，不调工程师（{at}：{err[:120]}）')

        # 7. 两层调度：总调度派复杂任务 → 二级调度拆子任务 → 子目标验收 → 回到总调度
        demo, d = setup(tmp / 'h')
        big = st('补齐评测并冒烟', '写代码', ['train.py'])
        c = client([OUTLINE,
                    dict(job(big), complexity='复杂'),
                    job(st('改评测脚本', '写代码', ['train.py'])), done('改评测脚本', ['train.py']),
                    finish('父任务做完了'), acc('需修改', task='还缺冒烟记录'),
                    job(st('补冒烟记录', '冒烟', ['results.json'])), done('补冒烟', ['results.json']),
                    finish('父任务做完了'), acc(),
                    finish(), acc(), ledger(), REPORT])
        s = go(start(demo, c), c)
        ns, rs = names(s), roles(s)
        check(s['status'] == 'done', f'两层调度跑完（{s.get("error")} {ns}）')
        check(rs[ns.index('调度')] == 'EXP_DISPATCHER' and rs[ns.index('二级调度')] == 'EXP_PLANNER',
              '总调度是 EXP_DISPATCHER（旗舰），二级调度是 EXP_PLANNER（平衡档）')
        check(ns.count('调度') == 2 and ns.count('二级调度') == 4 and ns.count('子目标验收') == 2 and ns.count('执行') == 2,
              f'复杂任务交二级调度拆成两件子任务；子目标验收不过意见交回二级，再完成再验收（{ns}）')
        check('补齐评测并冒烟' in c.calls[2]['prompt'] and '还缺冒烟记录' in c.calls[6]['prompt'],
              '二级调度看得到父任务，也看得到子目标验收的意见')
        check('父任务做完了' in c.calls[10]['prompt'], '回到总调度时看得到父任务的完成情况')

        # 8. 二级调度越权派判线：流程拦下，交回总调度
        demo, d = setup(tmp / 'i')
        c = client([OUTLINE, dict(job(big), complexity='复杂'), job(st('判线', '判线')),
                    finish('改由总调度安排'), acc(), ledger(), REPORT])
        s = go(start(demo, c), c)
        ns = names(s)
        check(s['status'] == 'done' and '执行' not in ns and ns.count('调度') == 2 and len(c.calls) == 7,
              f'二级调度派判线：不执行，交回总调度（{ns}）')
        check('refused' in c.calls[3]['prompt'], '总调度看得到被拦下的子任务')
        #    总调度把判线标成复杂：不交二级，照样自己派（这里没冻结预登记，机器关口拦下）
        demo, d = setup(tmp / 'j')
        c = client([OUTLINE, dict(job(st('判线', '判线')), complexity='复杂'), done('判线', decision=DECISION)])
        s = go(start(demo, c), c)
        bad, err, at = v1.failed(s, '预登记')
        check(bad and '二级调度' not in names(s), f'判线不能交二级调度：按简单执行，机器关口照旧（{at}）')
        #    二级调度上报
        demo, d = setup(tmp / 'k')
        c = client([OUTLINE, dict(job(big), complexity='复杂'),
                    {'action': '上报', 'why': '要改冻结的预登记，超出权限', 'progress': '没开始'},
                    finish('按上报结束'), acc(), ledger(), REPORT])
        s = go(start(demo, c), c)
        check(s['status'] == 'done' and '要改冻结的预登记' in c.calls[3]['prompt'], '二级调度上报：交回总调度，原因看得到')

        # 9. 按难度配卡：调度给每件子任务写 agent，执行就用那张卡；不写用 EXP_ENGINEER；卡名不在清单里格式不收
        demo, d = setup(tmp / 'm')
        c = client([OUTLINE,
                    dict(job(st('核对文件', '汇总', ['README.md'])), agent='EXP_ENGINEER_LITE'), done('核对', ['README.md']),
                    dict(job(st('改评测口径', '写代码', ['train.py'])), agent='EXP_ENGINEER_SENIOR'), done('改评测', ['train.py']),
                    job(st('一般活', '写代码', ['train.py'])), done('一般活', ['train.py']),
                    finish(), acc(), ledger(), REPORT])
        s = go(start(demo, c), c)
        ex = [r for n, r in zip(names(s), roles(s)) if n == '执行']
        check(s['status'] == 'done' and ex == ['EXP_ENGINEER_LITE', 'EXP_ENGINEER_SENIOR', 'EXP_ENGINEER'],
              f'执行按调度配的卡：便宜档 / 高档 / 不写用中档（{ex} {s.get("error")}）')
        demo, d = setup(tmp / 'n')
        c = client([OUTLINE, dict(job(st('核对文件', '汇总', ['README.md'])), agent='ENGINEER_FABLE')] * 1 + [dict(job(st('核对文件', '汇总', ['README.md'])), agent='ENGINEER_FABLE')] * 8)
        s = go(start(demo, c), c)
        check(s['status'] != 'done' and '执行' not in names(s), f'清单外的卡：调度交的结果不合格式，不执行（{s["status"]}）')

        check('跳转 loop 最大 1000' in (ROOT / 'workflow_demo' / 'exp_task_v3.wf').read_text(encoding='utf-8'),
              '循环不设业务轮数，只有引擎单条跳转 1000 次的硬上限')

        # 配卡规则：默认往便宜派（总调度技能、二级调度技能两份、exp_next 两版格式说明）
        wd = ROOT / 'workflow_demo'
        skills = [wd / 'agents/EXP_DISPATCHER/skills/dispatch.md', wd / 'agents/EXP_PLANNER/skills/experiment_plan.md',
                  wd / 'agents/EXP_PLANNER_GEMINI/skills/experiment_plan.md']
        texts = [p.read_text(encoding='utf-8') for p in skills]
        check(all('## 配卡（agent）：默认往便宜派' in t and 'EXP_ENGINEER_LITE（haiku，默认档）' in t
                  and '拿不准就派低一档' in t and 'why 里写一句为什么选这一档' in t for t in texts),
              '三份调度技能都写了「默认派 LITE、拿不准派低一档、why 写选档理由」')
        check(texts[1] == texts[2], 'EXP_PLANNER 与 EXP_PLANNER_GEMINI 的技能逐字一致')
        for fn in ('exp_next.json', 'exp_next_v4.json'):
            desc = json.loads((wd / 'formats' / fn).read_text(encoding='utf-8'))['properties']['agent']['description']
            check('默认往便宜派' in desc and 'EXP_ENGINEER_LITE（haiku，成本 1）= 默认档' in desc and '@high' not in desc,
                  f'{fn} 的 agent 说明写明默认档是 LITE、不再写 @high')
        check(all('「本机检查」只由机器跑 step.test' in t for t in texts),
              '三份调度技能都写明「本机检查」不派工程师、要改文件写「写代码 / 汇总」')

        # 本机检查没写 test：流程不派工程师、什么都没执行，执行后检查要报问题，不能当成功
        import importlib.util
        spec = importlib.util.spec_from_file_location('exp_tools_t', ROOT / 'scripts/cmd/exp_tools.py')
        et = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(et)
        tdir = tmp / 'etx'
        tdir.mkdir(parents=True, exist_ok=True)
        _, probs, _ = et.after(tdir, {'name': '重算清单', 'type': '本机检查', 'test': '', 'outputs': []}, [], 'R', '')
        check(any('test 为空等于什么都没执行' in p for p in probs), f'本机检查没写 test：执行后检查报问题（{probs}）')
        _, probs, _ = et.after(tdir, {'name': '跑测试', 'type': '本机检查', 'test': 'tests/t.py', 'outputs': []}, [], 'R',
                               json.dumps({'状态': '成功', '结果': 'ok'}, ensure_ascii=False))
        check(probs == [], f'本机检查写了 test 且测试过了：没有问题（{probs}）')
        print('wf exp_task v3 passed')
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == '__main__':
    run()
