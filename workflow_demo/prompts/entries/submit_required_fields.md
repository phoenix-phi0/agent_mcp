{"id": "submit_required_fields", "version": 1, "kind": "pitfall", "applies_to": {"paths": [], "keywords": []}, "priority": 1, "status": "active", "source": ["20261127-195416-project_workflow.json#81 任务实现", "20261127-195416-project_workflow.json#87 集成验收"], "guards": ["format_error"]}
情况：交结果时格式校验不过，报「'changes' is a required property」或「Additional properties are not allowed」。连错 3 次这一步直接报错，要人换卡重跑。
做法：交之前对着【怎么交】列的字段逐个核对：必填字段一个不少（实现记录的 changes 最容易漏，没改文件也要带这个字段），不加格式里没有的字段，单条检查项的 item、result 不要放到最外层。校验退回时照列出的问题逐条改，再交同一个 JSON 对象。
为什么：那两次都是活干完了，只因为最后交了一段说明文字或字段放错层级，整步作废。
