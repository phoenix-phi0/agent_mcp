# 实验任务流程 v5（exp_task_v5.wf）的入口：流程和 v4 相同（规划提纲 → 两层调度循环 → exprun 指令节点提交运行 → 总表和报告），
# 区别只在上下文：done 存精简快照（标量 + 投影，不存整份 step / bad / 可变的 sub），各节点按白名单传参考文本
# （执行、验收不拿 done，二级调度只拿本父任务的子任务记录），见 exp_task_v5.wf 开头。v3 / v4 的入口不动（在跑的流程照旧），新运行用这个。
# 和 run_exp_task_v4.zs 参数相同。
# 启动：workflow.start(workflow_demo, entry=run_exp_task_v5.zs, mode=auto, vars={"content": "...", "exp_dir": "rig", "budget": "..."})
# 参数：content? exp_dir? planner? dispatcher? subplanner? budget? engineer? fetcher? acceptor? exp_root?
# planner（规划提纲、收尾）/ dispatcher（总调度，旗舰）/ subplanner（二级调度，平衡档）/ engineer / fetcher / acceptor：换卡用
# （默认 EXP_PLANNER / EXP_DISPATCHER / EXP_PLANNER / EXP_ENGINEER / EXP_FETCHER / ACCEPTOR）；exp_root：实验目录的上一层（绝对路径，测试用）。
# 提交运行前要已有：预登记冻结（PREREG.json，带 eval_scope.by_set）、实验目录下 jobs/<job>/job_spec.json（和调度给的 step.job_spec 一致）
# 和 jobs/<job>/requirements.lock（preflight 用）；取回的文件落在实验目录里（exprun_fetch dest={dir}）。
# 跑完把总表条目追加进 work/{exp_dir}/EXPERIMENTS.jsonl，报告写进 work/{exp_dir}/reports/。
用包 workflow
设 content = {content 或 读README和rt/README_R1.md，按里面写的下一步规划并做一轮实验}
设 exp_dir = {exp_dir 或 rig}
设 project = {exp_dir}
设 exp_root = {exp_root 或 /workspace/agent_mcp/workflow_demo/work}
设 dir = {exp_root}/{exp_dir}
设 planner = {planner 或 EXP_PLANNER}
设 dispatcher = {dispatcher 或 EXP_DISPATCHER}
设 subplanner = {subplanner 或 EXP_PLANNER}
设 engineer = {engineer 或 EXP_ENGINEER}
设 fetcher = {fetcher 或 EXP_FETCHER}
设 acceptor = {acceptor 或 ACCEPTOR}
设 budget = {budget 或 本机和免费额度优先；花钱的步骤每步先问人}
编排执行 exp_task_v5.wf
追加实验总表 work/{project}/EXPERIMENTS.jsonl ledger frozen holdouts report
打印 {workflow_trace}
