# 多 agent 编排示例

## 目录

| 类 | 流程（.wf） | 入口（.zs） |
|---|---|---|
| 新建项目 | `project_workflow.wf`、`project_meeting_workflow.wf`、`feature_workflow.wf` | `run_project.zs`、`run_project_meeting.zs`、`run_confirm_p1.zs` |
| 改已有项目 | `change_workflow.wf`、`refactor_workflow.wf`、`frontend_workflow.wf`、`testing_workflow.wf` | `run_change.zs`、`run_refactor.zs`、`run_frontend.zs`、`run_testing.zs` |
| 会议 | `meeting_workflow.wf` | `meeting.zs`（会议页用）、`run_meeting.zs` |
| 改代码和提交 | `code_accept.wf`、`commit.wf` | `run_code_accept.zs`、`run_commit.zs` |
| 实验任务 | `exp_task_workflow.wf`：规划步骤清单（停下让人看，可改）→ 逐步按类型分派执行、机器查规矩（预登记冻结与哈希、留出集每轮一次、花钱先问人、凭证）、验收返工 → 写 `work/<exp_dir>/EXPERIMENTS.jsonl` 和报告；会议结论用「交给流程」填 `content`；离线测试 `tests/tools/test_wf_exp_task.py` | `run_exp_task.zs`（参数 `content? exp_dir?`（默认 rig，已有实验目录）`planner? budget?`） |
| 实验任务 v2（少停） | `exp_task_v2.wf`：同上，另外：监控取回不停；花钱确认的结果给执行 / 返工的工程师看；不再自动返工时先由 ACCEPTOR_SENIOR 高档裁决（通过就走、需修改就按裁决返工一次），定不了才交人；人判需修改就照着返工（最多 2 次）而不是收尾；已定口径 rulings（花钱确认、人工决定、高档裁决、人判逐条累积）连同需求原文、本轮假设传给后面所有执行 / 取回 / 返工 / 验收 / 裁决 / 收尾 / 报告节点。新实验用这个；离线测试 `tests/tools/test_wf_exp_task_v2.py` | `run_exp_task_v2.zs`（参数同上） |
| 实验任务 v3（调度循环） | `exp_task_v3.wf`：规划只列提纲（停下看一眼）→ 两层调度（格式 `exp_next`）：总调度 EXP_DISPATCHER（Fable）一件件决定，简单的直接派工程师、复杂的交二级调度 EXP_PLANNER（sonnet@high）拆子任务，二级说完成后过子目标验收（ACCEPTOR），做不了或越权就上报回总调度；预登记冻结、花钱提交、碰留出数据、判线只由总调度亲自派（二级派了流程拦下）；看结果再决定下一件，做到需求回答完、整体验收（ACCEPTOR_SENIOR）通过为止，不设业务轮数；花钱确认、预登记冻结与哈希、留出集每轮一次、凭证、判线复算仍由机器硬查；只有冻结、判线、碰留出数据或调度要求时才做独立验收；没过不自动返工，由调度决定；连着 5 件没过先卡住裁决再问人；已定口径 rulings 传给所有节点。离线测试 `tests/tools/test_wf_exp_task_v3.py` | `run_exp_task_v3.zs`（参数同上） |
| 实验任务 v4（exprun 提交） | `exp_task_v4.wf`：同 v3（格式 `exp_next_v4`），另外「提交运行」不交工程师，由 exprun 指令节点按 `step.job_spec` 一路执行：manifest_build → manifest_verify → preflight → prereg_check → 花钱确认（人，格式 `exp_spend_v4`，同意时 `cost_cap_cny` 可不填、默认 10 元；确认后在上限内自动提交/重试/监控，按剩余预算算最长时长、超额返回 COST_LIMIT_EXCEEDED）→ exprun_confirm（只认流程记录里人交的同意）→ submit（失败 retry 一次）→ watch / status → fetch → stop → ledger，结果记进 done 给调度看；不同意或 confirm 没过就不提交。运行中 watch / status 报 COST_LIMIT_EXCEEDED 时流程立刻 exprun_stop（看门狗强制关机，不经 confirm 和预算检查）、再取回已有产出、记账本，done 里记「超费停机」交回调度、不自动重试；stop 报 PLATFORM_UNSUPPORTED（Colab）也不卡住，记「靠工具到点自停」。二级调度不能派花钱提交（提交运行或 spend=是），和预登记冻结、碰留出、判线一样由流程拦下交回总调度。要先有冻结的预登记、`jobs/<job>/job_spec.json` 和 `requirements.lock`。离线测试 `tests/tools/test_wf_exp_task_v4.py`（stub 平台、临时指令表和状态目录） | `run_exp_task_v4.zs`（参数同上） |
| 实验任务 v5（上下文瘦身，新运行用这个） | `exp_task_v5.wf`：流程、exprun 指令节点和全部硬规矩同 v4（格式仍用 `exp_next_v4` / `exp_spend_v4`），只改上下文（会议 20261211-163753、`docs/exp_task_context_and_cache_review.md` P0）：① done 存精简快照——name、type、state（通过 / 没过 / 拆分 / 上报 / 拦下 / 完成）、标量 `parent_name=sub.0.name`、`result=r[status,summary,outputs,metrics,decision,状态]`、`check=post.data[problems,decision]`、`review=acc[decide,summary,task]`（result 不留 logs、open_issues，要让调度知道的写进 summary），提交运行另存 exprun 各步 `[状态,data]`；不存整份 step、bad、可变列表 sub（v3 / v4 的 `parent=sub` 是引用，后改 sub 会改到旧记录）；② 各节点按白名单传参考文本、稳定在前（plan、prereg、rulings、done）易变在后：执行只拿 plan_id、prereg、rulings、step、`why=nx.why`、spend、retry，验收 / 升档验收只拿 prereg、rulings、step、result、check（升档加 previous），都不拿 done；二级调度和子目标验收只拿本父任务的子任务记录 subdone；③ 子任务没过时失败原因按任务名记下，调度再派同名任务时作为 retry 交给工程师，别的任务看不到；④ 每轮开头清空临时变量。离线测试 `tests/tools/test_wf_exp_task_v5.py`（v4 的剧本换 v5 入口重跑，加冻结、判线复算、留出一次、二级越权）、`tests/tools/test_wf_exp_ctx.py`（1 / 41 / 112 件子任务回放：每个请求不超过 64 KiB、执行和验收请求不随无关历史变、调度每件只多一条精简记录；同父任务验收评语隔离、改写 sub 后旧记录不变） | `run_exp_task_v5.zs`（参数同上） |
| 早期示例 | `workflow.wf`、`cost_workflow.wf` | `run.zs`、`run_cost.zs`、`run_fresh.zs` |

- 实验任务 v3 / v4（`exp_task_v3.wf`、`exp_task_v4.wf` 和入口）冻结不再改：在跑的流程每次推进都按当前脚本回放，改了会和已记下的步骤对不上；
  它们把整份 done 传给几乎所有节点、上下文随轮数平方增长。新运行用 v5（`run_exp_task_v5.zs`）；要回退就把入口指回 v4。
  v5 的 done 仍随子任务数线性增长（每件约几百字节），长实验（上百件）的精简索引、超 64 KiB 按 ID 分批或转人工、
  引擎「存储」存引用（单独提 issue）和缓存前缀顺序（引擎把任务放在参考文本前）不在 v5 里。
- 只跑过一次的实验入口在 `experiments/`（Fable 架构对比、多项目试跑、早期的按成本分配等），留作对照，不再维护。
  工作目录仍是 `workflow_demo`，里面的 `编排执行 x.wf` 照常按这里找流程。
- 角色卡在 `agents/`，按用途分类，目录见 `agents/CATALOG.md`。卡的 `agent.json` 里有 `category`，`agents` 工具和查看器的换卡下拉按它分组。
- 换卡 / 换模型（`start` / `configure` 的 `roles` / `models`）：键写角色卡名就是按角色（这个角色的所有节点都换），写流程里的节点名就是按节点（只换这个名字的节点，遍历里同名节点每次都换），如 `roles={"验收": "ACCEPTOR_SENIOR", "ENGINEER": "ENGINEER_LITE"}`、`models={"收尾": "cli:claude/haiku"}`。优先级：当次 `execute` 指定 > 分配清单单项 > 按节点 > 按角色 > 流程原值；节点名和角色名同名时按节点并返回 `warnings`；键既不是卡名也不是节点名直接报错并列出可用节点。`configure` 只影响还没跑的节点，改动记进控制文件 history。`status` 的 `overrides` 标明每条是按节点还是按角色，每步的 `override` 写实际用的卡、模型和来源。离线测试 `tests/tools/test_wf_node_override.py`。
- 格式在 `formats/`。
- 机械步骤（不调模型）：节点里写 `指令 命令名 键=值 …`，由内置的机器人（ROBOT）跑命令表里流程能用的命令，不建卡。见 `agents/CATALOG.md` 末尾。
- 人工确认：节点里写 `确认 之后`（跑完停下，人 approve 往下走、reject 带意见重做这一步）、`确认 之前`（开始前停下等 execute）或 `确认 前后`。
  受控运行不管哪种模式都在这里停，和启动时传 confirm_after / confirm_before 效果一样，只是写在流程里，不用每次传。不用为确认单独加 HUMAN 节点。

**待做的小流程**（要新的写级命令，先不做）：
- 回归对照 `regress.wf`：全量回归 → 和已提交版本的结果对照 → 每个新挂的跑 test_report 交 TRIAGE → SCRIBE 汇总。
  要先放行 run_all 和 job，再加一条等后台任务结束的命令（全量回归二十多分钟，指令节点不能一直等），还要定基线从哪来。
- 归档清理、改配置、新仓库入 git：要写入或删除，需要新的写级命令。
- 工作树用完的清理（`git worktree remove`）、把工作树分支合并回主分支：现在由人做。

## 最早的示例

`workflow.wf` 是讨论中的完整缩进式 DSL；`run.zs` 是普通 DSL 入口。
最早只有四个角色：`ARCHITECT`、`ARCHITECT_GLM`、`ENGINEER`、`QA_ENGINEER`。每个角色都包含 `SOUL.md`、`agent.json` 和技能文件。

在 `workflow_demo` 作为工作目录时，执行 `run.zs` 会由 `编排执行`读取 `workflow.wf`。`任务分配`要求把每项的 `agent` 设为已配置的 `ENGINEER`。若要用其他 agent 名称，先建立同名文件夹。

这些示例配置的 `tools` 为空，工程师和 QA 只生成 JSON 记录，不会修改文件或实际运行测试。测试 `python -m tests.tools.test_workflow_demo` 使用假客户端，不发真实模型请求。

## 几条流程

| 流程 | 用途 | 入口示例 |
|---|---|---|
| `workflow.wf` / `cost_workflow.wf` | 从一句需求做一个模块：接口约定 → 审查 → 分配（按成本）→ 实现 → 验收 | `run_cost.zs`、`experiments/run_algo.zs` |
| `feature_workflow.wf` | 在已有项目上按写好的设计加功能（可以跨多个模块） | `run_confirm_p1.zs` |
| `refactor_workflow.wf` | 重构已有代码，行为不变 | `run_refactor.zs` |
| `code_accept.wf` | 改代码验收：在 agent_mcp 的 git 工作树（`work/<wt>`，只有提交过的文件）里改代码 → 查改动范围（超出 allow 返工）→ 工作树里跑测试、HEAD 副本里跑基线、对照失败 → 验收员 ACCEPTOR 按清单验收（把握低或依据抽查对不上换 ACCEPTOR_SENIOR，还低就交给人）→ 需修改返工（最多 2 次）→ 暂存我的改动 → 停下等人提交。机械步骤都是指令节点 | `run_code_accept.zs` |
| `commit.wf` | 提交：代码已经改好只差提交。我的改动 → 查密钥 → 暂存 → 暂存版跑测试、HEAD 副本跑基线、对照失败 → 有新挂交失败分析员 TRIAGE 后停下；没新挂由记录员 SCRIBE 写提交说明 → 停下等人用 git_commit 提交。哪一步不对都直接停下交给人 | `run_commit.zs` |
| `testing_workflow.wf` | 给没有测试的老站补特征测试（本机副本、接口层加真浏览器、截图），跑完写 CONTRACT.json（含 test_cmd），之后交给改项目或重构流程 | `run_testing.zs` |
| `fe_check.wf` | 前端检查：找已有网站前端**现在的问题**（测试流程是把现状记成测试，不判断对不对）。摸底（页面、登录，写 `fe_check/serve.sh`）→ 每页机器巡检（控制台报错、请求失败、三种宽度截图、横向滚动、截字、超出边界、残留文字、死链、axe 可访问性）+ 看图检查 → 交互检查（Playwright 脚本点一遍）→ 汇总成带依据的问题清单（停下等人确认）→ 抽查依据（对不上重判）→ `fd.task` 交给改项目流程。只用正常输入，安全检查不在这里 | `run_fe_check.zs` |
| `meeting_workflow.wf` | AI 会议：参会角色按顺序轮流发言（可以有人：`HUMAN`），可点名追问，主持人每轮判断要不要再开一轮（最多三轮），最后出结论 | `run_meeting.zs` |
| `frontend_workflow.wf` | 给已有 JSON 接口的后端做前端：界面设计 → 设计评审会 → 按结论改设计 → 按页面实现和验收（jsdom 加载真实页面、请求打到真后端）→ 端到端测试 → 整体验收 | `run_frontend.zs` |
| `project_workflow.wf` | 从一句需求做出多模块项目：架构设计 → 架构审查 → 按模块依次（分配 → 实现 → 模块验收，不过就模块内返工；接口在架构里一次约定好，实现和约定不一致就返工）→ 集成测试（场景写成测试）→ 集成验收 | `run_project.zs` |
| `change_workflow.wf` | 改已有项目：按项目的接口约定 `CONTRACT.json` 改。基线核对（跑测试、找约定和代码对不上的地方）→ 改动方案（只列要改、要新增的模块）→ 方案评审会 → 按改动的模块依次分配、实现、模块验收 → 新场景测试 → 集成和回归验收 → 合并回约定 | `run_change.zs` |
| `project_meeting_workflow.wf` | 整项目流程的开会版：架构设计后开一场架构评审会（`review_attendees` 轮流发言、可点名追问、主持人判断，可以有 `HUMAN`），结论有 `todo` 才改架构，代替单人审查；后面和 `project_workflow.wf` 一字不差，集成验收多看一份评审会的保留意见 | `run_project_meeting.zs` |

`project_workflow.wf` 用到块内跳转（标记写在遍历里，每个模块各自返工）和 `清空`（每个模块重新收集实现记录），
格式见 `formats/architecture.json`、`formats/module_acceptance.json`，架构师的写法在 `agents/ARCHITECT/skills/architecture.md`。
离线测试：`tests/tools/test_wf_project.py`。开会版 `project_meeting_workflow.wf` 的入口另可传 `review_attendees`、`moderator`，
离线测试 `tests/tools/test_wf_project_meeting.py`（里面也核对后半段和整项目流程一致：改一边要两边一起改）。

**接口约定和改项目。** 项目根目录的 `CONTRACT.json` 是这个项目的接口约定（architecture 格式的模块、provides/uses、数据模型、
集成场景，加上架构师的裁决 `contract_notes` 和每次写入的 `history`）。整项目流程两版跑完由入口写（`存约定`）；
重构流程最后多两步「约定更新 → 约定核对」（QA 读代码核对，对不上以代码为准修正，最多 2 轮），没有约定的项目也会整理出一份；
改项目流程（`change_workflow.wf`）按它改，跑完由入口合并回去（`合并约定`：改动的模块整份替换、新模块加进来、删除的去掉，
合并后查 uses 和 provides 对不对得上，对不上的记进 `warnings`；方案和约定对不上的硬伤直接报错、不写文件）。
三个动词在 workflow 包里（`verbs/workflow/_contract.py`），写在入口脚本里：`设 contract = 读约定 work/{project}/CONTRACT.json`（没有就是空对象）、
`存约定 文件 arch contract_notes 来源`、`合并约定 文件 plan contract_notes 来源`（后两个写变量名，不带花括号）。
改动方案的格式是 `formats/change_plan.json`（从 architecture.json 生成：模块多 status、change），架构师的写法在 `agents/ARCHITECT/skills/change.md`。
离线测试：`tests/tools/test_wf_contract.py`、`tests/tools/test_wf_change.py`。

**会议和人。** `meeting_workflow.wf` 的入口要设 `topic`、`background`（没有就写「无」）、`attendees`（逗号分隔，按发言顺序），
可选 `moderator`（默认 `MODERATOR`，写 `HUMAN` 就是人来判断和拍板）。全部发言在 `minutes`，结论在 `decision`
（格式 `formats/speech.json`、`meeting_check.json`、`meeting_decision.json`）。
`agents/HUMAN` 是人的卡：`agent.json` 里 `"model": "human"`。受控运行轮到人的卡就停下（不管模式和确认规则），
在查看器上按格式交结果；这一步不能「执行」，要让 AI 代答就换卡或给这个角色换模型。不受控的运行碰到人直接报错。
离线测试：`tests/tools/test_wf_meeting.py`。

**会议只读看代码。** `meeting.zs` 可选参数 `repo`（会议页「开会」表单的「代码目录」）：一个目录，相对 `workflow_demo` 或绝对路径，
要在 agent_mcp 仓库下面（不许 `~`、`/`、家目录、含凭据的目录，校验用 `tools.zcode_tool.check_workdir`）。传了以后入口设流程变量
`meeting_repo`，`verbs/workflow/_agents.py` 把这次运行里 cli:claude / cli:codex / cli:agy 卡的调用（发言、追问、主持判断、结论）
换成 `agentic.sandbox = repo-read-only`、cwd 就是这个目录：claude 只开 Read/Grep/Glob 和只读 Bash（ls、cat、head、tail、wc、grep、rg、
git status/diff/log/show），`dontAsk`、拒 Edit/Write；codex 用 read-only 沙箱；agy deny `write_file(*)`、只放这几条命令。
三家跑完都比对目录（在 git 里只比 git 认的文件），被改了这一步报错。任务后面自动加一句「可以在 <repo> 里只读查看代码…引用代码时写 文件:行」，
仍按原格式（speech 等）提交。超时默认 600 秒，`repo_timeout` 参数或环境变量 `DSL_MEETING_REPO_TIMEOUT` 可调。别的模型（goose、GLM）
照旧纯问答、不加那句；人不受影响。不传 `repo` 和原来完全一样。离线测试：`tests/tools/test_wf_meeting_repo.py`。

**前端检查。** `run_fe_check.zs` 默认从 agent_mcp 仓库开 git 工作树 `work/<project>`（`wt=开`，工作树里没有 `app.db` 这类没提交的真实数据），
检查 kg_v4；别的站点 `wt=关`，自己把站点复制进 `work/<project>`，`content` 写站点说明。检查用的东西都在 `work/<project>/fe_check/`：
摸底的人写 `serve.sh`（`prepare` 建库、灌假数据、建测试账号，只在摸底时跑；`start` 只起服务、要快；`stop` 停干净），
机器巡检写 `scan.json` 和 `shots/`，交互检查写 `interact/*.py`（`def run(page, ctx)`）和 `interact.json`。
机械步骤是指令节点：`fe_serve`、`fe_scan`（一页一次，并进 scan.json）、`fe_interact`（一个脚本一次）、`fe_verify`（抽查依据：
`scan#编号`、`interact:脚本`、截图路径、`文件:行`），都在 `scripts/cmd/fe_tools.py`，用 `/opt/kg_pw_venv` 里的 Playwright；
页面要访问别的主机时一律挡掉并记一笔，不访问外网。可访问性扫描要 axe-core（`npm install --prefix data/tmp/fe_vendor axe-core@4`，没装就跳过并在结果里说明）。
卡：FE_SURVEYOR（摸底）、FE_INSPECTOR（看图）、FE_INTERACTOR（交互）都是 sonnet；FE_QA（汇总）是 Codex sol，跟前面三张不是同一个模型。
格式：`fe_survey`、`fe_review`、`fe_interact`、`fe_findings`（问题条目带严重程度、依据、把握；有问题必须写 `task`）。
离线测试：`tests/tools/test_fe_tools.py`（在有毛病的小站上真跑四个指令）、`tests/tools/test_wf_fe_check.py`（流程剧本）。

**谁做的（人员账号）。** 每人一个名字和自己的口令（`tools/trace_users.py`，账号文件 `~/.config/agent_mcp/trace_users.json`，
只存加盐哈希）。在服务器上自己跑 `python -m tools.trace_users add 张三`，口令只在终端里显示一次；`reset` 换口令、`remove` 删账号，
已登录的会话随之失效。查看器登录时输入自己的口令，交结果、执行、通过、打回、暂停这些操作在记录里就是 `viewer:张三`，
页面上每一步标出谁做的，顶上显示「当前：张三」；MCP 连接器的密钥填自己的口令，记录里是 `workflow_ctl:张三`。
公共口令（TRACE_TOKEN）和原来的 MCP 密钥照旧能用，记作不具名的 `viewer`、`workflow_ctl`。
一个对话里扮演不同的人：MCP 会改动的工具都有可选参数 `who`（如 `approve(..., who="李四")`），这一次就记成自报的
`workflow_ctl~李四`（`~` 表示没核对过，查看器上显示「李四（自报）」），不用建账号。
现在只记「谁做的」，还不按人放行（谁都能交任何一步）。离线测试：`tests/tools/test_trace_users.py`。

**前端。** `frontend_workflow.wf` 全自动跑完，人在查看器上随时介入（暂停、确认规则、替某一步交结果、退回）；想在评审会上发言就把 `HUMAN` 加进 `review_attendees`。
入口要设 `content backend stack goal project web_dir test_cmd review_attendees`，可选 `designer moderator page_engineer page_qa`。
设计师（`DESIGNER`，只读）读后端代码写 `formats/frontend_design.json`：第一页固定是前端骨架（开发服务、测试脚本、共用部分），
每页写调的接口（照后端代码）、元素、操作、状态、验收和测试，另有端到端场景 `flows`。评审会就是会议流程的写法（发言、追问、主持判断、结论），
结论有 `todo` 才改设计。页面由 `FRONTEND_ENGINEER` 实现、`FRONTEND_QA` 验收，工程师报告设计和后端对不上时先交设计师裁决（`design_notes`）。
两张卡放行的测试命令是 `./web/run_tests.sh`，`web_dir` 换名字要一起改卡。截图和看图检查还没接（要装浏览器）。
离线测试：`tests/tools/test_wf_frontend.py`。

**会议页和会后交给流程。** 查看器地址后面加 `meeting/` 就是会议页（`tools/meeting_web`，源码和测试在 `work/meeting_room`，
是用前端流程做出来的）：开会（入口 `meeting.zs`，议题、参会名单、主持人启动时用 vars 传）、会议列表、会议室（轮到 `HUMAN` 时出表单）。
会开完以后会议室里有「交给流程」：选一个声明了 `content`（重构是 `goal`）的入口，结论自动拼成需求填进去，改过再启动。
`run_project.zs`、`run_frontend.zs`、`run_refactor.zs` 开头用 `# 参数：content? project?` 声明了可传参数，
脚本里写成 `设 content = {content 或 原来的默认值}`：不传和以前一样。别的入口想接会议结论，照这个写法加声明就行。
