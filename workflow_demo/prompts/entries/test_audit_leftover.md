{"id": "test_audit_leftover", "version": 1, "kind": "pitfall", "applies_to": {"paths": ["tools/cmd_table.json", "tools/cmd.py", "scripts/cmd/**", "tests/tools/test_cmd*.py"], "keywords": ["命令表", "cmd_table", "cmd.run"]}, "priority": 1, "status": "draft", "source": ["20261128-125933-code_accept.json#3 改代码", "20261128-125933-code_accept.json#5 范围返工", "20261128-125933-code_accept.json#10 验收", "20261128-182921-code_accept.json#10 返工"], "guards": ["scope_outside"]}
情况：跑过会调用命令表的测试后，工作树里会多出未跟踪的 data/tmp/cmd/audit.jsonl，查改动范围时算作清单外文件，直接打回范围返工。
做法：交之前在工作树里跑 `git status --short --untracked-files=all`，只应剩允许清单里的文件；多出的 data/tmp/cmd/ 等测试产物删掉。自己新写的测试把环境变量 CMD_HOME 指到临时目录，结束后恢复。
为什么：范围检查不分是不是你有意改的；只在 open_issues 里写「提交时别带上」没用，照样返工一轮。
