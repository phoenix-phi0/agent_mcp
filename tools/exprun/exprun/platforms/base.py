"""平台适配器抽象基类。

接口约定见 exprun 平台模块约定：find/poll/list_outputs/read_output 只读；
submit 以 (job, attempt) 为幂等键；stop 幂等。
"""

from __future__ import annotations

import abc
import pathlib

from exprun.errors import ExprunError


class Platform(abc.ABC):
    """所有平台适配器的基类。子类必须设置类属性 name。"""

    name: str = ""

    def __init__(self, state_dir: pathlib.Path) -> None:
        self.state_dir = pathlib.Path(state_dir)

    def _unsupported(self, op: str) -> ExprunError:
        """构造「该平台未实现该操作」的业务错误。"""
        return ExprunError("PLATFORM_UNSUPPORTED", detail={"platform": self.name, "op": op})

    @abc.abstractmethod
    def capabilities(self) -> dict:
        """返回 {'self_stop': bool}，声明平台是否支持实例内自关机。"""

    @abc.abstractmethod
    def find(self, job: str, attempt: int) -> str | None:
        """返回该 (job, attempt) 已创建的 remote_id，没有则 None。只读。"""

    @abc.abstractmethod
    def submit(
        self,
        job: str,
        attempt: int,
        job_spec: dict,
        manifest: dict,
        self_stop: bool,
        max_seconds: int | None = None,
    ) -> dict:
        """以 (job, attempt) 为幂等键创建远端运行，返回 {'remote_id': str, 'self_stop': bool}。

        max_seconds：本次尝试允许的最长运行秒数（费用兜底算出，见 exprun.cost.plan_attempt）；
        支持到点自停的平台据此设置自停时限。None 表示调用方未给（旧调用）。
        """

    @abc.abstractmethod
    def poll(self, remote_id: str) -> dict:
        """只读。返回 {'phase', 'instance_alive', 'cost_cny', 'message'}；
        平台能报告已运行秒数时可另带 'elapsed_seconds'（费用估算取本机时长与它的较大值）。"""

    @abc.abstractmethod
    def list_outputs(self, remote_id: str) -> list[dict]:
        """只读。返回 [{'path': str, 'size': int, 'sha256': str|None}]。"""

    @abc.abstractmethod
    def read_output(self, remote_id: str, path: str, offset: int, length: int) -> bytes:
        """只读。返回从 offset 起至多 length 字节。"""

    @abc.abstractmethod
    def stop(self, remote_id: str) -> dict:
        """幂等。返回 {'stopped': bool, 'cost_cny': float|None}；可另带 'elapsed_seconds'（同 poll）。"""
