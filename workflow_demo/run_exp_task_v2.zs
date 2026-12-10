# 实验任务流程 v2（exp_task_v2.wf）的入口：和 run_exp_task.zs 一样，参数也一样；少停几次：
# 监控取回不停、花钱确认的结果给工程师看、交人之前先由 ACCEPTOR_SENIOR 高档裁决、人判需修改就返工而不是收尾。
# 启动：workflow.start(workflow_demo, entry=run_exp_task_v2.zs, mode=auto, vars={"content": "...", "exp_dir": "rig", "budget": "..."})
# 参数：content? exp_dir? planner? budget? engineer? fetcher? acceptor? exp_root?
# planner / engineer / fetcher / acceptor：换卡用（默认 EXP_PLANNER / EXP_ENGINEER / EXP_FETCHER / ACCEPTOR）；exp_root：实验目录的上一层（绝对路径，测试用），默认就是 workflow_demo/work。
# 跑完把总表条目追加进 work/{exp_dir}/EXPERIMENTS.jsonl，报告写进 work/{exp_dir}/reports/。
用包 workflow
设 content = {content 或 读README和rt/README_R1.md，按里面写的下一步规划并做一轮实验}
设 exp_dir = {exp_dir 或 rig}
设 project = {exp_dir}
设 exp_root = {exp_root 或 /workspace/agent_mcp/workflow_demo/work}
设 dir = {exp_root}/{exp_dir}
设 planner = {planner 或 EXP_PLANNER}
设 engineer = {engineer 或 EXP_ENGINEER}
设 fetcher = {fetcher 或 EXP_FETCHER}
设 acceptor = {acceptor 或 ACCEPTOR}
设 budget = {budget 或 本机和免费额度优先；花钱的步骤每步先问人}
编排执行 exp_task_v2.wf
追加实验总表 work/{project}/EXPERIMENTS.jsonl ledger frozen holdouts report
打印 {workflow_trace}
