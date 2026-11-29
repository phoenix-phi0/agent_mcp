"""build_task_prompt（任务书机器人 scripts/cmd/task_prompt）接进指令表后的检查：
用真实指令表、caller=workflow 调用；再跑任务书机器人自带的测试（当前解释器有 pytest 才跑）。"""
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from tools import cmd

BOT = ROOT / 'scripts/cmd/task_prompt'
CODE = ('def login(user, pw):\n'
        '    """Check the password and return a token."""\n'
        '    if not pw:\n'
        '        raise ValueError("empty password")\n'
        '    return "tok"\n')
NEED = '改 login，签名: login(user, pw, timeout=5)，返回字段: token'


def worktree_table(directory):
    """真实指令表里各命令的步骤和 cwd 中的主仓库路径，换成本测试所在仓库的根目录，写成临时表文件，返回路径。"""
    table = json.loads((ROOT / 'tools/cmd_table.json').read_text(encoding='utf-8'))
    pattern = re.compile(r'/workspace/agent_mcp(?![\w-])')
    for command in table['commands']:
        command['steps'] = [pattern.sub(lambda _: str(ROOT), step) for step in command['steps']]
        if 'cwd' in command:
            command['cwd'] = pattern.sub(lambda _: str(ROOT), command['cwd'])
    path = Path(directory) / 'table.json'
    path.write_text(json.dumps(table, ensure_ascii=False), encoding='utf-8')
    return path


class BuildTaskPromptTests(unittest.TestCase):
    def setUp(self):
        self.old = {key: os.environ.get(key) for key in ('CMD_TABLE', 'CMD_HOME')}
        self.addCleanup(self.restore)
        (ROOT / 'data/tmp').mkdir(parents=True, exist_ok=True)
        self.tmp = Path(tempfile.mkdtemp(prefix='btp_test_', dir=ROOT / 'data/tmp')).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        os.environ['CMD_HOME'] = str(self.tmp / 'state')
        os.environ['CMD_TABLE'] = str(worktree_table(self.tmp))
        repo = self.tmp / 'repo'
        (repo / 'tools').mkdir(parents=True)
        (repo / 'tools' / 'a.py').write_text(CODE, encoding='utf-8')
        self.repo = repo

    def restore(self):
        for key, value in self.old.items():
            if value is None: os.environ.pop(key, None)
            else: os.environ[key] = value

    def args(self, **over):
        base = {'root': str(self.repo), 'files': '["tools/*.py"]', 'change_text': NEED}
        base.update(over)
        return base

    def call(self, args, caller='workflow'):
        return cmd.run_as(caller, 'build_task_prompt', args)

    def result(self, args):
        out = self.call(args)
        self.assertEqual(out['status'], 'ok', out)
        return json.loads(out['output'].rstrip('\n').splitlines()[-1]), out['output']

    def test_a_normal(self):
        res, raw = self.result(self.args())
        self.assertIs(res['ok'], True, res)
        self.assertIs(res['ready'], True, res)
        self.assertTrue(res['prompt'].strip())
        self.assertNotIn(str(self.tmp), res['prompt'])
        self.assertNotIn(str(self.tmp), raw)
        res2, raw2 = self.result(self.args())
        self.assertEqual(raw, raw2)

    def test_b_not_ready(self):
        res, _ = self.result(self.args(change_text=''))
        self.assertIs(res['ready'], False)
        self.assertIn('change_text', [m['key'] for m in res['missing']])
        res, _ = self.result(self.args(files='["../outside/*.py"]'))
        self.assertIs(res['ready'], False)

    def test_c_validation(self):
        for bad in (self.args(root='/etc'), self.args(extra='x'), self.args(mode='other'),
                    self.args(max_asserts=0), self.args(max_chars=100)):
            with self.subTest(bad=bad):
                out = self.call(bad)
                self.assertEqual(out['status'], 'rejected', out)

    def test_d_permissions(self):
        out = self.call(self.args(), caller='small_model')
        self.assertEqual(out['status'], 'rejected', out)
        for caller in ('workflow', 'tool_call'):
            with self.subTest(caller=caller):
                out = self.call(self.args(), caller=caller)
                self.assertEqual(out['status'], 'ok', out)
        self.assertNotIn('build_task_prompt', {c['name'] for c in cmd.list_as('small_model')})

    def test_g_lessons_all(self):
        res, _ = self.result(self.args(lessons='all'))
        self.assertIn('submit_required_fields', res['lessons'])
        self.assertIn('### submit_required_fields', res['prompt'])
        self.assertIn('## 通用经验（来自经验库，供参考）', res['prompt'])

    def test_h_lessons_active_only_active(self):
        """active 只带真实经验库里 status=active 的条目；all 是它的超集。不写死哪些条目生效，库改了也照样成立。"""
        status = {}
        for p in (ROOT / 'workflow_demo/prompts/entries').glob('*.md'):
            meta = json.loads(p.read_text(encoding='utf-8').split('\n', 1)[0])
            status[meta['id']] = meta['status']
        res, _ = self.result(self.args(lessons='active'))
        self.assertTrue(all(status.get(i) == 'active' for i in res['lessons']), res['lessons'])
        res_all, _ = self.result(self.args(lessons='all'))
        self.assertTrue(set(res['lessons']) <= set(res_all['lessons']), (res['lessons'], res_all['lessons']))
        if status.get('submit_required_fields') == 'active':
            # 通用条目（applies_to 为空）生效后，任何任务都会带上
            self.assertIn('submit_required_fields', res['lessons'])
        if not res['lessons']:
            res_off, _ = self.result(self.args())
            self.assertEqual(res['prompt'], res_off['prompt'])

    def test_i_lessons_bad_rejected(self):
        out = self.call(self.args(lessons='bad'))
        self.assertEqual(out['status'], 'rejected', out)

    def test_f_uses_this_tree(self):
        table = json.loads(Path(os.environ['CMD_TABLE']).read_text(encoding='utf-8'))
        command = next(c for c in table['commands'] if c['name'] == 'build_task_prompt')
        self.assertIn(str(BOT), command['steps'][0])
        self.assertEqual(command['level'], 'write')

    def test_e_bot_own_tests(self):
        try:
            import pytest  # noqa: F401
        except ImportError:
            print('跳过 task_prompt 自带测试：没有 pytest')
            return
        proc = subprocess.run([sys.executable, '-m', 'pytest', '-q', '-p', 'no:cacheprovider'], cwd=str(BOT),
                              capture_output=True, text=True, env=dict(os.environ, PYTHONDONTWRITEBYTECODE='1'))
        self.assertEqual(proc.returncode, 0, proc.stdout[-2000:] + proc.stderr[-1000:])


if __name__ == '__main__':
    unittest.main()
