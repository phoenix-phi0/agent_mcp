"""Kaggle 真实适配器：调用本项目现有的 Kaggle 工具，不自己实现 Kaggle 协议。

工具（只调用、不修改）：config.KAGGLE_TOOL_PATH = rig/probe/kaggle_tool.py，工作目录 config.KAGGLE_TOOL_DIR。
- `submit [--timeout 秒] <脚本.sh> [附带文件 ...]`：附带文件合计 ≤1MB 时 tar.gz+base64 嵌进 kernel 源码
  （更大走私有 dataset，本适配器不用），推一个私有 GPU kernel（script 类型），成功打印
  「已提交，任务号 kMMDD_HHMMSS」；失败写 DONE（「push 失败：…」）并退出 1。环境变量 KAGGLE_ACC 选加速器
  （拒绝 TPU），KAGGLE_SLUG 定 kernel 名（同名 kernel 有没结束的任务时拒绝）。`--timeout` 传给
  `kernels push -t`（仅当 CLI 的 push --help 里有 --timeout；工具把实际用的 flags 打在输出的 push 行里）。
- `wait <任务号> <分钟>`：每 ≤30 秒查一次 kernel 状态（写 progress.log「status <状态>」），结束
  （complete/error/cancel*/failed）就 `kernels output` 取回到 <任务号>/output/、写 DONE
  （「kernel 状态 <st>；脚本退出码 <码>；取回 N 个文件」）。到分钟数还没结束就打印「还没跑完（<st>）」返回。
- `budget`：打印「== kaggle quota（rc N）：」+ `kaggle quota` 原样输出（GPU/TPU 已用/剩余/刷新时间）+ 没结束的任务。
- 没有停止子命令；Kaggle CLI 也没有取消 kernel 的命令。
- kernel 内：附带文件平铺在 cwd（/tmp/ktool_job），$OUT=/kaggle/working/out 是唯一取回的目录；脚本输出写
  $OUT/run.log，退出码写 $OUT/exit_code.txt。

本适配器的映射：
- submit：先调 `budget` 核对剩余 GPU 配额 ≥ max_seconds（不够或查不到就不提交）；把 manifest 文件和
  exprun_job_spec.json 打成 exprun_bundle.tar.gz、生成 exprun_run.sh（放 state_dir/kaggle/<job>-<attempt>/），
  以 KAGGLE_ACC=<resources.gpu 对应值> KAGGLE_SLUG=<每个 (job, attempt) 一个 kernel> 调
  `submit --timeout <max_seconds> <脚本> <包>`；成功后起后台 watcher `wait <任务号> <分钟>` 负责状态与取回。
- capabilities.self_stop = True：max_seconds 作为 `kernels push -t` 运行时长上限交给 Kaggle 服务端执行
  （不依赖本机进程）；Kaggle 本身单次会话最长 12 小时。若本次 push 实际没带上 -t（CLI 不支持），
  submit 如实返回 self_stop=False（此时只剩 Kaggle 的 12 小时会话上限）。
- poll：读工具任务目录；有 DONE 按其内容映射终态；没有 DONE 且 watcher 还在写 progress.log 就报 RUNNING；
  watcher 停了（本机重启、到分钟数）就同步调一次 `wait <任务号> 0`（查一次状态，结束了就取回）。
  poll 只写工具自己的任务目录（与 Colab 工具后台进程写 colab_out 相同），不写 exprun 状态目录。
- list_outputs / read_output：取回的 <任务号>/output/out/ 下的文件（DONE 之后才列），path 为相对它的路径。
- stop：工具做不到停正在跑的 kernel → 未结束时抛 PLATFORM_UNSUPPORTED（靠 -t 到点自停）；已结束幂等返回已停。
- 费用：Kaggle 按 0 元（cost.py / config.FREE_PLATFORMS），cost_cny 一律 None。
"""

from __future__ import annotations

import hashlib
import io
import json
import math
import os
import pathlib
import re
import shlex
import signal
import subprocess
import tarfile
import time

from exprun import config, cost
from exprun.errors import ExprunError
from exprun.platforms.base import Platform
from exprun.state import atomic_write_bytes, atomic_write_json, read_json, sha256_file

_JID_RE = re.compile(r"k\d{4}_\d{6}")
_SUBMIT_OK_RE = re.compile(r"已提交，任务号\s*(k\d{4}_\d{6})")
_DONE_RE = re.compile(r"kernel 状态\s*(\S+?)；脚本退出码\s*(\S+?)；")
_NOT_DONE_RE = re.compile(r"还没跑完（([^）]*)）")
_STATUS_LINE_RE = re.compile(r"\bstatus\s+(\S+)")
_QUOTA_RE = re.compile(r"== kaggle quota（rc (-?\d+)）：\n?(.*?)(?=\n== 本工具没结束的任务|\Z)", re.S)
_NUM = r"(\d+(?:\.\d+)?)"
_UNIT = r"(hours?|hrs?|h|minutes?|mins?|m|seconds?|secs?|s|小时|分钟|秒)?(?![A-Za-z])"
_REMAIN = r"(?:remaining|left|剩余)"
_QUOTA_AFTER_RE = re.compile(_REMAIN + r"[\s:：=]*" + _NUM + r"\s*" + _UNIT, re.I)
_QUOTA_BEFORE_RE = re.compile(_NUM + r"\s*" + _UNIT + r"\s*" + _REMAIN, re.I)
# Kaggle kernel 还没结束的状态（工具 status() 解析成小写；cancel*/complete/error/failed 是终态）。
_ACTIVE_STATUSES = frozenset({"queued", "running", "new_script"})
RUN_SCRIPT_NAME = "exprun_run.sh"
BUNDLE_NAME = "exprun_bundle.tar.gz"
_SUBMIT_FAILED_PREFIXES = ("push 失败", "dataset 上传失败")
_OUTPUT_TAIL = 300


def _tail(text: str, n: int = _OUTPUT_TAIL) -> str:
    return text[-n:]


def _unit_seconds(unit: str | None) -> int:
    u = (unit or "").lower()
    if u in ("", "h", "hr", "hrs", "hour", "hours", "小时"):
        return 3600  # 没写单位按小时（kaggle quota 以小时计）
    if u in ("m", "min", "mins", "minute", "minutes", "分钟"):
        return 60
    return 1


def parse_gpu_remaining_seconds(quota_text: str) -> float | None:
    """从 `kaggle quota` 输出里找 GPU 剩余时长（秒）；找不到返回 None（调用方据此拒绝提交）。

    格式没有实测记录（README_kaggle.md 只写了「输出 GPU/TPU 已用/剩余/刷新时间」），这里兼容两类写法：
    - 表格：表头有 Remaining 列，GPU 行同列的数（无单位按小时）；
    - 行内：GPU 行里「remaining/left/剩余 [:] <数>[单位]」或「<数>[单位] remaining/left/剩余」。
    """
    lines = [ln for ln in quota_text.splitlines() if ln.strip()]
    header: list[str] | None = None
    for ln in lines:
        cols = [c for c in re.split(r"[\s|]+", ln.strip()) if c]
        lowered = [c.lower() for c in cols]
        if any("remaining" in c for c in lowered) and not any("gpu" in c for c in lowered):
            header = lowered
            continue
        if not any("gpu" in c for c in lowered):
            continue
        if header is not None and lowered and "gpu" in lowered[0]:
            idx = next(i for i, c in enumerate(header) if "remaining" in c)
            if idx < len(cols):
                m = re.fullmatch(_NUM + r"\s*" + _UNIT, cols[idx], re.I)
                if m:
                    return float(m.group(1)) * _unit_seconds(m.group(2))
        for rx in (_QUOTA_AFTER_RE, _QUOTA_BEFORE_RE):
            m = rx.search(ln)
            if m:
                return float(m.group(1)) * _unit_seconds(m.group(2))
    return None


class KagglePlatform(Platform):
    name = "kaggle"

    # ------------------------------------------------------------------ 路径

    def _work_dir(self, job: str, attempt: int) -> pathlib.Path:
        return self.state_dir / "kaggle" / f"{job}-{attempt}"

    def _marker_path(self, job: str, attempt: int) -> pathlib.Path:
        return self._work_dir(job, attempt) / "submit.json"

    @staticmethod
    def _out_dir() -> pathlib.Path:
        return pathlib.Path(config.KAGGLE_OUT_DIR)

    def _job_dir(self, remote_id: str, op: str) -> pathlib.Path:
        if not isinstance(remote_id, str) or _JID_RE.fullmatch(remote_id) is None:
            raise ExprunError("PLATFORM_ERROR", detail={"op": op, "remote_id": str(remote_id)[:80]})
        d = self._out_dir() / remote_id
        if not d.is_dir():
            raise ExprunError(
                "PLATFORM_ERROR", detail={"op": op, "remote_id": remote_id, "reason": "no_job_dir"}
            )
        return d

    @staticmethod
    def slug_for(job: str, attempt: int) -> str:
        """每个 (job, attempt) 一个 kernel：同名 kernel 的 status/output 只看最新版本，分开才不会串。

        已是 kaggle_tool.slugify 的不动点（小写字母数字和 -，≤40 字符）。
        """
        base = re.sub(r"[^a-z0-9]+", "-", str(job).lower()).strip("-")[:14].strip("-") or "job"
        digest = hashlib.sha256(str(job).encode("utf-8")).hexdigest()[:8]
        return f"exprun-{base}-{digest}-a{int(attempt)}"[:40].strip("-")

    def _unsupported_detail(self, op: str, reason: str, **extra) -> ExprunError:
        return ExprunError("PLATFORM_UNSUPPORTED", detail={"platform": self.name, "op": op, "reason": reason, **extra})

    def _run_tool(self, args: list[str], timeout: int, op: str, env: dict | None = None) -> tuple[int, str]:
        """同步调工具。超时杀整个进程组：工具自己再起的 kaggle CLI 子进程也一起结束（不留后台 push/取回）。"""
        argv = [config.KAGGLE_PYTHON, str(config.KAGGLE_TOOL_PATH), *args]
        try:
            proc = subprocess.Popen(
                argv,
                cwd=str(config.KAGGLE_TOOL_DIR),
                env=env if env is not None else dict(os.environ),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                start_new_session=True,
            )
        except OSError as exc:
            raise ExprunError(
                "PLATFORM_ERROR", detail={"op": op, "reason": "tool_not_runnable", "error": type(exc).__name__}
            ) from exc
        try:
            out, err = proc.communicate(timeout=timeout)
        except subprocess.TimeoutExpired as exc:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except OSError:
                proc.kill()
            proc.communicate()
            raise ExprunError("PLATFORM_ERROR", detail={"op": op, "reason": "tool_timeout"}) from exc
        return proc.returncode, (out + err).decode("utf-8", "replace")

    # ------------------------------------------------------------------ 能力

    def capabilities(self) -> dict:
        # max_seconds 经 `submit --timeout` 交给 `kernels push -t`，由 Kaggle 服务端到点结束；
        # 本次 push 实际没带上 -t 时 submit 返回 self_stop=False（见模块说明）。
        return {"self_stop": True}

    # ------------------------------------------------------------------ find

    def find(self, job: str, attempt: int) -> str | None:
        """只读：按 submit.json 找任务号；只到 pending 时按工具 spec.json 的文件列表在任务目录里找。

        push 失败（DONE 以「push 失败」「dataset 上传失败」开头）的任务目录不算：远端没有 kernel。
        恰好一个就是它，多于一个报 PLATFORM_ERROR；一个没有但有提交后新建、没有 spec.json 的目录
        （push 被超时打断）报 PLATFORM_UNSUPPORTED（submit_outcome_unknown）；都没有返回 None。
        """
        marker = read_json(self._marker_path(job, attempt))
        if not isinstance(marker, dict):
            return None
        status = marker.get("state")
        if status == "submitted" and isinstance(marker.get("jid"), str):
            return marker["jid"]
        if status != "pending":
            return None
        files = marker.get("files")
        out_dir = self._out_dir()
        if not isinstance(files, list) or not out_dir.is_dir():
            return None
        found: list[str] = []
        unknown: list[str] = []
        since = marker.get("submitted_ts")
        for d in sorted(out_dir.iterdir()):
            if not d.is_dir() or _JID_RE.fullmatch(d.name) is None:
                continue
            spec_path = d / "spec.json"
            if not spec_path.exists():
                # 工具在 push 返回后才写 spec.json：提交之后新建、还没有 spec.json 的任务目录，
                # 可能是本次被超时打断的 push（远端 kernel 有没有建起来不知道）。
                if isinstance(since, (int, float)) and d.stat().st_mtime >= float(since) - 2:
                    unknown.append(d.name)
                continue
            try:
                spec = read_json(spec_path)
            except ExprunError:
                continue
            if not isinstance(spec, dict) or spec.get("files") != files:
                continue
            done = d / "DONE"
            if done.is_file() and done.read_text(encoding="utf-8", errors="replace").startswith(_SUBMIT_FAILED_PREFIXES):
                continue
            found.append(d.name)
        if len(found) > 1:
            raise ExprunError(
                "PLATFORM_ERROR",
                detail={"op": "find", "job": job, "attempt": attempt, "reason": "ambiguous", "candidates": found},
            )
        if not found and unknown:
            # 不能当作「没提交」去重提（会多出一个 kernel）：交人按 slug 到 Kaggle 上核对。
            raise self._unsupported_detail(
                "find",
                "submit_outcome_unknown",
                job=job,
                attempt=attempt,
                slug=marker.get("slug"),
                candidates=unknown,
            )
        return found[0] if found else None

    # ------------------------------------------------------------------ submit

    def accelerator_for(self, job_spec: dict) -> str:
        """job_spec.resources.gpu → KAGGLE_ACC；不写按 config.KAGGLE_DEFAULT_GPU。"""
        resources = job_spec.get("resources") or {}
        if not isinstance(resources, dict):
            raise ExprunError("SPEC_INVALID", detail={"errors": ["$.resources: 必须是对象"]})
        gpu = resources.get("gpu", config.KAGGLE_DEFAULT_GPU)
        if not isinstance(gpu, str) or not gpu.strip():
            raise ExprunError("SPEC_INVALID", detail={"errors": ["$.resources.gpu: 必须是非空字符串（如 \"T4\"）"]})
        gpu = gpu.strip()
        if gpu in config.KAGGLE_ACCELERATORS:
            return config.KAGGLE_ACCELERATORS[gpu]
        if gpu in config.KAGGLE_ACCELERATORS.values():
            return gpu
        raise self._unsupported_detail(
            "submit", "unknown_gpu", gpu=gpu[:40], supported=sorted(config.KAGGLE_ACCELERATORS)
        )

    def check_gpu_quota(self, max_seconds: int) -> float:
        """调工具 budget 查剩余 GPU 配额，不够 max_seconds 就报错（不提交）。返回剩余秒数。"""
        rc, output = self._run_tool(["budget"], config.KAGGLE_QUOTA_TIMEOUT_SECONDS, "quota")
        m = _QUOTA_RE.search(output)
        if rc != 0 or m is None or int(m.group(1)) != 0:
            raise ExprunError(
                "PLATFORM_ERROR",
                detail={"op": "quota", "reason": "quota_query_failed", "returncode": rc, "output": _tail(output)},
            )
        remaining = parse_gpu_remaining_seconds(m.group(2))
        if remaining is None:
            # 查得到但读不出剩余 GPU 时长：核对不了就不提交（人看 output 后修解析或换平台）。
            raise self._unsupported_detail("submit", "gpu_quota_unparsed", output=_tail(m.group(2)))
        if remaining < max_seconds:
            raise self._unsupported_detail(
                "submit",
                "gpu_quota_insufficient",
                max_seconds=max_seconds,
                gpu_quota_remaining_seconds=int(remaining),
            )
        return remaining

    @staticmethod
    def _run_script(job: str, attempt: int, job_spec: dict) -> str:
        entry = shlex.quote(str(job_spec["entry"]))
        args = " ".join(shlex.quote(str(a)) for a in job_spec.get("args", []))
        return "\n".join(
            [
                "#!/bin/bash",
                f"# exprun 生成：job={job} attempt={attempt}。kaggle_tool 在 kernel 里以 cwd=工作目录 bash 运行；",
                "# 输出由工具写 $OUT/run.log，退出码写 $OUT/exit_code.txt。",
                'cd "${WORK:-$(pwd)}" || exit 1',
                "mkdir -p exprun_job && cd exprun_job || exit 1",
                f"tar -xzf ../{BUNDLE_NAME} || exit 1",
                'export EXPRUN_OUT_DIR="$OUT" EXPRUN_JOB_SPEC="$PWD/exprun_job_spec.json"',
                f"export EXPRUN_JOB={shlex.quote(job)} EXPRUN_ATTEMPT={int(attempt)}",
                f"python3 {entry} {args}".rstrip(),
                "rc=$?",
                'echo "EXPRUN_EXIT=$rc"',
                "exit $rc",
                "",
            ]
        )

    @staticmethod
    def _build_bundle_with_spec(manifest: dict, job_spec: dict) -> bytes:
        """manifest 文件 + exprun_job_spec.json（同 Colab 适配器）。"""
        root = manifest.get("root_realpath")
        files = manifest.get("files")
        if not isinstance(root, str) or not isinstance(files, list):
            raise ExprunError("INTERNAL", detail={"error": "manifest_shape"})
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w:gz") as tar:
            for item in sorted(files, key=lambda i: str(i.get("path", "")) if isinstance(i, dict) else ""):
                rel = item.get("path") if isinstance(item, dict) else None
                if not isinstance(rel, str):
                    continue
                tar.add(os.path.join(root, rel), arcname=rel, recursive=False)
            spec_bytes = json.dumps(job_spec, ensure_ascii=False, sort_keys=True).encode("utf-8")
            info = tarfile.TarInfo("exprun_job_spec.json")
            info.size = len(spec_bytes)
            tar.addfile(info, io.BytesIO(spec_bytes))
        return buf.getvalue()

    def submit(
        self,
        job: str,
        attempt: int,
        job_spec: dict,
        manifest: dict,
        self_stop: bool,
        max_seconds: int | None = None,
    ) -> dict:
        # 幂等：同 (job, attempt) 已记下任务号就直接返回。
        marker_path = self._marker_path(job, attempt)
        marker = read_json(marker_path)
        if isinstance(marker, dict) and marker.get("state") == "submitted" and isinstance(marker.get("jid"), str):
            return {"remote_id": marker["jid"], "self_stop": bool(marker.get("timeout_applied"))}

        if isinstance(max_seconds, bool) or not isinstance(max_seconds, int) or max_seconds <= 0:
            raise ExprunError("INPUT_INVALID", detail={"field": "max_seconds"})
        if max_seconds > config.KAGGLE_SESSION_MAX_SECONDS:
            # Kaggle 单次会话最长 12 小时，跑不了这么久（要么减 max_hours，要么换平台）。
            raise self._unsupported_detail(
                "submit",
                "max_seconds_exceeds_session_limit",
                max_seconds=max_seconds,
                session_max_seconds=config.KAGGLE_SESSION_MAX_SECONDS,
            )
        acc = self.accelerator_for(job_spec)

        script = self._run_script(job, attempt, job_spec).encode("utf-8")
        bundle = self._build_bundle_with_spec(manifest, job_spec)
        total = len(script) + len(bundle)
        if total > config.KAGGLE_EMBED_MAX_BYTES:
            raise self._unsupported_detail(
                "submit", "bundle_too_large", bytes=total, limit=config.KAGGLE_EMBED_MAX_BYTES
            )

        # 剩余 GPU 配额核对在调 submit 之前；不够或查不到就不提交（不写 submit.json）。
        remaining = self.check_gpu_quota(max_seconds)

        work = self._work_dir(job, attempt)
        work.mkdir(parents=True, exist_ok=True)
        bundle_path = work / BUNDLE_NAME
        script_path = work / RUN_SCRIPT_NAME
        atomic_write_bytes(bundle_path, bundle)
        atomic_write_bytes(script_path, script)

        # 工具 spec.json 里记的就是这串路径（绝对路径；工具 resolve() 对绝对路径原样取用）。
        files = [str(script_path), str(bundle_path)]
        slug = self.slug_for(job, attempt)
        pending = {
            "state": "pending",
            "files": files,
            "slug": slug,
            "accelerator": acc,
            "max_seconds": max_seconds,
            "gpu_quota_remaining_seconds": int(remaining),
            "submitted_ts": cost.now(),
        }
        atomic_write_json(marker_path, pending)

        env = dict(os.environ)
        env.pop("KAGGLE_TIMEOUT", None)  # 时长只走 --timeout 参数
        env["KAGGLE_ACC"] = acc
        env["KAGGLE_SLUG"] = slug
        try:
            rc, output = self._run_tool(
                ["submit", "--timeout", str(max_seconds), *files],
                config.KAGGLE_TOOL_SUBMIT_TIMEOUT_SECONDS,
                "submit",
                env=env,
            )
        except ExprunError as exc:
            if exc.detail.get("reason") == "tool_not_runnable":
                atomic_write_json(marker_path, dict(pending, state="refused"))
            # tool_timeout：结果未知，保留 pending，retry 时 find 按文件列表去任务目录里找。
            raise

        m = _SUBMIT_OK_RE.search(output)
        if rc != 0 or m is None:
            # 工具拒绝（同名 kernel 没结束、文件问题、TPU、push 失败）：远端没有 kernel。
            atomic_write_json(marker_path, dict(pending, state="refused", output=_tail(output)))
            raise ExprunError(
                "PLATFORM_ERROR",
                detail={"op": "submit", "reason": "tool_refused", "returncode": rc, "output": _tail(output)},
            )
        jid = m.group(1)
        # 工具把实际用的 push flags 打在输出里（如 ['--accelerator', 'NvidiaTeslaT4', '-t', '3600']）。
        timeout_applied = f"'-t', '{max_seconds}'" in output
        atomic_write_json(marker_path, dict(pending, state="submitted", jid=jid, timeout_applied=timeout_applied))
        self._spawn_watcher(jid, max_seconds, work)
        return {"remote_id": jid, "self_stop": timeout_applied}

    @staticmethod
    def watch_minutes(max_seconds: int) -> int:
        return int(math.ceil((int(max_seconds) + config.KAGGLE_WATCH_SLACK_SECONDS) / 60))

    def _spawn_watcher(self, jid: str, max_seconds: int, work: pathlib.Path) -> None:
        """起后台 `wait <任务号> <分钟>`：轮询状态、结束后取回并写 DONE。起不来不影响提交（poll 会后备刷新）。"""
        argv = [
            config.KAGGLE_PYTHON,
            str(config.KAGGLE_TOOL_PATH),
            "wait",
            jid,
            str(self.watch_minutes(max_seconds)),
        ]
        try:
            with open(work / "watch.log", "ab") as log:
                subprocess.Popen(
                    argv,
                    cwd=str(config.KAGGLE_TOOL_DIR),
                    stdin=subprocess.DEVNULL,
                    stdout=log,
                    stderr=subprocess.STDOUT,
                    start_new_session=True,
                )
        except OSError:
            pass

    # ------------------------------------------------------------------ poll

    @staticmethod
    def _exit_code(d: pathlib.Path) -> str | None:
        f = d / "output" / "out" / "exit_code.txt"
        if f.is_file():
            return f.read_text(encoding="utf-8", errors="replace").strip()
        return None

    def _terminal(self, d: pathlib.Path) -> dict:
        reason = (d / "DONE").read_text(encoding="utf-8", errors="replace").strip()
        phase = "FAILED"
        m = _DONE_RE.search(reason)
        if m is not None:
            code = self._exit_code(d)
            if code is None:
                code = m.group(2)
            if m.group(1).lower() == "complete" and code == "0":
                phase = "DONE"
        return {"phase": phase, "instance_alive": False, "cost_cny": None, "message": reason[:200]}

    @staticmethod
    def _last_status(d: pathlib.Path) -> str | None:
        log = d / "progress.log"
        if not log.is_file():
            return None
        hits = _STATUS_LINE_RE.findall(log.read_text(encoding="utf-8", errors="replace"))
        return hits[-1].lower() if hits else None

    def poll(self, remote_id: str) -> dict:
        d = self._job_dir(remote_id, "poll")
        if (d / "DONE").is_file():
            return self._terminal(d)
        log = d / "progress.log"
        fresh = log.is_file() and time.time() - log.stat().st_mtime < config.KAGGLE_WATCH_STALE_SECONDS
        if fresh:
            st = self._last_status(d) or "?"
            return {"phase": "RUNNING", "instance_alive": True, "cost_cny": None, "message": f"kernel {st}"}

        # watcher 不在了：同步查一次（结束了工具会顺带取回并写 DONE）。
        rc, output = self._run_tool(["wait", remote_id, "0"], config.KAGGLE_TOOL_POLL_TIMEOUT_SECONDS, "poll")
        if (d / "DONE").is_file():
            return self._terminal(d)
        m = _NOT_DONE_RE.search(output)
        st = m.group(1).strip().lower() if m else ""
        if rc == 0 and st in _ACTIVE_STATUSES:
            return {"phase": "RUNNING", "instance_alive": True, "cost_cny": None, "message": f"kernel {st}"}
        # 状态读不出（CLI 报错、网络、凭证）或已到终态却没取回成：报平台错误，可重试。
        raise ExprunError(
            "PLATFORM_ERROR",
            detail={"op": "poll", "remote_id": remote_id, "reason": "status_unknown", "returncode": rc, "output": _tail(output)},
        )

    # ------------------------------------------------------------------ outputs

    def _outputs_root(self, remote_id: str, op: str) -> pathlib.Path | None:
        d = self._job_dir(remote_id, op)
        if not (d / "DONE").is_file():
            return None  # 还没取回（取回中的目录可能不完整）
        return d / "output" / "out"

    def list_outputs(self, remote_id: str) -> list[dict]:
        """取回的 output/out/ 下的普通文件（递归，不跟符号链接），path 为相对它的 posix 路径。"""
        root = self._outputs_root(remote_id, "list_outputs")
        if root is None or not root.is_dir():
            return []
        items: list[dict] = []
        for dirpath, _dirs, names in os.walk(root):  # 默认不进符号链接目录
            for name in names:
                f = pathlib.Path(dirpath) / name
                if f.is_symlink() or not f.is_file():
                    continue
                rel = f.relative_to(root).as_posix()
                items.append({"path": rel, "size": f.stat().st_size, "sha256": sha256_file(f)})
        return sorted(items, key=lambda i: i["path"])

    def read_output(self, remote_id: str, path: str, offset: int, length: int) -> bytes:
        root = self._outputs_root(remote_id, "read_output")
        bad = ExprunError("PLATFORM_ERROR", detail={"op": "read_output", "remote_id": remote_id, "path": str(path)[:200]})
        if (
            root is None
            or not isinstance(path, str)
            or not path
            or path.startswith("/")
            or any(c in path for c in ("\\", "\x00"))
            or any(part in ("", ".", "..") for part in path.split("/"))
            or offset < 0
            or length < 0
        ):
            raise bad
        target = root / path
        try:
            real_root = root.resolve(strict=True)
            real_target = target.resolve(strict=True)
        except OSError as exc:
            raise bad from exc
        if real_root not in real_target.parents or target.is_symlink() or not real_target.is_file():
            raise bad
        if length == 0:
            return b""
        with open(real_target, "rb") as fh:
            fh.seek(offset)
            return fh.read(length)

    # ------------------------------------------------------------------ stop

    def stop(self, remote_id: str) -> dict:
        d = self._job_dir(remote_id, "stop")
        if (d / "DONE").is_file():
            return {"stopped": True, "cost_cny": None}
        # 工具没有停止子命令，Kaggle CLI 也不能取消 kernel：只能等 -t 时长上限或 12 小时会话上限到点。
        raise ExprunError(
            "PLATFORM_UNSUPPORTED",
            detail={"platform": self.name, "op": "stop", "remote_id": remote_id, "reason": "tool_has_no_stop"},
        )
