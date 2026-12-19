"""BaoStock 一次请求一个 SDK 进程，截止时刻包含排队、登录、读取及退出。"""

import asyncio
import json
import subprocess
import sys
import threading
from typing import Any

import pandas as pd

from app.data.sources.base.exceptions import (
    DataFormatError,
    DataNotFoundError,
    DataSourceUnavailableError,
    EmptyResultError,
    NetworkError,
)

_WORKER = "app.data.sources.cn.baostock.api.worker"
_TIMEOUT_SECONDS = 20.0
# 分析线程和同步任务可能不在同一事件循环，限制整个应用进程的并发。
_SLOTS = threading.BoundedSemaphore(2)
_OPERATIONS = {"daily_quotes", "adj_factors", "basic_info", "financial_data", "probe"}
_FAILURES = {
    exc.__name__: exc for exc in (
        NetworkError, DataSourceUnavailableError, EmptyResultError, DataFormatError, DataNotFoundError,
    )
}


def _decode(operation: str, raw: bytes) -> pd.DataFrame | dict:
    """只接受规定的结果类型，未知错误不能降级成业务空记录。"""
    try:
        payload = json.loads(raw)
        if isinstance(payload, dict):
            kind = payload.get("kind")
            if kind == "error":
                failure = _FAILURES.get(payload.get("error"), DataSourceUnavailableError)
                raise failure("baostock", payload.get("domain") or operation, payload.get("message") or "请求失败")
            if kind == "object" and operation in ("financial_data", "probe"):
                data = payload["data"]
                if isinstance(data, dict) and data and (operation != "probe" or isinstance(data.get("ok"), bool)):
                    return data
            if kind == "frame" and operation in ("daily_quotes", "adj_factors", "basic_info"):
                columns, rows = payload["columns"], payload["rows"]
                if (
                    isinstance(columns, list) and columns and all(isinstance(c, str) for c in columns)
                    and isinstance(rows, list)
                    and all(isinstance(row, list) and len(row) == len(columns) for row in rows)
                ):
                    # 禁止类型推断把缺失字符串变成 NaN，或把含空值的大整数列转成 float。
                    return pd.DataFrame(rows, columns=columns, dtype=object)
    except (ValueError, KeyError, TypeError) as exc:
        raise DataFormatError("baostock", operation, "无法读取 BaoStock 进程结果") from exc
    raise DataFormatError("baostock", operation, "BaoStock 进程返回类型不符")


def _start_worker() -> subprocess.Popen:
    # 在 Windows 的 SelectorEventLoop 以及 Linux 的 uvloop 下使用相同的管道协议。
    return subprocess.Popen(
        [sys.executable, "-m", _WORKER],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0,
    )


async def _cleanup_process(proc: subprocess.Popen, communication: asyncio.Task | None = None) -> None:
    """一个进程只有一个管道读取者，结束通信并 wait 之后才释放并发槽。"""
    try:
        if proc.poll() is None:
            proc.kill()
    except ProcessLookupError:
        # poll 与 kill 之间进程可能刚好退出，仍要回收并排空输出。
        pass
    try:
        if communication is None:
            await asyncio.to_thread(proc.communicate)
        else:
            await asyncio.gather(communication, return_exceptions=True)
    finally:
        await asyncio.to_thread(proc.wait)


async def _cleanup_launch(launch: asyncio.Task) -> None:
    """取消与进程创建可能交错，启动失败时没有需要回收的进程。"""
    try:
        proc = await launch
    except OSError:
        return
    await _cleanup_process(proc)


async def _await_cleanup(cleanup: asyncio.Task) -> None:
    """外层重复取消不向清理任务传播，等它完成后再向调用方交还取消信号。"""
    interrupted = False
    while not cleanup.done():
        try:
            await asyncio.shield(cleanup)
        except asyncio.CancelledError:
            interrupted = True
    cleanup.result()
    if interrupted:
        raise asyncio.CancelledError


async def _exchange(request: bytes) -> bytes:
    """取消时也要收回已启动的进程，等待管道读取完成后再归还并发名额。"""
    launch = asyncio.create_task(asyncio.to_thread(_start_worker))
    try:
        proc = await asyncio.shield(launch)
    except asyncio.CancelledError:
        # 系统可能已成功创建进程，不能只丢弃持有 Popen 的线程返回值。
        await _await_cleanup(asyncio.create_task(_cleanup_launch(launch)))
        raise
    communication = asyncio.create_task(asyncio.to_thread(proc.communicate, request))
    try:
        output, _ = await asyncio.shield(communication)
    except BaseException:
        await _await_cleanup(asyncio.create_task(_cleanup_process(proc, communication)))
        raise
    if proc.returncode:
        raise ChildProcessError(f"BaoStock 进程退出码 {proc.returncode}")
    return output


async def _request_slot(request: bytes) -> bytes:
    """排队可取消，只有确实取得名额后才负责归还。"""
    while not _SLOTS.acquire(blocking=False):
        await asyncio.sleep(0.05)
    try:
        return await _exchange(request)
    finally:
        _SLOTS.release()


async def run_baostock(operation: str, *args: Any, timeout: float = _TIMEOUT_SECONDS) -> pd.DataFrame | dict:
    """在独立 SDK 会话中执行一个允许的操作，秒级时限耗尽抛 NetworkError。

    调用者取消时回收对应子进程并传播取消信号。真实上游失败按原分类上抛。
    """
    if operation not in _OPERATIONS:
        raise ValueError("不支持的 BaoStock 操作")
    request = json.dumps({"operation": operation, "args": args}, allow_nan=False).encode("utf-8")
    try:
        raw = await asyncio.wait_for(_request_slot(request), timeout=timeout)
    except asyncio.TimeoutError as exc:
        raise NetworkError("baostock", operation, f"BaoStock 请求超过 {timeout:g} 秒") from exc
    except OSError as exc:
        raise DataSourceUnavailableError("baostock", operation, "BaoStock 进程未正常完成") from exc
    return _decode(operation, raw)
