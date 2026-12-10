# 取回与核对

## 典型做法
```
# 训练日志只在 Drive 上
/workspace/colab_cli/rclone --config /workspace/colab_cli/rclone.conf lsf gdrive:colab_cache/lora/LD_all_s29/
mkdir -p lora/results/train/seed29_LD
/workspace/colab_cli/rclone --config /workspace/colab_cli/rclone.conf copy gdrive:colab_cache/lora/LD_all_s29/train_log.json lora/results/train/seed29_LD/
sha256sum lora/results/train/seed29_LD/train_log.json
```
然后 Read 这个 JSON，照抄 status、步数、首末 loss、有没有 NaN、断言条数和是否全过。

## 平台任务
```
python3 lora/colab_tool_lora.py wait j1209_210101 9     # 没结束就交「等待中」
python3 probe/kaggle_tool.py status <任务号>
```

## exprun 任务
- 要查 exprun 任务的状态、账本、上传清单，用 cmd_run 调 exprun_status / exprun_watch / exprun_ledger / exprun_manifest_verify；不要自己读写 data/tmp/exprun_state。
- 提交、确认、重试这类花钱的操作只有流程能做，cmd_run 调了也会被拒。

## 交结果（exp_step）
- summary：取回了什么、核对结果（哈希是否一致、步数、NaN、断言），没取到的原因。
- outputs：每个取回文件一条（path + note）。
- metrics：数字照抄（steps、loss、sha256 前 16 位一致与否等）。
- open_issues：取不到、对不上的都写这里。
