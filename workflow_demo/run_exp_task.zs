# 实验任务流程（exp_task_workflow.wf）的入口：先规划这一轮的步骤清单（停下让人看），再逐项执行，最后写实验总表和报告。
# （「Fable 设计、sonnet 在 Colab 上跑、Fable 评审」的 Colab 实验流程是另一个：experiment_workflow.wf，入口 run_experiment.zs）
# 开会用 meeting_workflow.wf；会开完在会议室点「交给流程」选这个入口，结论会填进 content。
# exp_dir 是 work/ 下已有的实验目录（如 rig），实验在里面做；这里故意不叫 project：会议室「交给流程」会把 project 默认填成「原名_时间戳」的新目录。
# 启动：workflow.start(workflow_demo, entry=run_exp_task.zs, mode=auto, vars={"content": "...", "exp_dir": "rig", "budget": "..."})
# 参数：content? exp_dir? planner? budget? engineer? fetcher? acceptor? exp_root?
# planner / engineer / fetcher / acceptor：换卡用（默认 EXP_PLANNER / EXP_ENGINEER / EXP_FETCHER / ACCEPTOR）；fetcher 只做「监控取回」；exp_root：实验目录的上一层（绝对路径，测试用），默认就是 workflow_demo/work。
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
编排执行 exp_task_workflow.wf
追加实验总表 work/{project}/EXPERIMENTS.jsonl ledger frozen holdouts report
打印 {workflow_trace}
