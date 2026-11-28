{"id": "return_shape_whole_dict_compare", "version": 1, "kind": "pitfall", "applies_to": {"paths": ["tools/**", "scripts/**", "verbs/**"], "keywords": ["返回值", "字段", "多一个", "新增键"]}, "priority": 1, "status": "draft", "source": ["20261128-174011-code_accept.json#4 改代码", "20261128-174011-code_accept.json#9 验收", "20261128-174011-code_accept.json#18 返工", "20261128-174011-code_accept.json#20 范围返工", "20261128-174027-code_accept.json#3 改代码"], "guards": ["hidden_dependency", "scope_outside"]}
情况：给函数返回的字典加键或改结构时，别的测试可能拿整个字典做 == 比较（如 tests/tools/test_wf_confirm.py 对 cost_summary），一加键就挂。
做法：动手前在工作树里搜 `grep -rn "函数名(" tests/ tools/`，找出比较整个返回值的断言。那个测试在允许清单里就同步改期望；不在就不改，在 need_architect 写明文件、行号和要补的内容。验收意见里写「取得授权后再改」不算授权。
为什么：这类失败算「测试新挂」，验收必不过；照验收意见去改清单外的文件又会被范围返工打回，三次返工就这样用完。
