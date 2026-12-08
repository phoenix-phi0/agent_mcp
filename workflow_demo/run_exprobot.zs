# 整项目流程（project_workflow.wf）：从空目录做一个不接语言模型的「实验机器人」exprobot。
# 用途：登记对比实验、后台启动、查状态、等待、取消、读结果、和上一次运行对比。代替「借批量任务里的模型去执行一条启动命令」。
# 每次换一个空的 project 目录。设 x = 值 的值里不能有空格。
# 启动：workflow.start(workflow_demo, entry=run_exprobot.zs, mode=auto, roles={"QA_ENGINEER": "QA_GPT"}, confirm_after=["架构设计","架构修改"])
# 参数：content? project?
用包 workflow
设 content = {content 或 做一个不接任何语言模型的命令行工具兼Python库exprobot，用来管理对比实验的运行。功能：①登记实验：一个实验由名字、要执行的命令（参数列表，不经shell）、工作目录、结果文件路径、可选的超时秒数组成，登记信息存成数据目录里的JSON；②启动：后台分离运行（新会话），立刻返回运行号，标准输出和标准错误写进这次运行自己的日志文件，记录开始时间和进程号，同一个实验同一时刻只允许一个在跑；③状态和等待：查看某次运行的状态（running、ok、failed、timeout、cancelled五种）、退出码、耗时，等待命令最多阻塞指定秒数后返回当时的状态；④取消：杀掉整个进程组并把状态记成cancelled；⑤结果：读取结果文件（JSON，可以是两层：分组名到指标名到数值，也可以只有一层指标名到数值）以及日志末尾若干行；⑥对比：把某次运行的指标与同一实验的上一次成功运行（或指定的另一次运行）逐项对比，输出一张表：分组、指标、旧值、新值、差值、变化百分比，只在一边出现的指标要标出来；⑦列表：列出所有实验和各自最近几次运行。每个命令既有给人看的确定性文本输出，也能用一个开关输出JSON}
设 stack = Python3，只用标准库；测试用pytest（写进requirements.txt）；命令行入口是python加-m加exprobot
设 goal = 数据目录由环境变量EXPROBOT_HOME指定，有默认值；实验的命令一律按参数列表执行，不拼shell字符串；实验名和运行号做格式校验，任何路径都不能逃出数据目录或登记的工作目录；超时由后台的监视进程负责，到时杀掉整个进程组并记成timeout；监视进程异常退出、没留下结果的运行，查状态时要能识别出来并记成failed，不能永远显示running；同样的输入给出同样的输出（文本里不带随机顺序）；测试在临时目录里用解释器自带的短命令当实验，不联网、不依赖本机其他项目，整套测试30秒内跑完；不要部署脚本
设 project = {project 或 exprobot1}
设 test_cmd = .venv/bin/python -m pytest -q
设 budget = 9
设 roles = ENGINEER_GPT_LITE,ENGINEER_GPT,ENGINEER_LITE,ENGINEER,TEST_ENGINEER
编排执行 project_workflow.wf
打印 {workflow_trace}
