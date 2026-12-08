# 开一场会：议题、背景、参会名单和主持人都在启动时传（查看器的会议页、流程 MCP 的 start 用 vars 传）。
# 参数：topic attendees background=无 moderator=MODERATOR repo? repo_timeout?
# attendees 是逗号分隔的卡名，按发言顺序；人参会写 HUMAN。moderator 写 HUMAN 就是人来判断和拍板。
# repo（可选）：让参会的 AI 只读看代码的目录，相对 workflow_demo 或绝对路径，要在 agent_mcp 仓库下面（不许 ~、/、家目录、
#   含凭据的目录）。传了以后发言、追问、主持判断、结论都在这个目录里只读地读文件、搜代码、跑只读命令
#   （ls、cat、head、tail、wc、grep、rg、git status/diff/log/show），任务里多一句「引用代码时写 文件:行」；
#   cli:claude / cli:codex / cli:agy 的卡支持，别的模型照旧纯问答。跑完比对目录，被改了这一步报错。不传和原来完全一样。
# repo_timeout（可选）：传了 repo 时每次发言的超时秒数（60–3600），默认 600，也可用环境变量 DSL_MEETING_REPO_TIMEOUT。
用包 workflow
如果 {repo 或} 不为空
    设 meeting_repo = {repo}
结束
如果 {repo_timeout 或} 不为空
    设 meeting_repo_timeout = {repo_timeout}
结束
编排执行 meeting_workflow.wf
打印 {decision}
