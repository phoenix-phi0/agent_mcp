# 经验库索引（改代码验收流程 code_accept.wf）

条目文件在 `workflow_demo/prompts/entries/<id>.md`：第一行是一行 JSON 元信息，第二行起是正文（情况 / 做法 / 为什么）。

| id | kind | priority | applies_to 摘要 | 一句话内容 | 出处条数 |
|---|---|---|---|---|---|
| test_audit_leftover | pitfall | 1 | tests/**、tools/cmd_table.json、workflow_demo/*.wf；词：命令表、指令、cmd | 跑完测试用 git status 查未跟踪产物，删掉 data/tmp/cmd/audit.jsonl，新测试把 CMD_HOME 指到临时目录 | 4 |
| return_shape_whole_dict_compare | pitfall | 1 | tools/**、scripts/**、verbs/**；词：返回值、字段、新增键 | 改返回值结构前先搜整字典比较的旧测试；不在允许清单里就写 need_architect，不照验收意见越界去改 | 5 |
| pytest_run_entry_when_script_denied | practice | 1 | tests/**；词：跑测试、打印 ok、requires approval | 直接跑测试脚本被拒时用 pytest -o python_functions=run 跑同一入口，没收集到不算跑过 | 6 |
| ambiguity_to_need_architect | practice | 1 | 不限路径；词：至少、上限、优先、不变、之前做 | 需求两条规则冲突或有两种读法时，第一次交就写进 need_architect，带最小输入和两种结果 | 6 |
| submit_required_fields | pitfall | 1 | 不限 | 交结果前对着【怎么交】核对字段：必填不漏（changes）、不多写、不放错层级 | 2 |
| cmd_table_main_repo_path | pitfall | 2 | tools/cmd_table.json、scripts/cmd/**、tests/tools/test_cmd.py；词：命令表、cmd.run_as | 经命令表跑的是主仓库代码；测试里把表中主仓库路径换成 __file__ 推出的根，用 CMD_TABLE 指向临时表 | 3 |
| write_after_all_checks | practice | 2 | tools/**、scripts/**；词：写回、写文件、出错时文件不变 | 所有可能报错的步骤（含拼摘要）排在写文件之前，临时文件加 os.replace，测试断言报错后字节不变 | 2 |
| wf_condition_var_braces | pitfall | 2 | workflow_demo/*.wf；词：如果、条件、开关 | .wf 条件里引用入口变量写 {brief}，裸名恒为假且不报错 | 1 |
| keep_old_behavior_regression | practice | 2 | tools/**、scripts/**；词：行为不变、与改动前一致 | 新逻辑只放新分支，加一条旧输入回归用例，每次返工后连同旧用例全部重跑 | 3 |
| sandbox_blocked_copy | pitfall | 3 | 不限路径；词：复制、原样、逐字节 | 沙箱拦住 cp 或读工作树外文件时不手抄大文件，在 need_architect 写清源、目标、排除项和验证命令 | 2 |

## 说明

- 条目第一行的 `"status"`：`active` 生效（build_task_prompt `--lessons active` 时追加），`draft` 只在 `--lessons all`（实验用）时追加，`retired` 永远不用。
- 现在生效的 5 条：ambiguity_to_need_architect、return_shape_whole_dict_compare、keep_old_behavior_regression、submit_required_fields（第三、四轮对比实验 fact / exp 两组：返工 2 对 0、一次通过 10/12 对 12/12，h2、h3 的歧义按条目写法提进 need_architect）；pytest_run_entry_when_script_denied 改成通用条目（第四轮 h5 两组第一次改代码就被沙箱拦住，按任务描述猜不出来，所以每份任务书都带）。其余 5 条仍是 draft。
- 命中规则（applies_to）已在 17f2632 收紧：去掉宽路径和常见词，每个任务一般命中 2–3 条；表里「applies_to 摘要」一列是收紧前的写法，以条目文件第一行为准。
- 出处的写法是「运行文件名#步号 步骤名」，运行文件在 `workflow_demo/runs/` 下，步号是运行记录里该步的 `step` 值。
- 只有一处出处的条目（wf_condition_var_braces）和只在一次运行里出现的条目（write_after_all_checks、sandbox_blocked_copy、submit_required_fields 的两步在同一次运行）证据较薄，过目时请重点看。
- 没有收进来的候选：流程侧的问题（工程师已写 need_architect 但验收仍判需修改、把返工烧完）不是工程师能避开的，没有写成经验条目。
