# 测试流程（testing_workflow.wf）：给没有测试的老站补特征测试，跑完写接口约定 CONTRACT.json，之后就能交给改项目流程、重构流程。
# 先把站点代码放进 work/<project>（建议复制一份，原件留着对照）；数据库给建表脚本，不要放真实数据。
# 测试只对本机起的副本跑，不访问线上：只测自己有权限、有委托的站。
# 测试目录固定是 tests_char（卡里放行的命令是 ./tests_char/serve.sh 和 ./tests_char/run.sh，换目录要同时改 SITE_TESTER / SITE_SURVEYOR / SITE_QA 的 allowed_tools）。
# 想先看测试范围再往下走：confirm_after=["测试范围","范围修改"]。
# 参数：content? project?
用包 workflow
设 content = {content 或 PHP写的小型公司网站：公司介绍、新闻列表和详情、问合せ表单（入力→確認→完了，发邮件给管理员）、管理员登录后台增删改新闻}
设 project = {project 或 legacy_site1}
设 goal = 只在tests_char目录里加测试和测试用的脚本、配置、假数据；不改站点的代码、页面、配置和数据库结构；测试只对本机起的副本跑，不访问线上和外部网站；测试数据用假数据，不放真实的个人信息、密码和密钥；不要部署脚本
设 test_dir = tests_char
设 test_cmd = ./tests_char/run.sh
设 serve_cmd = ./tests_char/serve.sh
设 contract = 读约定 work/{project}/CONTRACT.json
编排执行 testing_workflow.wf
# 测试命令和起停方式记进约定，改项目流程、重构流程从这里读
设 arch.test_cmd = {test_cmd}
设 arch.serve = {serve_cmd}
存约定 work/{project}/CONTRACT.json arch contract.contract_notes 测试流程
打印 {workflow_trace}
