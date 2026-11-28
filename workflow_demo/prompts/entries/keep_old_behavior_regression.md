{"id": "keep_old_behavior_regression", "version": 1, "kind": "practice", "applies_to": {"paths": ["tools/**", "scripts/**"], "keywords": ["行为不变", "与原来一致", "与改动前一致", "旧"]}, "priority": 2, "status": "draft", "source": ["20261128-165711-code_accept.json#22 验收", "20261128-203921-code_accept.json#8 验收", "20261128-172555-code_accept.json#23 验收"], "guards": ["regression", "acceptance_fail"]}
情况：需求有「原有行为不变」一类的条目，你在加新功能或按返工意见补一个边界时，顺手改了旧路径（多加一道检查、换了调用参数、调了检查顺序）。
做法：新逻辑只放在新输入才会走到的分支里，旧输入走原来的代码。新测试里至少放一条「不带新写法的旧输入」用例，断言结果和报错与改动前一样；每次返工改完，把这条和全部已有用例一起重跑。
为什么：三次运行里都是前一轮的问题修好了，下一轮验收改挂「旧行为不变」，其中两次因此把返工次数用完。
