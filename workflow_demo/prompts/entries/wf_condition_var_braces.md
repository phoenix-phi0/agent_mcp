{"id": "wf_condition_var_braces", "version": 1, "kind": "pitfall", "applies_to": {"paths": ["workflow_demo/*.wf", "workflow_demo/**/*.wf"], "keywords": ["如果", "条件", "开关", "分支"]}, "priority": 2, "status": "draft", "source": ["20261128-125933-code_accept.json#3 改代码"], "guards": ["silent_false", "acceptance_fail"]}
情况：在 .wf 的「如果」条件里引用入口传进来的变量（如开关 brief）。
做法：写成 `如果 {brief} == 开`，变量名带花括号；节点记录的结果才用裸名加点号，如 `bp.data.ready == 是`。改完加一个开关打开的测试，断言该分支的节点真的出现在步骤列表里。
为什么：裸名在条件里不展开，`brief == 开` 恒为假，分支永远不走也不报错，只看 .wf 文本发现不了。
