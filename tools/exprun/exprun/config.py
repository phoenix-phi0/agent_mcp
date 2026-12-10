"""全项目固定常量。

写在代码里，不从环境变量、命令表参数或配置文件覆盖。
"""

import pathlib

# 单次批准金额的硬上限（元）。暂定，待人定。
HARD_CAP_CNY: int = 1000

# 单次花费默认上限（元）。人定 2026-12-10：单次花费默认上限；人在确认时可显式写
# cost_cap_cny 覆盖，仍不得超过 HARD_CAP_CNY。
DEFAULT_COST_CAP_CNY: int = 10

# 默认状态目录（项目根目录下 .exprun_state）。
DEFAULT_STATE_DIR: pathlib.Path = pathlib.Path(__file__).resolve().parent.parent / ".exprun_state"

# 同步命令的 fetch 分段秒数。
FETCH_SEGMENT_SECONDS: int = 90

# 同步命令超时上限（秒）。
SYNC_TIMEOUT_MAX: int = 170

# 文件锁等待上限（秒）。
LOCK_TIMEOUT_SECONDS: float = 10.0

# ---------------------------------------------------------------------------
# 费用兜底（会议 20261210-100858 决议第三节「花钱确认 / 费用兜底」）
# ---------------------------------------------------------------------------

# Colab 计算单元（CU）折合人民币单价（元/CU）。来源：人定 2026-12-10。
CNY_PER_CU: float = 0.7

# Colab 各 GPU 每小时消耗的 CU。只写实测过的型号，其他 GPU 不给默认值
# （须在 job_spec.resources.price_cny_per_hour 显式给价，否则 PRICE_UNKNOWN 拒绝）。
# L4 = 3.2：本项目实测 R1 种子 0 共 18.70 CU / 6.04 h ≈ 3.10，
# 种子 29 约 15.77 CU / 5.64 h ≈ 2.80，取偏高值 3.2（人定 2026-12-10）。
COLAB_CU_PER_HOUR: dict[str, float] = {"L4": 3.2}

# 不付费的平台（元/小时按 0，不受费用限制，只受 job_spec.max_hours 限制）。
# kaggle：免费 GPU 配额（决议：Kaggle 按 0 元）；stub：本地假平台。
FREE_PLATFORMS: frozenset[str] = frozenset({"kaggle", "stub"})

# 提交时按剩余预算算出的可跑时长低于此下限（秒）就拒绝提交（COST_LIMIT_EXCEEDED）。
MIN_RUN_SECONDS: int = 600

# ---------------------------------------------------------------------------
# Colab 真实适配器调用的本项目现有工具（只调用，不修改）
# ---------------------------------------------------------------------------

# rig 目录：colab_tool.py 所在目录，也是调工具时的工作目录。
COLAB_RIG_DIR: pathlib.Path = pathlib.Path("/workspace/agent_mcp/workflow_demo/work/rig")
# 长任务包装：环境变量 COLAB_MAX_HOURS 控制本地轮询上限，到点取回结果并 stop 会话。
COLAB_TOOL_PATH: pathlib.Path = COLAB_RIG_DIR / "rt" / "colab_tool_long.py"
# 工具的任务目录（colab_tool.py 的 JOBS）：<任务号>/{spec.json,progress.log,DONE,run.log,out_*}。
COLAB_OUT_DIR: pathlib.Path = COLAB_RIG_DIR / "colab_out"
# 调工具用的解释器（工具起后台子进程时也写死用 python3）。
COLAB_PYTHON: str = "python3"
# 工具按 colab_out 下全部历史任务目录计数（STU_MAX_JOBS，工具默认 3）；沿用以前的提交写法 40。
COLAB_STU_MAX_JOBS: int = 40
# 会话开销预留（秒）：工具在 L4 会话开好、上传、启动之后才开始计 COLAB_MAX_HOURS，
# 到点后还要取回日志与结果再 stop；这些时间同样计费，先从 max_seconds 里扣掉。
COLAB_OVERHEAD_SECONDS: int = 300
# 调工具 submit 子命令的本地超时（秒）；submit 只起后台进程、马上返回。
COLAB_TOOL_TIMEOUT_SECONDS: int = 60
# 工具单个上传文件上限（字节），与 colab_tool.py 的 5MB 检查一致。
COLAB_MAX_UPLOAD_BYTES: int = 5_000_000
