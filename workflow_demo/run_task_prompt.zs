# 任务书机器人 build_task_prompt 的独立项目（整项目流程 project_workflow.wf）：在 work/{project} 从空目录做起，
# 做完写 CONTRACT.json；之后再用一次改代码验收（code_accept.wf）把它接进 agent_mcp（复制到 scripts/cmd/、登记命令表）。
# 需求（两次架构会议的结论）在启动时用 vars 的 content 传。
# 启动：workflow.start(workflow_demo, entry=run_task_prompt.zs, mode=auto, vars={"content": "...", "project": "task_prompt1"})
# 参数：content? project?
用包 workflow
设 content = {content 或 见启动参数}
设 stack = Python3标准库（ast、json、pathlib、re、argparse、fnmatch、unicodedata），不用第三方包；测试用pytest；代码放在task_prompt/包里，命令行入口task_prompt/__main__.py，结果在stdout最后一行输出JSON
设 goal = 只读：不写任何文件、不联网、不调模型；同样输入输出逐字节相同；不依赖agent_mcp的任何模块，将来整体复制进agent_mcp的scripts/cmd/；不要部署脚本
设 project = {project 或 task_prompt1}
设 test_cmd = .venv/bin/python -m pytest -q
设 budget = 9
设 roles = ENGINEER_LITE,ENGINEER_MUSE,ENGINEER_SENIOR,TEST_ENGINEER
编排执行 project_workflow.wf
存约定 work/{project}/CONTRACT.json arch contract_notes 整项目流程
打印 {workflow_trace}
