"""exprun 并入指令表之后的核对：tools/exprun/README.md「决议第五节对照表」里依赖合并、原项目没测的 ②③④⑦。

② list_as('tool_call') 不含 exprun 的 submit / retry / confirm；list_as('small_model') 不含 preflight 和任何 spend 指令
③ tool_call 调 exprun_submit 被拒，workflow 可调
④ small_model 调 preflight / manifest_build / fetch / stop 被拒，job start exprun_submit 代理启动被拒
⑦ exp_step 对象用 workflow_demo/formats/exp_step.json 校验

只读真实指令表；要真走 run_as 的用例在临时表里把 exprun_* 的 steps 换成 printf（stub 远端），
不调 colab / kaggle / autodl，不碰 data/tmp/exprun_state，不读凭证。
"""
import copy
import json
import os
from pathlib import Path
import shlex
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from tools import cmd, wf_submit

EXPRUN_DIR = ROOT / 'tools' / 'exprun'
FRAGMENT = EXPRUN_DIR / 'exprun_cmd_table.fragment.json'
# exp_step.json 在主检出里还没进版本库：仓库里没有时到主检出里只读找
MAIN_CHECKOUT = Path('/workspace/agent_mcp')

NAMES = {'exprun_manifest_build', 'exprun_manifest_verify', 'exprun_preflight', 'exprun_prereg_check',
         'exprun_status', 'exprun_watch', 'exprun_ledger', 'exprun_confirm', 'exprun_submit',
         'exprun_retry', 'exprun_fetch', 'exprun_stop'}
SPEND = {'exprun_confirm', 'exprun_submit', 'exprun_retry'}
READ = {'exprun_manifest_verify', 'exprun_status', 'exprun_watch', 'exprun_ledger'}
WRITE = NAMES - SPEND - READ
PYTHON = '/workspace/agent_mcp/.venv/bin/python'
EXPRUN_PY = '/workspace/agent_mcp/tools/exprun/exprun.py'
STATE_DIR = '/workspace/agent_mcp/data/tmp/exprun_state'
FRAGMENT_PREFIX = ('/workspace/agent_mcp/workflow_demo/work/exprun2/exprun.py --state-dir '
                   '/workspace/agent_mcp/workflow_demo/work/exprun2/.exprun_state ')


def sample_args(base):
    """每个 exprun_* 一份合法参数（路径都在 base 下，只校验 / 展开，不执行真命令）。"""
    base = str(base)
    return {
        'exprun_manifest_build': {'job': 'demo-job', 'root': base + '/proj'},
        'exprun_manifest_verify': {'job': 'demo-job'},
        'exprun_preflight': {'job': 'demo-job', 'job_spec': base + '/job_spec.json', 'lock': base + '/req.lock'},
        'exprun_prereg_check': {'job': 'demo-job', 'job_spec': base + '/job_spec.json',
                                'prereg': base + '/prereg.json', 'prereg_sha256': 'a' * 64},
        'exprun_status': {'job': 'demo-job'},
        'exprun_watch': {'job': 'demo-job', 'max_seconds': 1, 'interval': 1},
        'exprun_ledger': {},
        'exprun_confirm': {'job': 'demo-job', 'trace': base + '/trace.json'},
        'exprun_submit': {'job': 'demo-job'},
        'exprun_retry': {'job': 'demo-job'},
        'exprun_fetch': {'job': 'demo-job', 'dest': base + '/out', 'budget_seconds': 1},
        'exprun_stop': {'job': 'demo-job'},
    }


class EnvMixin:
    def keep_env(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.home = self.root / 'cmd'
        old = {k: os.environ.get(k) for k in ('CMD_TABLE', 'CMD_HOME')}

        def restore():
            for k, v in old.items():
                if v is None: os.environ.pop(k, None)
                else: os.environ[k] = v
        self.addCleanup(restore)
        os.environ['CMD_HOME'] = str(self.home)

    def use_real_table(self):
        os.environ.pop('CMD_TABLE', None)

    def use_stub_table(self, edit=None):
        """真实表的副本：exprun_* 的 steps 换成 printf（stub 远端），cwd 换成临时目录。"""
        table = json.loads(cmd.TABLE.read_text(encoding='utf-8'))
        for c in table['commands']:
            if c['name'].startswith('exprun_'):
                c['steps'] = ['printf "stub %s %s" ' + c['name'] + ' {job}']
                c['cwd'] = str(self.root)
        if edit:
            edit(table)
        path = self.root / 'table.json'
        path.write_text(json.dumps(table), encoding='utf-8')
        os.environ['CMD_TABLE'] = str(path)
        return table


class MergedTableTests(EnvMixin, unittest.TestCase):
    def setUp(self):
        self.keep_env()
        self.use_real_table()
        self.table = json.loads(cmd.TABLE.read_text(encoding='utf-8'))
        self.fragment = json.loads(FRAGMENT.read_text(encoding='utf-8'))

    def test_entries_merged_once_with_fixed_paths(self):
        names = [c['name'] for c in self.table['commands']]
        self.assertEqual(len(names), len(set(names)), '指令表里有重名')
        merged = {c['name']: c for c in self.table['commands'] if c['name'].startswith('exprun_')}
        self.assertEqual(set(merged), NAMES)
        self.assertEqual(set(self.fragment['entries']), NAMES)
        prefix = f'{PYTHON} {EXPRUN_PY} --state-dir {STATE_DIR} '
        for name, entry in self.fragment['entries'].items():
            with self.subTest(name=name):
                expected = copy.deepcopy(entry)
                self.assertTrue(entry['steps'][0].startswith(FRAGMENT_PREFIX))
                expected['steps'] = [prefix + s[len(FRAGMENT_PREFIX):] for s in entry['steps']]
                self.assertEqual(merged[name], expected)
        self.assertEqual({n for n, c in merged.items() if c['level'] == 'spend'}, SPEND)
        allow = self.table['callers']['workflow']['allow']
        self.assertEqual(len(allow), len(set(allow)), 'workflow.allow 有重复')
        self.assertTrue(set(self.fragment['workflow_allow']) <= set(allow))
        for caller, policy in self.table['callers'].items():
            if caller != 'workflow':
                self.assertNotIn('spend', policy.get('levels', []), caller)
                self.assertTrue(SPEND.isdisjoint(policy.get('allow', [])), caller)

    def test_rendered_steps_parse_with_exprun_cli(self):
        """cmd.py 渲染出的参数（可选参数 ''、bool 写 true/false）经 exprun.py 入口还原后，exprun 的 argparse 认得。"""
        if str(EXPRUN_DIR) not in sys.path:
            sys.path.append(str(EXPRUN_DIR))
        from exprun import cli
        args = sample_args(self.root)
        # (用例名, 指令, 参数, 解析后应有的字段)
        cases = [(name, name, values, {}) for name, values in args.items()]
        cases += [
            ('build_default', 'exprun_manifest_build', args['exprun_manifest_build'],
             {'allow_holdout': False, 'prereg': None, 'prereg_sha256': None}),
            ('build_holdout', 'exprun_manifest_build',
             dict(args['exprun_manifest_build'], allow_holdout=True, prereg=str(self.root / 'prereg.json'),
                  prereg_sha256='b' * 64),
             {'allow_holdout': True, 'prereg': str(self.root / 'prereg.json'), 'prereg_sha256': 'b' * 64}),
            ('preflight_lock', 'exprun_preflight', args['exprun_preflight'],
             {'lock': str(self.root / 'req.lock'), 'env_spec': None, 'stub_imports': None}),
            ('preflight_env', 'exprun_preflight',
             {'job': 'demo-job', 'job_spec': str(self.root / 'job_spec.json'),
              'env_spec': str(self.root / 'env.json'), 'stub_imports': 'torch,numpy'},
             {'lock': None, 'env_spec': str(self.root / 'env.json'), 'stub_imports': 'torch,numpy'}),
            ('ledger_all', 'exprun_ledger', {}, {'job': None}),
            ('ledger_job', 'exprun_ledger', {'job': 'demo-job'}, {'job': 'demo-job'}),
            ('watch', 'exprun_watch', args['exprun_watch'], {'max_seconds': 1.0, 'interval': 1.0}),
            ('fetch', 'exprun_fetch', args['exprun_fetch'], {'budget_seconds': 1.0}),
        ]
        parser = cli._build_parser()
        for key, name, values, expect in cases:
            with self.subTest(case=key):
                command = next(c for c in self.table['commands'] if c['name'] == name)
                steps = cmd._prepare(command, cmd._validate(command, values))
                self.assertEqual(len(steps), 1)
                tokens = shlex.split(steps[0])
                self.assertEqual(tokens[:4], [PYTHON, EXPRUN_PY, '--state-dir', STATE_DIR])
                ns = parser.parse_args(cli.from_cmd_table_argv(tokens[2:]))
                self.assertEqual(ns.state_dir, STATE_DIR)
                if 'job' in values:
                    self.assertEqual(ns.job, values['job'])
                for field, value in expect.items():
                    self.assertEqual(getattr(ns, field), value, field)
        # 不经入口还原时，这几种渲染结果 exprun 不认（这正是入口要还原的原因）
        for name in ('exprun_manifest_build', 'exprun_preflight'):
            with self.subTest(raw=name):
                command = next(c for c in self.table['commands'] if c['name'] == name)
                tokens = shlex.split(cmd._prepare(command, cmd._validate(command, args[name]))[0])
                with self.assertRaises(Exception):
                    parser.parse_args(tokens[2:])


class CallerPolicyTests(EnvMixin, unittest.TestCase):
    def setUp(self):
        self.keep_env()
        self.args = sample_args(self.root)

    def names(self, caller):
        return {c['name'] for c in cmd.list_as(caller)}

    def assert_rejected(self, caller, name, args=None, reason=None):
        result = cmd.run_as(caller, name, self.args.get(name, {}) if args is None else args)
        self.assertEqual(result['status'], 'rejected', (caller, name, result))
        if reason:
            self.assertEqual(result['reason'], reason)
        return result

    def test_list_as_hides_spend_and_small_model_writes(self):
        """② 用真实指令表。"""
        self.use_real_table()
        tool_call = self.names('tool_call')
        self.assertTrue(SPEND.isdisjoint(tool_call), tool_call & SPEND)
        self.assertTrue(READ | WRITE <= tool_call)
        self.assertEqual({c['name'] for c in cmd.list()}, tool_call)
        small = self.names('small_model')
        self.assertNotIn('exprun_preflight', small)
        spend_levels = {c['name'] for c in json.loads(cmd.TABLE.read_text(encoding='utf-8'))['commands']
                        if c['level'] == 'spend'}
        self.assertTrue(spend_levels and spend_levels.isdisjoint(small), spend_levels & small)
        self.assertTrue(WRITE.isdisjoint(small))
        self.assertTrue(READ <= small)
        self.assertTrue(NAMES <= self.names('workflow'))
        for caller in ('tool_call', 'small_model'):
            listing = cmd.describe_as(caller)
            for name in SPEND:
                self.assertNotIn(name + '(', listing)
            self.assertEqual(cmd.describe_as(caller, 'exprun_submit'), '指令不存在或无权限。')

    def test_spend_only_workflow(self):
        """③ tool_call 调 exprun_submit / retry / confirm 被拒；workflow 可调（stub 远端）。"""
        self.use_stub_table()
        for name in sorted(SPEND):
            with self.subTest(name=name):
                self.assert_rejected('tool_call', name, reason='caller: not permitted for command')
                self.assertEqual(cmd.run(name, self.args[name])['status'], 'rejected')
                self.assert_rejected('small_model', name, reason='caller: not permitted for command')
                ok = cmd.run_as('workflow', name, self.args[name])
                self.assertEqual(ok['status'], 'ok', ok)
                self.assertEqual(ok['output'], f'stub {name} demo-job')
        # spend 不是只读，不能带 out
        self.assert_rejected('workflow', 'exprun_submit', {'job': 'demo-job', 'out': ['count']})
        audit = [json.loads(x) for x in (self.home / 'audit.jsonl').read_text(encoding='utf-8').splitlines()]
        self.assertIn(('tool_call', 'exprun_submit', 'rejected'), {(r['caller'], r['name'], r['status']) for r in audit})

    def test_small_model_write_and_job_proxy_rejected(self):
        """④ small_model 调 preflight / manifest_build / fetch / stop 被拒；job start exprun_submit 被拒。"""
        self.use_stub_table()
        for name in ('exprun_preflight', 'exprun_manifest_build', 'exprun_fetch', 'exprun_stop'):
            with self.subTest(name=name):
                self.assert_rejected('small_model', name, reason='caller: not permitted for command')
                self.assertEqual(cmd.run_as('tool_call', name, self.args[name])['status'], 'ok')
        self.assertEqual(cmd.run_as('small_model', 'exprun_status', self.args['exprun_status'])['status'], 'ok')
        for caller in ('small_model', 'tool_call'):
            for name in sorted(SPEND):
                with self.subTest(caller=caller, job_start=name):
                    self.assert_rejected(caller, 'job', {'action': 'start', 'command': name, 'args': self.args[name]},
                                         reason='command: caller is not permitted')
        self.assert_rejected('small_model', 'job', {'action': 'start', 'command': 'exprun_preflight',
                                                    'args': self.args['exprun_preflight']},
                             reason='command: caller is not permitted')
        jobs = self.home / 'jobs'
        self.assertFalse(jobs.exists() and any(jobs.iterdir()), '被拒的 job start 不该建任务目录')

    def test_spend_policy_not_overridable_by_table(self):
        """表里给别的调用方配了 spend 级或点名放行，cmd.py 仍只让 workflow 调 spend。"""
        def edit(table):
            table['callers']['tool_call']['levels'].append('spend')
            table['callers']['small_model']['allow'].extend(sorted(SPEND))
            table['callers']['other'] = {'levels': ['read', 'write', 'spend'], 'allow': sorted(SPEND)}
        self.use_stub_table(edit)
        for caller in ('tool_call', 'small_model', 'other'):
            self.assertTrue(SPEND.isdisjoint(self.names(caller)), caller)
            for name in sorted(SPEND):
                with self.subTest(caller=caller, name=name):
                    self.assert_rejected(caller, name)
                    self.assert_rejected(caller, 'job', {'action': 'start', 'command': name, 'args': self.args[name]})
        self.assertEqual(cmd.run_as('other', 'exprun_status', self.args['exprun_status'])['status'], 'ok')

    def test_workflow_needs_allow_entry_for_spend(self):
        """workflow 能调 spend 靠的是 allow 点名；从 allow 去掉就调不了（spend 不是 workflow 的整级放行）。"""
        def edit(table):
            allow = table['callers']['workflow']['allow']
            allow.remove('exprun_submit')
        self.use_stub_table(edit)
        self.assert_rejected('workflow', 'exprun_submit', reason='caller: not permitted for command')
        self.assertEqual(cmd.run_as('workflow', 'exprun_retry', self.args['exprun_retry'])['status'], 'ok')


class FormatTests(unittest.TestCase):
    @staticmethod
    def workdir(name):
        for base in (ROOT / 'workflow_demo', MAIN_CHECKOUT / 'workflow_demo'):
            if (base / 'formats' / f'{name}.json').is_file():
                return base
        return None

    def test_exp_step_object(self):
        """⑦ exprun 提交运行这一步交的 exp_step 对象，用 workflow_demo/formats/exp_step.json 校验。"""
        base = self.workdir('exp_step')
        if base is None:
            self.skipTest('workflow_demo/formats/exp_step.json 不在仓库里，主检出里也没有')
        schema = wf_submit.load_format(base, 'exp_step')
        step = {'status': '等待中', 'summary': 'exprun_submit 已提交 demo-job（stub 平台），等 exprun_watch',
                'outputs': [{'path': 'runs/demo-job/manifest.json', 'note': 'exprun_manifest_build 的清单'}],
                'logs': ['data/tmp/exprun_state/jobs/demo-job/job.json'], 'platform': 'stub',
                'job_ids': ['stub-demo-job-1'], 'cost_actual': '预留 50 元', 'open_issues': []}
        self.assertEqual(wf_submit.validate(schema, step), [])
        done = dict(step, status='完成', metrics={'acc': 0.5}, summary='exprun_fetch 取回 2 个文件')
        self.assertEqual(wf_submit.validate(schema, done), [])
        for bad in (dict(step, status='已提交'), {k: v for k, v in step.items() if k != 'logs'},
                    dict(step, remote_id='stub-demo-job-1'), dict(step, outputs=[{'note': '缺 path'}]),
                    dict(step, summary='')):
            with self.subTest(bad=bad):
                self.assertTrue(wf_submit.validate(schema, bad))

    def test_v4_formats_load_with_engine_loader(self):
        """合入的 v4 格式在仓库 workflow_demo/formats/ 下，编排引擎的加载器能读、能校验。"""
        base = ROOT / 'workflow_demo'
        spend = wf_submit.load_format(base, 'exp_spend_v4')
        self.assertEqual(wf_submit.validate(spend, {'decide': '同意', 'note': '批准', 'cost_cap_cny': 50}), [])
        # 人定 2026-12-10：同意时上限可不写，按默认 10 元
        self.assertEqual(wf_submit.validate(spend, {'decide': '同意', 'note': '不写上限按默认'}), [])
        self.assertTrue(wf_submit.validate(spend, {'decide': '同意', 'note': '超硬上限', 'cost_cap_cny': 1000.01}))
        nxt = wf_submit.load_format(base, 'exp_next_v4')
        self.assertEqual(nxt.get('title'), 'exp_next_v4')
        self.assertTrue((base / 'exp_task_v4.wf').is_file())


if __name__ == '__main__':
    unittest.main()
