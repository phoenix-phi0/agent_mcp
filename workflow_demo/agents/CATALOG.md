# 角色卡目录

卡都平放在 `agents/<名字>/`（加载按名字找，不分子目录）；分类写在 `agent.json` 的 `category` 里，
只用来分组显示（`agents` 工具、查看器的换卡下拉）。新加卡时 `category` 从下面几类里选：
架构、分析、会议、实现、测试、验收、记录、人。

验收员、失败分析员、记录员（ACCEPTOR / ACCEPTOR_SENIOR、TRIAGE、SCRIBE）的格式都带「依据」和「把握」：
依据是「出处 + 原文」（代码写 `文件:行`，命令输出写命令名），流程用指令 `check_evidence` 按出处抽查原文；
把握是 高 / 中 / 低，ACCEPTOR 把握低或依据对不上，流程换 ACCEPTOR_SENIOR 重判（见 code_accept.wf）。

## 架构
| 卡 | 模型 | 用在 |
|---|---|---|
| ARCHITECT | sonnet@medium | 架构设计、改动方案、重构方案、约定整理（各流程默认） |
| ARCHITECT_GPT | Codex gpt-6.2-astra@medium | 同 ARCHITECT（技能照它复制，改 ARCHITECT 要同步） |
| ARCHITECT_FABLE | Fable@medium | 同 ARCHITECT，顶档 |
| ARCHITECT_GEMINI | Gemini 4 Carbon@medium（cli:agy） | 同 ARCHITECT（技能照它复制，改 ARCHITECT 要同步）；顶档不开 high，免得拆得过细 |
| ARCHITECT_GLM | GLM（goose） | 审查、评审会发言（交格式不稳） |
| DESIGNER | sonnet | 前端界面设计 |
| EXP_DESIGNER | Fable@medium（只读） | 实验设计与评审（experiment_workflow.wf，格式 exp_design / exp_review） |
| EXP_PLANNER | sonnet@medium（实验目录只读） | 实验任务流程（exp_task_workflow.wf）：列实验步骤清单（格式 exp_plan），收尾写实验总表条目和下一步建议（格式 exp_ledger）；v3 里兼任二级调度（格式 exp_next） |
| EXP_PLANNER_GEMINI | Gemini 4 Neon@medium（cli:agy，实验目录只读） | 同 EXP_PLANNER（SOUL 和技能照它复制，改 EXP_PLANNER 要同步）；不占 Claude 额度，换卡用 roles={"EXP_PLANNER": "EXP_PLANNER_GEMINI"} |
| EXP_DISPATCHER | Fable@medium（实验目录只读） | 实验任务流程 v3（exp_task_v3.wf）的总调度：逐件决定下一件事，简单的直接派、复杂的交二级调度拆（格式 exp_next） |

## 分析（只读）
| 卡 | 模型 | 用在 |
|---|---|---|
| REFACTOR_ANALYST | Codex gpt-6.2-sol | 重构前的现状分析 |
| SITE_SURVEYOR | sonnet | 老站现状摸底（测试流程） |
| FE_SURVEYOR | sonnet | 前端检查的摸底：页面清单、登录方式，写 fe_check/serve.sh（prepare / start / stop）（格式 fe_survey） |
| TRIAGE | sonnet@medium | 失败分析：拿对照失败和诊断（test_report）的结果，判断新挂的原因和出处：这次的改动、别人的改动、环境、原来就有、测试本身（格式 failure_analysis） |

## 会议
| 卡 | 模型 | 用在 |
|---|---|---|
| MODERATOR | sonnet | 主持会议：每轮判断、写结论 |

## 实现
| 档 | 卡 |
|---|---|
| 便宜 | ENGINEER_LITE（haiku）、ENGINEER_GPT_LITE（Codex）、ENGINEER_DS_LITE（DeepSeek）、ENGINEER_GO_LITE（Go 项目） |
| 中档 | ENGINEER（sonnet）、ENGINEER_MUSE（Muse，流程里的中档默认用它）、ENGINEER_GPT（Codex）、ENGINEER_DS（DeepSeek）、ENGINEER_GO（Go 项目） |
| 高档 | ENGINEER_SENIOR（opus）、ENGINEER_GPT_SENIOR（Codex astra）、ENGINEER_FABLE（Fable） |
| Gemini | ENGINEER_GEMINI_FAST（Gemini 4 Hydrogen@medium，便宜档：简单、机械的改动）、ENGINEER_GEMINI（Gemini 4 Neon@medium，中档：规格写清楚的一般模块）、ENGINEER_GEMINI_SENIOR（Gemini 4 Carbon@medium，高档：跨模块、鉴权并发、要权衡的任务）。都经 Antigravity CLI（cli:agy），没有系统级沙箱：写文件靠权限规则限在项目目录，放行 python 跑测试等于可写任意文件，安全边界弱于 Codex |
| 前端 | FRONTEND_ENGINEER |
| 仓库 | REPO_ENGINEER（Muse）：在 agent_mcp 的 git 工作树里改代码，改代码验收流程的默认工程师 |
| 实验 | FOREST_WRITER（sonnet，带 Haiku 探针）：决策森林写手，用于 forest_workflow.wf（格式 forest_round）和 forest_team.wf（定方向 forest_plan、合并 forest_round）；FOREST_WORKER（haiku）：按方向写候选并 try 评测，只用于 forest_team.wf（格式 forest_try）；EXP_RUNNER（sonnet）：按实验设计写脚本、用 colab_tool 在 Colab 上跑，用于 experiment_workflow.wf（格式 exp_run）；EXP_ENGINEER_LITE（haiku，无探针）/ EXP_ENGINEER_SENIOR（opus@medium，带 Haiku 只读探针、封存数据禁读）：和 EXP_ENGINEER 同权限同技能的便宜档 / 高档，exp_task_v3.wf 里由调度按难度指派；EXP_ENGINEER（sonnet@medium，带 Haiku 只读探针、封存数据禁读）：实验任务流程（exp_task_workflow.wf）里逐步执行：写代码、冒烟、提交运行、取回、汇总、写 PREREG.json、按预登记公式判线（格式 exp_step）；EXP_FETCHER（sonnet）：实验任务流程的「监控取回」专用：等远端任务、用 rclone 只读从 gdrive:colab_cache/ 取回并核对哈希，不写代码、不提交、不删改云端（格式 exp_step）；SHORTCUT_WRITER（fable）：按专家的输入输出统计手写"简便运算"路由规则、用 sc_tool.py 评测，用于 shortcut_workflow.wf（格式 shortcut_round） |

`MUSE` 也是 Muse 工程师，是早先另一种接法的卡，和 ENGINEER_MUSE 重复，留待决定。

## 测试
| 卡 | 用在 |
|---|---|
| TEST_ENGINEER | 给已实现的功能补测试（不改实现） |
| TEST_ENGINEER_GO | 同上，Go 项目 |
| SITE_TESTER | 老站补特征测试、搭测试环境（只写 tests_char/） |
| FE_INSPECTOR | 前端看图检查（sonnet，只读）：逐张看截图找机器量不出的问题，确认机器报的布局问题真假（格式 fe_review） |
| FE_INTERACTOR | 前端交互检查（sonnet）：写 Playwright 交互脚本（fe_check/interact/），点一遍看反馈和状态（格式 fe_interact） |

## 验收和审查
| 卡 | 用在 |
|---|---|
| QA_ENGINEER | 模块验收、集成验收、基线核对（各流程默认） |
| QA_GPT | 同上，Codex |
| QA_GEMINI | 同上，Gemini 4 Neon@medium（cli:agy，项目只读靠权限规则 + 跑完比对项目文件） |
| QA_ENGINEER_GO | 同上，Go 项目 |
| QA_PLATFORM | 同上，走 Claude Platform |
| FRONTEND_QA | 前端页面验收、整体验收 |
| SITE_QA | 老站测试环境核对、特征测试验收、稳定性检查 |
| REVIEWER_GPT | 方案审查、评审会发言 |
| REVIEWER_GEMINI | 同 REVIEWER_GPT，Gemini 4 Neon@medium（cli:agy），和 Claude、GPT 不同家，做交叉审查 |
| ACCEPTOR | 验收员（中档，Codex sol，只读）：按清单读代码和命令输出逐条验收（格式 accept_check）；和工程师 Muse 不是同一个模型 |
| ACCEPTOR_SENIOR | 高档验收员（Codex astra，只读）：ACCEPTOR 把握低或依据对不上时重判 |
| ACCEPTOR_GEMINI | 验收员（中档，Gemini 4 Neon@medium，cli:agy，只读）：同 ACCEPTOR（格式 accept_check），换一家模型验收时用 |
| FE_QA | 前端问题汇总（Codex sol，只读，和看图、交互不是同一个模型）：去重、核实、定严重程度，写成交给改项目流程的需求（格式 fe_findings，依据由指令 fe_verify 抽查） |

## 记录
| 卡 | 用在 |
|---|---|
| SCRIBE | 记录员（haiku）：写提交说明、汇总报告（格式 record_note）；写出来的先过查密钥再用 |

## 人
| 卡 | 用在 |
|---|---|
| HUMAN | 人：流程停下等人交结果、会议里人发言 |

## 机械步骤（不调模型，没有卡）
- 节点里写 `指令 命令名 键=值 …`，由内置的 ROBOT 执行；卡上不能写 `model: "cmd"`。
- 能用的命令是命令表（`tools/cmd_table.json`）里调用方 `workflow` 放行的：只读命令和几条跑测试的命令；提交、推送、重启服务不在里面。
