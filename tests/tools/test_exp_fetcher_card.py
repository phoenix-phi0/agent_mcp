import sys as _sys, pathlib as _pl
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[2]))  # 项目根，run_all 不设 PYTHONPATH
"""取回员卡 EXP_FETCHER 与实验任务流程的接法（静态检查，不调模型）。

- 卡只放行只读命令：rclone 只有 lsf/size/hashsum/copy/copyto，且源固定是 gdrive:colab_cache/；
  没有 python / python3 通配（否则能包一层绕过 rclone 限制），平台工具只放 wait/show/status/budget。
- exp_task_workflow.wf：「监控取回」和它的返工交 {fetcher 或 EXP_FETCHER}，其他返工仍交工程师。
- 入口 run_exp_task.zs 声明了 fetcher 参数。
"""
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
WD = ROOT / 'workflow_demo'
RCLONE = '/workspace/colab_cli/rclone --config /workspace/colab_cli/rclone.conf '


def check(cond, msg):
    if not cond:
        raise AssertionError(msg)
    print('  ✓', msg)


def run():
    card = json.loads((WD / 'agents/EXP_FETCHER/agent.json').read_text(encoding='utf-8'))
    tools = card['agentic']['allowed_tools']
    check(card['category'] == '实现' and len(card['description']) <= 300, '分类是实现，说明不超过 300 字')
    bash = [t[5:-1] for t in tools if t.startswith('Bash(')]
    rcl = [b for b in bash if b.startswith(RCLONE)]
    subs = {b[len(RCLONE):].split(' gdrive:')[0] for b in rcl}
    check(subs == {'lsf', 'size', 'hashsum md5', 'copy', 'copyto'}, f'rclone 只放只读子命令：{sorted(subs)}')
    # 「:*」前缀写法在带冒号的 gdrive: 路径上匹配不上（实测 lsf 被拒），用通配 * 写法（实测能过、delete 被拒）
    check(all(b.endswith(' gdrive:colab_cache/*') for b in rcl), 'rclone 的源固定是 gdrive:colab_cache/（通配写法）')
    bad = [b for b in bash if re.fullmatch(r'python3?:\*', b) or 'rclone' in b and not b.startswith(RCLONE)]
    check(not bad, f'没有 python 通配、没有别的 rclone 写法：{bad}')
    plat = [b for b in bash if b.startswith('python3 ')]
    check(plat and all(re.search(r' (wait|show|status|budget):\*$', b) for b in plat),
          '平台工具只放 wait / show / status / budget')
    check(not any(w in b for b in bash for w in (' delete', ' purge', ' move', ' sync', ' config', ' submit', 'rm ')),
          '没有删除、移动、同步、改配置、提交')
    soul = (WD / 'agents/EXP_FETCHER/SOUL.md').read_text(encoding='utf-8')
    check('不删、不改、不上传云端' in soul and '不打印、不写入任何凭证' in soul, 'SOUL 写明不删改云端、不碰凭证')
    cat = (WD / 'agents/CATALOG.md').read_text(encoding='utf-8')
    check('EXP_FETCHER' in cat, 'CATALOG 里有这张卡')

    wf = (WD / 'exp_task_workflow.wf').read_text(encoding='utf-8')
    m = re.search(r'\n {16}监控取回\n((?: {20}.*\n)+)', wf)
    check(m and '角色 {fetcher 或 EXP_FETCHER}' in m.group(1), '「监控取回」交取回员')
    m = re.search(r'\n {20}取回返工\n((?: {24}.*\n)+)', wf)
    check(m and '角色 {fetcher 或 EXP_FETCHER}' in m.group(1), '监控取回没过时的返工也交取回员')
    m = re.search(r'\n {20}返工\n((?: {24}.*\n)+)', wf)
    check(m and '角色 {engineer 或 EXP_ENGINEER}' in m.group(1), '其他返工仍交工程师')
    check('如果 step.type == 监控取回\n                    取回返工' in wf and
          '如果 step.type != 监控取回\n                    返工' in wf, '两种返工按类型互斥')
    zs = (WD / 'run_exp_task.zs').read_text(encoding='utf-8')
    check('fetcher?' in zs and '设 fetcher = {fetcher 或 EXP_FETCHER}' in zs, '入口声明并设了 fetcher')
    print('exp fetcher card passed')


if __name__ == '__main__':
    run()
