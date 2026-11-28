{"id": "write_after_all_checks", "version": 1, "kind": "practice", "applies_to": {"paths": ["tools/**", "scripts/**"], "keywords": ["写回", "写文件", "出错时文件不变", "合并", "保存"]}, "priority": 2, "status": "draft", "source": ["20261128-165711-code_accept.json#8 验收", "20261128-165711-code_accept.json#15 验收"], "guards": ["partial_write", "acceptance_fail"]}
情况：改会写回文件的函数，需求要求「出错时文件不变」。
做法：把所有可能报错的步骤（校验、类型检查、拼摘要字符串）都排在写文件之前，写文件是函数里最后一个会失败的动作；写时先写同目录临时文件，再用 os.replace 换上去。测试里造一个会报错的输入，断言报错后目标文件的字节和之前完全一样。
为什么：h2 里先是直接写回，后来改成原子写，但拼摘要放在写回之后，摘要一报错文件已经变了，同一条验收连挂两轮，返工用尽。
