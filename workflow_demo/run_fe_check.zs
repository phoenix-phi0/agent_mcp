# 前端检查流程（fe_check.wf）：找已有网站前端现在的问题，出一份带证据的问题清单，人确认后把 fd.task 交给改项目流程。
# 站点在 work/<project>：wt=开（默认）时流程先从 repo 开 git 工作树 work/<project>（只有提交过的文件，没有真实数据库和配置）；
# wt=关 时自己先把站点复制进 work/<project>。
# 检查用的东西都在 work/<project>/fe_check/（serve.sh、截图、scan.json、交互脚本），不改站点自己的文件。
# 机器巡检和交互复跑用装了 Playwright 的 python（/opt/kg_pw_venv）；可访问性扫描要 axe-core（data/tmp/fe_vendor，没装就跳过并说明）。
# 启动：workflow.start(workflow_demo, entry=run_fe_check.zs, mode=auto, vars={"content": "...", "project": "kg_v4_fe1"})
# 参数：content? project? wt? repo? viewports? wt_root? surveyor? inspector? interactor? qa?
用包 workflow
设 content = {content 或 kg_v4日语学习系统（工作树里的kg_v4目录，DSL项目，用仓库的gen命令起服务，学生端是/，教师端是/teacher）。数据和测试账号照tests/kg_v4/e2e_walk.py的build_workspace和start_server准备，不碰kg_v4/app.db。先检查学生端的问老师、做题、教材，教师端的学情、学生管理}
设 project = {project 或 kg_v4_fe1}
设 wt = {wt 或 开}
设 repo = {repo 或 /workspace/agent_mcp}
设 viewports = {viewports 或 390,768,1280}
设 wt_root = {wt_root 或 /workspace/agent_mcp/workflow_demo/work}
设 dir = {wt_root}/{project}
设 surveyor = {surveyor 或 FE_SURVEYOR}
设 inspector = {inspector 或 FE_INSPECTOR}
设 interactor = {interactor 或 FE_INTERACTOR}
设 qa = {qa 或 FE_QA}
编排执行 fe_check.wf
打印 {workflow_trace}
