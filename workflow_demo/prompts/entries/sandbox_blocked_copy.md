{"id": "sandbox_blocked_copy", "version": 1, "kind": "pitfall", "applies_to": {"paths": [], "keywords": ["复制", "原样", "拷贝", "迁入", "逐字节"]}, "priority": 3, "status": "draft", "source": ["20261128-085511-code_accept.json#3 改代码", "20261128-085511-code_accept.json#11 人判验收"], "guards": ["sandbox_block", "unverified_copy"]}
情况：任务要把工作树外的一批文件原样复制进来，但 cp、python 读工作树外路径都被沙箱拦住要审批。
做法：不要用 Read 加 Write 一个个手抄大文件。先把不依赖复制的部分做完，然后在 need_architect 写清：源目录、目标目录、要排除什么（.venv、缓存、运行产物）、复制后要跑哪条验证命令，请有权限的人或流程来做。
为什么：手抄几十个文件、上万行没法逐字核对，也没法跑测试证明一致。那次这样上报后，人直接做了复制并核对，返工只剩两处小改。
