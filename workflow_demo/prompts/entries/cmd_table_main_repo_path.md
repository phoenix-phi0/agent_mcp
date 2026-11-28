{"id": "cmd_table_main_repo_path", "version": 1, "kind": "pitfall", "applies_to": {"paths": ["tools/cmd_table.json", "scripts/cmd/**", "tests/tools/test_cmd.py"], "keywords": ["命令表", "cmd.run_as", "指令"]}, "priority": 2, "status": "draft", "source": ["20261128-085511-code_accept.json#3 改代码", "20261128-085511-code_accept.json#11 人判验收", "20261128-085511-code_accept.json#12 返工"], "guards": ["hidden_dependency", "test_wrong_target"]}
情况：tools/cmd_table.json 里各命令的步骤和 cwd 写死主仓库路径 /workspace/agent_mcp。在工作树里经命令表（cmd.run_as）跑测试，执行的是主仓库的代码，不是你刚改的。
做法：命令表里的路径照旧写主仓库路径。测试里读真实命令表，把步骤和 cwd 中的 /workspace/agent_mcp 换成由 `__file__` 推出的仓库根，写到临时表文件，用环境变量 CMD_TABLE 指过去再调用。
为什么：不这样做，新命令在合并前跑不起来；用真实表的旧用例在工作树里失败也多半是这个原因，写进 open_issues，别当成自己改坏的去修。
