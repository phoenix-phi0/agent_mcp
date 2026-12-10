# exprun

离线实验提交、预检、花钱确认与结果拉取命令行工具（`exprun`）。

## 项目用法

### 运行环境

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
```

### 命令格式

```bash
.venv/bin/python exprun.py [--state-dir DIR] <子命令> [参数]
```

- `--help`：打印帮助并退出（退出码 `0`，无结果行）。
- `--state-dir DIR`：显式指定状态目录；未指定时默认使用 `exprun.py` 同级目录下的 `.exprun_state`（不读取环境变量覆盖）。
- 除 `--help` 外，所有命令 `stdout` 最后一行均为单行 JSON（`ensure_ascii=True`，整行不超过 8000 字符），包含 `ok`、`code`、`retryable`、`action`、`detail` 五个键；`ok=true` 退出码 `0`，`ok=false` 退出码 `1`。

### 离线测试

```bash
.venv/bin/python -m pytest -q
```

---

## 实现前核对

以下四项均以只读方式核对 `/workspace/agent_mcp/` 下的对应源码（不修改、不执行其中代码）：

### 1. `verbs/workflow/_workflow.py:573-580`

- **看到的事实**：
  - 在 `verbs/workflow/_workflow.py:509-519` 构造 `request` 与 `event_request`，包含 `step`（1-based 整数计数器 `steps[0]`）、`line`（行号）、`name`（节点名）、`role`（角色名）、`task`、`context`、`record`，以及可选的 `format`、`item`（`event_request["item"]` 剔除 `key`）、`command`、`confirm_node`。
  - 在 `573-580` 行 `stop()` 停点处，调用 `trace.add(type="task", **event_request, status="waiting", attempt=pending["attempt"])` 写入事件，并更新 `trace.data`。
  - 在 `620-622` 行外部交结果（`action == "result"`）时，调用 `trace.add(type="task", **event_request, started=_stamp(), status="ok", source="external", model="external", seconds=0.0, result=decision["result"], actor=decision.get("actor", "workflow_ctl"), **metadata)`。
- **对本项目的影响（流程记录字段名）**：
  - 约定中假设的事件字段 `events[].agent` 与 `events[].output` 在真实 trace 中分别对应 `role`（或外部回填时的 `actor`）与 `result`；`step` 在真实 trace 中为整数序号，节点名在 `name` / `record` 中。
  - `exprun/trace.py` 顶部的字段映射常量需按上述真实字段名映射，同时保持 `load_spend_approval` 的对外签名与返回结构不变。

### 2. `tools/workflow_ctl.py:196-206`

- **看到的事实**：
  - `Control.__init__`（`tools/workflow_ctl.py:196-206`）遍历 `(self.old or {}).get("events", [])`，仅处理 `e.get("type") == "task"` 且 `"step" in e` 的事件；当 `rewind` 指定时跳过 `e["step"] >= rewind`。
  - 按 `status` 分类回放：`ok` 记入 `self.replay[e["step"]]`，`review` 记入 `self.held[e["step"]]`，`error` / `rejected` 记入 `self.carry[e["step"]]`。
  - `seq` 会在回放重建 trace 时重新编号，而 `step` 为任务节点的整数序号。
- **对本项目的影响（流程记录字段名与唯一键）**：
  - 账本防重放唯一键不能使用会随回放重编的 `seq`，必须使用 `(trace_realpath, step, started)`。
  - `exprun/trace.py` 读取流程记录时需从 `events` 中按 `type == "task"`、`source == "external"`、`format == "exp_spend_v4"` 以及人工标识（`role` / `actor`）筛选目标事件。

### 3. `tools/cmd.py:276-308`

- **看到的事实**：
  - `tools/cmd.py:276-308` 按 `spec['type']` 对参数做校验与归一化：支持 `path`、`path_list`、`int`、`enum`、`text`、`text_list`、`bool`、`object`；`path_list` / `text_list` 收到单个字符串时会自动包装为单元素列表；不支持 `float` 类型。
  - 随后的 `_prepare`（`353-365` 行）使用 `shlex.quote` 对各参数值转义（`list` 以空格拼接各项，`bool` 转为 `true`/`false`，未传 `bool` 默认 `'false'`，其余未传参数默认 `"''"`），再对 `command['steps']` 执行 `s.format_map(fields)` 渲染命令。
- **对本项目的影响（命令渲染规则）**：
  - `devtools/cmdtable.py` 渲染临时命令表时须遵循 `shlex.quote` + 缺省值填充 + `format_map` 规则。
  - 由于 `cmd.py` 没有 `float` 类型，费用上限（`cost_cap_cny`）与重试次数等不作为命令表参数，由内核直接从 `trace` 与 `job_spec` 读取；`exprun_` 表项参数名须与 `exp_task_v4.wf` 传参严格对应。

### 4. `_stamp` 时间精度

- **看到的事实**：
  - `verbs/workflow/_workflow.py:228-229` 与 `tools/workflow_ctl.py:67-68` 中 `_stamp()` 均定义为 `time.strftime("%Y-%m-%dT%H:%M:%S%z")`，仅精确到秒（无毫秒/微秒），带本地时区偏移。
- **对本项目的影响（`started` 精度对唯一键的影响）**：
  - `started` 仅有秒级精度，同一流程文件同一 `step` 若在同一秒内被多次记录，`(trace_realpath, step, started)` 的字符串形式可能相同。
  - 账本唯一键须原样保留事件 `started` 的字符串形式（不做重格式化或截断），并在 `confirm` 同键重入时严格按唯一键做幂等或冲突判定。

---

## 与决议的差异

以下逐条比对两份会议记录（`/workspace/agent_mcp/workflow_demo/runs/20261210-100858-meeting_workflow.json` 中 `events[21].result.decision` 全文，以及 `/workspace/agent_mcp/workflow_demo/runs/20261210-095049-meeting_workflow.json` 中 `events[27].result.speech` 错误码矩阵）与本约定全项目部分的差异：

1. **CODES 名字与错误码矩阵**
   - **决议原文位置**：`20261210-095049-meeting_workflow.json` `events[27].result.speech`（【2 错误码矩阵与锁顺序，定稿建议】）及 `20261210-100858-meeting_workflow.json` `events[21].result.decision`（第二节状态汇报类、第三节 `CONFIRM_INVALID`）。
   - **决议原文要点**：使用 `E_ARGS`、`E_STATE_BUSY`、`E_NO_JOB`、`E_JOB_EXISTS`、`E_FORBIDDEN_FILE`、`E_PREREG_HASH`、`E_DUP_REMOTE`、`E_SHA_MISMATCH`、`E_PREFLIGHT_*`、`E_DEP_LOCK`、`E_COST_CAP`、`E_NO_CAPACITY` 等 `E_*` 命名及 `CONFIRM_INVALID`；状态汇报类提及 `RUNNING`、`PARTIAL`、`OVERDUE`、`COST_LIMIT_EXCEEDED`、`FINISHED`。
   - **本约定写法**：`exprun/errors.py` 采用 27 个语义化错误码（`OK`、`PARTIAL`、`USAGE`、`INPUT_INVALID`、`INTERNAL`、`STATE_DIR_INVALID`、`LOCK_BUSY`、`JOB_NOT_FOUND`、`JOB_STATE_CONFLICT`、`MANIFEST_FORBIDDEN`、`MANIFEST_HOLDOUT_BLOCKED`、`MANIFEST_PATH_ESCAPE`、`MANIFEST_ARCHIVE_UNREADABLE`、`MANIFEST_MISMATCH`、`PREREG_REQUIRED`、`PREREG_SHA_MISMATCH`、`PREREG_SCOPE_VIOLATION`、`SPEC_INVALID`、`PREFLIGHT_FAILED`、`PREFLIGHT_STALE`、`TRACE_INVALID`、`SPEND_NOT_APPROVED`、`COST_CAP_INVALID`、`SPEND_ALREADY_USED`、`PLATFORM_UNSUPPORTED`、`PLATFORM_ERROR`、`FETCH_FAILED`），不使用 `E_*` 或 `CONFIRM_INVALID`；错误先后顺序按约定 `conventions` 矩阵执行。

2. **入口位置与 state 目录位置**
   - **决议原文位置**：`20261210-100858-meeting_workflow.json` `events[21].result.decision`（第一节「沿用上一场已定」、第五节「拆分与合并闸」）。
   - **决议原文要点**：新建 `tools/exprun.py`，独立 state 放 `work/{project}` 外。
   - **本约定写法**：入口为项目根目录 `exprun.py`（不修改 `/workspace/agent_mcp/tools/`），`exprun.config.DEFAULT_STATE_DIR` 为 `<exprun.py 所在目录>/.exprun_state`，测试通过 `--state-dir` 指向 `pytest` 的 `tmp_path`。

3. **ACTIONS 集合**
   - **决议原文位置**：`20261210-100858-meeting_workflow.json` `events[21].result.decision`（第一节统一 JSON `{ok,code,retryable,action,detail}`）。
   - **决议原文要点**：仅约定结果行含 `action` 字段，未枚举 `ACTIONS` 取值集合。
   - **本约定写法**：`exprun/errors.py` 固定定义 14 项 `ACTIONS`：`none`、`fix_input`、`retry_same`、`status`、`watch`、`manifest_build`、`preflight`、`prereg_check`、`confirm`、`submit`、`retry`、`fetch`、`stop`、`ask_human`。

4. **job 状态名与迁移**
   - **决议原文位置**：`20261210-100858-meeting_workflow.json` `events[21].result.decision`（第三节 `confirm_id` 与状态机）及 `20261210-095049-meeting_workflow.json` `events[27].result.speech`（`phase=prepared`、`submitted/running`、`phase=overdue`）。
   - **决议原文要点**：围绕 `confirm_id` 与尝试状态管理，提及 `prepared`、`submitted/running`、`overdue` 等阶段。
   - **本约定写法**：以 `job` 为主键定义 8 个全大写状态 `NEW | CONFIRMED | SUBMITTING | SUBMIT_FAILED | RUNNING | DONE | FAILED | STOPPED` 及对应迁移规则；账本条目独立使用 `RESERVED | COMMITTED | SETTLED | RELEASED`。

5. **12 个命令及分级**
   - **决议原文位置**：`20261210-100858-meeting_workflow.json` `events[21].result.decision`（第二节「命令表」）。
   - **决议原文要点**：分为 `read`（`manifest_verify`、`prereg_check`、`status`、`watch`、`ledger`）、`write`（`manifest_build`、`preflight`、`fetch`、`stop`）、`spend`（`confirm`、`submit`、`retry`），`watch` 对应 `exprun_wait`，参数使用 `job_id`/`confirm_id`/`project`。
   - **本约定写法**：同样为 12 个子命令与 `read`/`write`/`spend` 三级权限划分（命令表名 `exprun_` + 子命令），但 CLI 参数统一以 `--job`（及 `confirm` 的 `--trace`）标识任务，不将 `confirm_id`/`project` 作为命令表参数。

6. **`job_spec` 字段**
   - **决议原文位置**：`20261210-100858-meeting_workflow.json` `events[21].result.decision`（第三节 `max_attempts`、`step_name`；第四节 `formats/exp_next_v4.json`）。
   - **决议原文要点**：提及 `job_spec` 含 `max_attempts`（默认 1）、`step_name` 等字段，未给出完整 schema。
   - **本约定写法**：`exprun/schemas/job_spec.schema.json`（`additionalProperties=false`）固定为 8 个字段：`job`、`platform`、`entry`、`args`、`runs`（含 `arm`/`seed`/`eval_sets`）、`max_hours`、`self_stop`、`resources`。

7. **v4 节点顺序**
   - **决议原文位置**：`20261210-100858-meeting_workflow.json` `events[21].result.decision`（第四节 `exp_task_v4.wf`）。
   - **决议原文要点**：`ROBOT prereg_check→manifest_build→manifest_verify→preflight 排在「花钱确认(HUMAN)」之前,通过后才进花钱确认→ROBOT confirm→submit→exprun_wait 圈(见 COST_LIMIT_EXCEEDED 调 ROBOT exprun_stop,overdue 转问人)→exprun_fetch 圈→exp_check after`（`prereg_check` 在最前）。
   - **本约定写法**：`workflow/exp_task_v4.wf` 与约定按原约定顺序执行：`exprun_manifest_build → exprun_manifest_verify → exprun_preflight → exprun_prereg_check → 花钱确认(HUMAN, exp_spend_v4) → exprun_confirm → exprun_submit → exprun_watch → exprun_status → exprun_fetch → exprun_stop → exprun_ledger`（`exprun_prereg_check` 在 `exprun_preflight` 之后、`HUMAN` 花钱确认之前）。已由架构师裁决按原约定执行；裁决理由：manifest build 重建时会删除 preflight.json 与 prereg_check.json，若 prereg_check 排在 manifest_build 之前，会被随后的 manifest_build 删掉，导致后续 confirm/submit 报 PREREG_REQUIRED。

8. **`formats` 模块决议核对说明**
   - 本模块（`formats/exp_spend_v4.json`、`formats/exp_next_v4.json`、`tests/test_formats.py`）实现时未直接读取 `/workspace/agent_mcp/workflow_demo/runs/` 下的两份会议记录文件，按当前约定与工作目录内只读底稿副本 `formats/_base/exp_spend.json`、`formats/_base/exp_next.json` 执行；两份底稿均为标准 JSON Schema，测试直接使用 `jsonschema.Draft202012Validator` 校验。

9. **`workflow` 模块决议核对说明**
   - 本模块（`workflow/exp_task_v4.wf`、`devtools/wfcheck.py`、`tests/test_workflow_static.py`、`README.md`）按当前约定与既有裁决实现，除上述第 1~7 条均已裁决按原约定执行的差异外，无新增差异。

以上差异已由架构师裁决按原约定执行（第 1~7 条均已裁决按原约定执行）。

---

## 决议第五节对照表

依据 `20261210-100858-meeting_workflow.json` `events[21].result.decision` 第五节「拆分与合并闸」，对照如下：

| 类别 | 决议第五节要求 | 本项目对应落点 |
| --- | --- | --- |
| 第一批新文件 | 新建 `exprun.py` 及内核、`exprun_cmd_table.fragment.json`（含 `workflow.allow` 名单）、`formats/exp_spend_v4.json`、`formats/exp_next_v4.json`、`workflow/exp_task_v4.wf` 及离线测试 | 对应本项目根目录与 `exprun/`、`formats/`、`workflow/`、`tests/` |
| 不碰现有文件 | 不修改 `cmd_table.json`、`agent.json`、`llm_router.py`、旧 `.wf` | 严格只读 `/workspace/agent_mcp/`，所有交付物留在项目目录内 |
| 合并闸条件 | R1-REP `j1210_092501` 与 LORA-1 H800 均 `fetched` 后，一次性合并表项、`workflow.allow` 与 `test_cmd.py:228` 示例参数表 | 交付 `exprun_cmd_table.fragment.json` 待合并闸触发后合入 |
| 离线测试 ① | 遍历 `exprun_` 命令 `params`，无 `state_dir`/凭证类名字 | `tests/test_cmd_table_fragment.py::test_no_state_dir_param_and_params_are_business_only`、`tests/test_cmd_table_fragment.py::test_render_state_dir_param_rejected` |
| 离线测试 ② | `list_as('tool_call')` 不含 `submit`/`retry`/`confirm`，`list_as('small_model')` 不含 `preflight` 和任何 `spend` 命令 | 合并后在仓库根补测：`tests/tools/test_exprun_merge.py::CallerPolicyTests::test_list_as_hides_spend_and_small_model_writes`（原为「依赖合并，本批不测」；分级另见 `tests/test_cmd_table_fragment.py::test_spend_level_exactly_three`） |
| 离线测试 ③ | `tool_call` 调 `exprun_submit` 被拒、`workflow` 可调 | 合并后在仓库根补测：`tests/tools/test_exprun_merge.py::CallerPolicyTests::test_spend_only_workflow`、`tests/tools/test_exprun_merge.py::CallerPolicyTests::test_spend_policy_not_overridable_by_table` |
| 离线测试 ④ | `small_model` 调 `preflight`/`manifest_build`/`fetch`/`stop` 被拒，`job start exprun_submit` 代理启动被拒 | 合并后在仓库根补测：`tests/tools/test_exprun_merge.py::CallerPolicyTests::test_small_model_write_and_job_proxy_rejected` |
| 离线测试 ⑤ | `Barrier` 并发：两个 `submit` 同 `confirm` 恰一成功，`submit` 与 `retry` 交错累计不超上限 | `tests/test_spend_concurrency.py::test_concurrent_submit_only_one_succeeds`、`tests/test_spend_concurrency.py::test_concurrent_confirm_same_trace_only_one_succeeds`、`tests/test_ledger_concurrency.py::test_barrier_same_key_exactly_one_wins` |
| 离线测试 ⑥ | `fetch` 被 `SIGKILL` 后重跑续完 | `tests/test_fetch.py::test_fetch_partial_cli_exit_code_zero_and_part_truncation`、`tests/test_fetch.py::test_fetch_segmented_with_fake_clock_and_no_overlap` |
| 离线测试 ⑦ | `exp_step` 对象用 `formats/exp_step.json` 校验 | 合并后在仓库根补测：`tests/tools/test_exprun_merge.py::FormatTests::test_exp_step_object`（用编排引擎的 `tools/wf_submit.load_format` 读 `workflow_demo/formats/exp_step.json`） |
| 离线测试 ⑧ | 表项参数与 `v4` 传参逐一对上 | `tests/test_workflow_static.py::test_v4_exprun_command_params_match_fragment`、`tests/test_cmd_table_fragment.py::test_render_all_entries_parse_with_exprun_argparse` |
| 离线测试 ⑨ | 功能测改临时 `CMD_TABLE` | `tests/e2e/test_e2e_cmdtable.py::test_e2e_full_lifecycle_via_cmdtable`、`tests/e2e/test_e2e_cmdtable.py::test_e2e_with_real_base_table`、`tests/test_cmd_table_fragment.py::test_build_temp_table_does_not_touch_base_and_keeps_entries` |
| 离线测试 ⑩ | `.wf` 静态检查：`submit` 前路径必经 `confirm` 节点 | `tests/test_workflow_static.py::test_v4_submit_and_retry_require_confirm`、`tests/test_workflow_static.py::test_v4_confirm_requires_human_exp_spend_v4`、`tests/test_workflow_static.py::test_v4_submit_to_terminal_requires_stop`、`tests/test_workflow_static.py::test_v4_submit_to_fetch_simple_paths_are_commands_only` |

---

## 命令表片段合并与渲染规则

### 片段合并方式（合并闸之后）

- **合并闸条件**：`R1-REP` 训练 `j1210_092501` 与 `LORA-1` 的 `H800` 评测都取回（`fetched`）之后，再将 `exprun_cmd_table.fragment.json` 一次性合入 `/workspace/agent_mcp/tools/cmd_table.json`（当前不修改 `/workspace/agent_mcp/` 下任何文件）。
- **合并内容**：
  1. 将 `fragment["entries"]` 中的 12 个 `exprun_*` 表项并入 `cmd_table.json["commands"]`（不得与已有表项重名），并将各表项 `steps` 中的 `exprun.py` 路径与 `--state-dir` 固定为部署目标路径（合入生产环境时按需前置对应虚拟环境解释器路径）。
  2. 将 `fragment["workflow_allow"]` 中的 12 个表项名并入 `cmd_table.json["callers"]["workflow"]["allow"]`（去重）。
  3. 同步确保 `cmd_table.json` 调用方策略识别新增级别 `spend`（仅 `workflow` / 授权链路可用，`tool_call` 与 `small_model` 不可用）。
- **测试期用法**：离线与端到端测试通过 `devtools.cmdtable.build_temp_table(base_table, fragment, state_dir, exprun_py, out)` 只读合并到临时副本，不修改原 `cmd_table.json`。

### `tools/cmd.py:276-308` 渲染规则核对结果与 `render_command` 对应关系

- **`tools/cmd.py:276-308`（`_validate`）核对结果**：
  - 拒绝未在 `command["params"]` 中声明的未知参数（`ValueError`）。
  - 缺失参数时：有 `default` 则取默认值，标记 `required=true` 则抛 `ValueError`，其余可选参数跳过。
  - 按 `spec["type"]` 校验：`path_list` / `text_list` 收到单个 `str` 时自动包装为单元素列表；`path` 校验非空、不含 `\x00` 与 `..`、解析后不命中 `deny`、位于 `roots` 之下且匹配 `glob`；`int` 严格校验 `type(value) is int`（排除 `bool`）及 `min..max`；`enum` 校验字符串且属于 `values`；`text` 校验长度 `<= max_len`、不含 `\x00` 及 `pattern` 全串匹配；`bool` 严格校验 `type(value) is bool`；`object` 校验 `isinstance(value, dict)`。
- **与 `devtools.cmdtable.render_command(table, name, params) -> list[str]` 的对应关系**：
  - `render_command` 复用上述 `cmd.py:276-308` 的全部参数校验与默认值/归一化规则（表项不存在抛 `KeyError`，未知参数如 `state_dir`、缺必填或约束不符抛 `ValueError`）。
  - 渲染输出面向 `subprocess.run` / `exprun.cli.run` 的 `argv` 列表（而非 `shell=True` 字符串）：对 `steps[0]` 按 `shlex.split` 拆词，未提供的可选 `--flag {param}` 跳过不输出，`bool` 参数为 `true` 时输出 `--flag`、为 `false` 时省略，已提供的标量/列表参数输出未加壳引号的原始值。
