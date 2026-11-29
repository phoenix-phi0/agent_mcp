{"id": "ambiguity_to_need_architect", "version": 1, "kind": "practice", "applies_to": {"paths": [], "keywords": ["之前做", "至少留", "至少保留", "先后顺序", "优先于"]}, "priority": 1, "status": "active", "source": ["20261128-171111-code_accept.json#4 改代码", "20261128-171111-code_accept.json#23 验收", "20261128-203939-code_accept.json#4 改代码", "20261128-203939-code_accept.json#9 验收", "20261128-203956-code_accept.json#8 验收", "20261128-085511-code_accept.json#17 验收"], "guards": ["ambiguity"]}
情况：需求里两条规则在某个输入下互相打架（如「条数上限」和「至少留一组」），或一句话有两种读法。
做法：不要自己悄悄挑一种。第一次交就在 need_architect 里写：哪两条冲突、一个最小的具体输入、两种读法各得什么结果、你暂时按哪种实现。测试只断言没有争议的部分。
为什么：h3 第一轮工程师没提，验收按另一种读法连打三次，返工用尽；第二轮同一任务在 need_architect 里问了，验收直接判「需裁决」交给人，没有烧返工。
