# 改代码验收流程（code_accept.wf）：在 agent_mcp 的 git 工作树 workflow_demo/work/<wt> 里改代码，验收过了放进暂存区，停下等人提交。
# 工作树只有提交过的文件（config.json 这类被忽略的配置不在里面）；分支是 wf/<wt>，人提交后再合并回主分支。
# allow 是允许改的文件（JSON 列表，可以写 tools/*.py 这样的通配）；test 是 tests/ 下的一个测试；checklist 是验收清单。
# 启动：workflow.start(workflow_demo, entry=run_code_accept.zs, mode=auto, vars={"task": "...", "allow": "[\"tools/x.py\"]", "test": "tests/tools/test_x.py", "checklist": "...", "wt": "agent_mcp_x"})
# 参数：task? repo? allow? test? checklist? wt? wt_root? engineer? acceptor? brief? lessons?
# brief：开 / 关，默认 开；开 = 改代码前先跑 build_task_prompt 生成任务书，指令成功且 ready 为真时附给工程师。要原版改代码（不附任务书）就传 brief=关。
#   指令参数会被命令表拒掉的（task 超过 60000 字、allow 超过 3900 字——传给命令时 JSON 列表逗号后会多一个空格，上限 4000——或含 NUL）在这里先把 brief 降成 关，直接走原版改代码：
#   引擎里命令被拒算节点出错、流程停在生成任务书那一步，.wf 里接不住，所以要在进流程之前判。
用包 workflow
用包 text
设 task = {task 或 在tests/tools/test_wf_cost.py末尾补一条检查：tools/wf_plan.py的cost_summary在预算为0时status是超出}
设 repo = {repo 或 /workspace/agent_mcp}
设 allow = {allow 或 ["tests/tools/test_wf_cost.py"]}
设 test = {test 或 tests/tools/test_wf_cost.py}
设 checklist = {checklist 或 1新检查覆盖预算为0；2断言status等于超出；3没有改cost_summary本身；4原有的检查一条没少}
设 wt = {wt 或 agent_mcp_wf}
设 wt_root = {wt_root 或 /workspace/agent_mcp/workflow_demo/work}
设 wt_path = {wt_root}/{wt}
设 project = {wt}
设 engineer = {engineer 或 REPO_ENGINEER}
设 acceptor = {acceptor 或 ACCEPTOR}
设 brief = {brief 或 开}
如果 {brief} == 开
    设 brief_bad_task = 匹配 {task} (?s)^.{60001}|\x00
    设 brief_bad_allow = 匹配 {allow} (?s)^.{3901}|\x00
    如果 {brief_bad_task.matched} == 是 或 {brief_bad_allow.matched} == 是
        设 brief = 关
    结束
结束
# lessons：off / active / all，默认 active（只带经验库里生效的条目）；brief=开 时传给 build_task_prompt；all 连草稿也带（实验用）。
# 别的值命令表会拒（引擎里算节点出错），这里先降成 off
设 lessons_in = {lessons 或 active}
设 lessons = off
设 lessons_ok = 匹配 {lessons_in} ^(off|active|all)$
如果 {lessons_ok.matched} == 是
    设 lessons = {lessons_in}
结束
设 brief_br = ["\n\n", "\n"]
编排执行 code_accept.wf
打印 {workflow_trace}
