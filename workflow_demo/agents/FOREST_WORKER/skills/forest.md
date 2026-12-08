# 决策森林：写法、指标、工具

## 森林写法（JSON）
`{"trees": [树, 树, ...]}`，每棵树是一个决策列表：
`[["条件1", "叶子名1"], ["条件2", "叶子名2"], ..., ["else", "叶子名N"]]`
- 对每个 token 按顺序找第一个满足的条件，落进对应叶子；最后一条必须是 "else"。
- 条件是布尔表达式，只能用特征名、`&` `|` `!` 和括号，例如 `cur.pos=名词 & p1.pos=动词`、`!(cur.cls=punct | cur.cls=space)`。
- 最多 40 棵树，每棵最多 16 条。
- 树之间是相加关系（像 boosting）：所有树落进的叶子向量相加去逼近目标；每棵树捕捉一种规律，后面的树修正前面没覆盖的情况。
- 例子：`{"trees": [[["cur.cls=punct", "标点"], ["cur.pos=名词 & p1.pos=动词", "宾语名词"], ["else", "其他"]], [["p1.cls=newline", "行首"], ["else", "非行首"]]]}`

## 特征
cur = 当前 token，p1/p2/p3 = 往左第 1/2/3 个 token。每个位置有：词性 pos（14 类）、字符类别 cls（cjk/digit/latin/punct/space/newline/empty/other）；cur 还有 wstart（词首）、prompt（在提示里）、inquote（引号内）、sent=0..6（句中位置）、wlen=0..4（词长）。准确名字用 `python forest_tool.py features` 看。

## 指标
- 覆盖 = 用森林输出给每个专家挑 192 个候选神经元，里面包含真实最重要 128 个的比例，8 层平均。越高越好。
- 对照（验证集平均）：常数 0.4571（下限）、GBDT 0.4657、按 token 查表 0.4663、PCA16 上限约 0.488。
- 前一版 Haiku 单独迭代 26 轮最好到 0.4631（82 个叶子）。目标是超过它，最好超过查表。
- 词性分析的线索：词性信息主要在前几层（1、4）和后几层（38）；有选择性的神经元多数对应具体字词（如数学变量 x/y、列表编号里的点、"和/与/并"、"对/用/以"这类介词），说明特征组合要往具体字类和局部上下文上靠。

## 工具 forest_tool.py
- `python forest_tool.py best`：当前最好森林和各层分数（和常数、查表、GBDT、PCA16 对照）。
- `python forest_tool.py features`：特征名。
- `python forest_tool.py eval <文件>`：拟合叶子、在验证集评测，约 30～60 秒；高 0.0001 以上自动保存为新的最好（写手合并时用）。
- `python forest_tool.py try <文件>`：同样评测，但不改最好森林（执行者试候选时用，几个人同时试不会互相覆盖）。
- `python forest_tool.py ablate [文件]`：消融，后台逐棵去掉一棵树评测（默认最好森林），马上返回编号；`python forest_tool.py ablate_result <编号>` 看每棵树的贡献表（没跑完会等最多 90 秒报进度，可重复调用）。19 棵树大约 5～10 分钟。要知道哪棵树没用、能删，用它，不要手工逐棵删再评。
- 能用的命令只有 `python forest_tool.py ...` 和 ls；写脚本、`python3 -c`、管道和复合命令都会被拒绝。候选森林用 Write 工具直接写 JSON。
- 注意：特征里没有 token 本身，写不出"当前字是「对」"这种条件，只能用词性、字类、词长、位置的组合。
- `python forest_tool.py resid all 60`：最好森林残差最大的验证集例子（左边上下文 → [当前 token] + 特征），同时写进 resid/resid_all.txt，给探针读。
- 评测总次数有上限（整个流程 120 次），一轮 4～8 次就够。
