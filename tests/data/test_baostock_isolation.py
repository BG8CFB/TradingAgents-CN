"""BaoStock 隔离进程契约回归：结果解码、错误分类、极小超时与取消后的槽位恢复。"""

import asyncio
import json
import subprocess
import sys

import pytest

from app.data.sources.base.exceptions import (
    DataFormatError, DataNotFoundError, DataSourceUnavailableError, EmptyResultError, NetworkError,
)
from app.data.sources.cn.baostock.api.isolation import (
    _SLOTS, _await_cleanup, _cleanup_process, _decode, run_baostock,
)


def _assert_slots_free():
    """同步确认两个并发槽均已归还，断言失败时也不泄漏已占槽位。"""
    acquired = 0
    try:
        for _ in range(2):
            assert _SLOTS.acquire(blocking=False), "BaoStock 并发槽位未恢复"
            acquired += 1
    finally:
        for _ in range(acquired):
            _SLOTS.release()


def test_decode_frame_keeps_precision_and_nulls():
    raw = json.dumps({
        "kind": "frame",
        "columns": ["symbol", "volume", "price", "ratio"],
        "rows": [
            ["000001", 9007199254740993, "0.123456789012345678", 1.5],
            ["600000", 123456789012345678, None, 0.25],
        ],
    }).encode("utf-8")
    frame = _decode("daily_quotes", raw)
    assert frame.to_dict("list") == {
        "symbol": ["000001", "600000"], "volume": [9007199254740993, 123456789012345678],
        "price": ["0.123456789012345678", None], "ratio": [1.5, 0.25],
    }


@pytest.mark.parametrize("name,expected", [
    ("NetworkError", NetworkError), ("DataSourceUnavailableError", DataSourceUnavailableError),
    ("EmptyResultError", EmptyResultError), ("DataFormatError", DataFormatError),
    ("DataNotFoundError", DataNotFoundError),
])
def test_decode_error_names_map_to_exceptions(name, expected):
    raw = json.dumps({"kind": "error", "error": name, "domain": "financial", "message": "真实错误"}).encode("utf-8")
    with pytest.raises(expected) as excinfo:
        _decode("financial_data", raw)
    assert type(excinfo.value) is expected and excinfo.value.source == "baostock"
    assert excinfo.value.domain == "financial" and excinfo.value.message == "真实错误"


def test_decode_unknown_error_falls_back_to_unavailable():
    raw = json.dumps({"kind": "error", "error": "RuntimeError"}).encode("utf-8")
    with pytest.raises(DataSourceUnavailableError) as excinfo:
        _decode("adj_factors", raw)
    assert excinfo.value.domain == "adj_factors" and excinfo.value.message == "请求失败"


@pytest.mark.parametrize("operation,raw", [
    ("daily_quotes", b"not-json"), ("daily_quotes", b"[]"),
    ("daily_quotes", b'{"kind":"frame","columns":["a"],"rows":[["x","y"]]}'),
    ("daily_quotes", b'{"kind":"frame","columns":[],"rows":[]}'),
    ("daily_quotes", b'{"kind":"frame","columns":[1],"rows":[[1]]}'),
    ("daily_quotes", b'{"kind":"frame","columns":["a"]}'),
    ("daily_quotes", b'{"kind":"object","data":{}}'),
    ("probe", b'{"kind":"object","data":{"ok":1}}'), ("probe", b'{"kind":"object","data":[]}'),
    ("probe", b'{"kind":"frame","columns":["ok"],"rows":[[true]]}'),
])
def test_decode_rejects_invalid_payloads(operation, raw):
    with pytest.raises(DataFormatError):
        _decode(operation, raw)


def test_malformed_financial_result_does_not_masquerade_as_success():
    with pytest.raises(DataFormatError):
        _decode("financial_data", b'{"kind":"object","data":{}}')


def test_decode_accepts_allowed_object_results():
    probe = {"ok": False, "stage": "login", "msg": "login failed"}
    assert _decode("probe", json.dumps({"kind": "object", "data": probe}).encode()) == probe
    financial = {"roe": "12.5"}
    assert _decode("financial_data", json.dumps({"kind": "object", "data": financial}).encode()) == financial


async def test_probe_tiny_timeout_raises_network_error_and_releases_slot():
    _assert_slots_free()
    with pytest.raises(NetworkError, match="超过 0.001 秒"):
        await run_baostock("probe", timeout=0.001)
    _assert_slots_free()


async def test_probe_cancel_releases_slot():
    _assert_slots_free()
    task = asyncio.create_task(run_baostock("probe", timeout=20.0))
    await asyncio.sleep(0)
    assert _SLOTS._value == 1, "取消前应已占用一个并发槽位"
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    _assert_slots_free()


async def test_repeated_cancel_reaps_worker_and_releases_slot():
    _assert_slots_free()
    task = asyncio.create_task(run_baostock("probe"))
    await asyncio.sleep(0)
    cancels = 0
    while not task.done():
        task.cancel()
        cancels += 1
        await asyncio.sleep(0)
    with pytest.raises(asyncio.CancelledError):
        await task
    assert cancels >= 2, "清理期间应收到连续取消"
    _assert_slots_free()


async def test_cleanup_reaps_real_process_under_repeated_cancel():
    proc = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(60)"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0,
    )
    communication = asyncio.create_task(asyncio.to_thread(proc.communicate, b""))
    try:
        async def finish():
            cleanup = asyncio.create_task(_cleanup_process(proc, communication))
            await _await_cleanup(cleanup)

        task = asyncio.create_task(finish())
        await asyncio.sleep(0)
        cancels = 0
        while not task.done():
            task.cancel()
            cancels += 1
            await asyncio.sleep(0)
        with pytest.raises(asyncio.CancelledError):
            await task
        assert cancels >= 2, "清理期间应收到连续取消"
        assert proc.poll() is not None, "重复取消后真实子进程应已被回收"
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
        await asyncio.gather(communication, return_exceptions=True)
