"""全项目固定常量。

写在代码里，不从环境变量、命令表参数或配置文件覆盖。
"""

import pathlib

# 单次批准金额的硬上限（元）。暂定，待人定。
HARD_CAP_CNY: int = 1000

# 默认状态目录（项目根目录下 .exprun_state）。
DEFAULT_STATE_DIR: pathlib.Path = pathlib.Path(__file__).resolve().parent.parent / ".exprun_state"

# 同步命令的 fetch 分段秒数。
FETCH_SEGMENT_SECONDS: int = 90

# 同步命令超时上限（秒）。
SYNC_TIMEOUT_MAX: int = 170

# 文件锁等待上限（秒）。
LOCK_TIMEOUT_SECONDS: float = 10.0
