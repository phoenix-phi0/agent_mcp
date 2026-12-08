# 长任务固定流程命令工具 lt（提交推送、改前改后对比测试）：整项目流程。需求和验收目标用 vars 传。
# 参数：content? project? goal?
用包 workflow
设 content = {content 或 见启动参数}
设 stack = Python3标准库（运行时不用第三方包）+pytest，pytest写进requirements.txt；git相关测试在tmp_path里建真实git仓库和本地bare远端；命令行用subprocess测
设 goal = {goal 或 全部pytest通过}
设 project = {project 或 lt1}
设 test_cmd = .venv/bin/python -m pytest -q
设 budget = 9
设 roles = ENGINEER_LITE,ENGINEER,ENGINEER_SENIOR,TEST_ENGINEER
编排执行 project_workflow.wf
存约定 work/{project}/CONTRACT.json arch contract_notes 整项目流程
打印 {workflow_trace}
