"""平台适配：按名字取适配器。

'stub' 的实现在 exprun.platforms.stub（第2项），这里延迟导入，
在该模块存在之前调用 get_platform('stub') 会因导入失败而报错。
"""

from __future__ import annotations

import pathlib

from exprun.errors import ExprunError
from exprun.platforms.autodl import AutoDLPlatform
from exprun.platforms.base import Platform
from exprun.platforms.colab import ColabPlatform
from exprun.platforms.kaggle import KagglePlatform

__all__ = ["Platform", "get_platform"]

_PLACEHOLDERS: dict[str, type[Platform]] = {
    "autodl": AutoDLPlatform,
    "colab": ColabPlatform,
    "kaggle": KagglePlatform,
}


def get_platform(name: str, state_dir: pathlib.Path) -> Platform:
    """按平台名返回适配器实例。未知名字抛 PLATFORM_UNSUPPORTED。"""
    if name == "stub":
        from exprun.platforms.stub import StubPlatform

        return StubPlatform(state_dir)
    cls = _PLACEHOLDERS.get(name)
    if cls is None:
        raise ExprunError("PLATFORM_UNSUPPORTED", detail={"platform": name})
    return cls(state_dir)
