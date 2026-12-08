# sc_tool.py 速查

| 命令 | 作用 |
|---|---|
| `python sc_tool.py experts` | 可用专家和样本数 |
| `python sc_tool.py groups <专家> [条数]` | 高频 token 组：占比、能量占比、常数/线性d16/固定64/固定128 神经元的组内误差、训练条数 |
| `python sc_tool.py inspect <专家> <token>` | 一个 token 的上下文例子，按前一个字细分后的常数误差 |
| `python sc_tool.py eval <规则.json>` | 拟合 + 验证集评测；在预算内且更省 → 存为新最好 |
| `python sc_tool.py try <规则.json>` | 只评测，不改最好 |
| `python sc_tool.py best` | 每个专家的最好规则和成绩 |

评测输出里每条规则有：命中占比、能量占比、组内误差、对整体误差贡献、c。
整体误差 = 各规则贡献之和；平均计算量 = Σ(命中占比×c) + 走完整专家的占比 + 路由开销。

规则格式、条件和简便运算的种类见 RULES.md。
