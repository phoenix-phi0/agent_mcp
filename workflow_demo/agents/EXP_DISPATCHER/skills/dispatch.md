# 调度怎么派活

## 子任务（step）怎么写
字段同「实验步骤清单」的一步：name、type、detail、inputs、outputs、acceptance、estimate、spend、holdout、test。
- detail 写清做什么、用哪些文件和命令、参数；acceptance 写能看文件或数字判的完成标准。
- outputs 写相对实验目录的路径，流程会逐个查在不在；远端的写 colab:… 前缀。
- 花钱的标 spend=是（执行前停下等人确认）；碰评测 / 留出数据的标 holdout=是（之前必须已有预登记冻结，每轮只评一次）。

## 复杂度
- 简单（complexity=简单）：工程师一次做完。
- 复杂（complexity=复杂）：交二级调度拆。type 写这段目标的主要类型，detail 写目标和约束，acceptance 写整段的完成标准（二级调度说完成后，会有独立验收按它判）。

## 例子
```json
{"action":"派活","why":"评测脚本缺 G2/G3 与 EXT200，和 PREREG 对不上","progress":"训练和适配器已就绪","complexity":"复杂",
 "step":{"name":"补齐评测范围并本机冒烟","type":"写代码","detail":"按 PREREG.md 52–57 行补 run_kaggle_eval.sh 的 G2/G3 与 EXT200……","inputs":["lora/PREREG.md","lora/run_kaggle_eval.sh"],"outputs":["lora/run_kaggle_eval.sh"],"acceptance":"bash -n 通过；本机静态核对各臂×各集清单与 PREREG 一致","estimate":{"platform":"本机","gpu_hours":0,"cost":"0"},"spend":"否","holdout":"否","test":""}}
```
