# 交一步的结果（格式 exp_step）

- status：完成 / 部分完成 / 无法完成 / 等待中（只有提交运行可以交等待中）。
- outputs：[{path, note}]，path 相对实验目录；清单里这一步声明的 outputs 都要真的在，流程会逐个查。
- logs：运行记录路径（本机输出、run.log、平台日志）。
- platform、job_ids、cost_actual：远端运行的步骤必写。
- metrics：这一步得到的数字，键是指标名，值照抄结果文件。
- 判线步的 decision：
```
{"formula": "acc_new - acc_base", "inputs": {"acc_new": 0.734, "acc_base": 0.701}, "value": 0.033, "verdict": "过线"}
```
  formula 和 PREREG.json 的一字不差；value 按公式算；verdict：value pass_if threshold 成立是过线，否则不过线。

## PREREG.json 的写法
```
{"hypothesis": "…", "metric": "…", "formula": "acc_new - acc_base", "threshold": 0.02, "pass_if": ">=",
 "splits": "…", "holdout": "…"}
```
formula 只用数字、变量、+ - * / **、括号和 abs / min / max / sqrt / log / exp。

## exprun 任务
- 要查 exprun 任务的状态、账本、上传清单，用 cmd_run 调 exprun_status / exprun_watch / exprun_ledger / exprun_manifest_verify；不要自己读写 data/tmp/exprun_state。
- 提交、确认、重试这类花钱的操作只有流程能做，cmd_run 调了也会被拒。
