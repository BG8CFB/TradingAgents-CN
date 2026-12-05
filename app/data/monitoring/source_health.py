"""数据源健康度监控 — 记录调用结果、统计成功率、定期刷入 MongoDB。"""

import logging
import threading
import time
from collections import deque
from datetime import datetime, timezone
from typing import Deque, Dict, List, Optional, Tuple

from app.data.storage.mongo.repositories.metadata_repo import MetadataRepo

logger = logging.getLogger(__name__)

# 滑动窗口长度（秒）：success_rate_1h / avg_latency_1h 反映最近 1 小时的真实窗口
_WINDOW_SECONDS = 3600
# 单 key 最多保留多少条事件，避免极端流量下内存膨胀
_MAX_EVENTS_PER_KEY = 10000


class SourceHealthMonitor:
    """数据源健康度统计。"""

    _instance = None
    _lock = threading.Lock()

    def __new__(cls):
        with cls._lock:
            if cls._instance is None:
                cls._instance = super().__new__(cls)
                cls._instance._initialized = False
            return cls._instance

    def __init__(self):
        if self._initialized:
            return
        self._initialized = True
        self._stats: Dict[str, Dict] = {}
        # 滑动窗口事件：(market, source, domain) → deque[(ts, success, latency_ms)]
        self._events: Dict[str, Deque[Tuple[float, bool, int]]] = {}
        self._stats_lock = threading.Lock()
        self._repo = MetadataRepo()
        self._flush_interval = 30
        self._flush_thread: Optional[threading.Thread] = None
        self._running = False

    def start(self):
        """启动定期刷入线程。"""
        self._running = True
        self._flush_thread = threading.Thread(target=self._flush_loop, daemon=True)
        self._flush_thread.start()
        logger.info("健康监控已启动")

    def stop(self):
        self._running = False
        self._flush_to_mongo()

    def record_call(
        self,
        market: str,
        source: str,
        domain: str,
        success: bool,
        latency_ms: int = 0,
        error: Optional[str] = None,
        circuit_state: str = "closed",
        no_data: bool = False,
    ):
        """记录一次数据源调用。

        no_data=True 表示业务性空结果（源正常、该标的在此域无记录）：单独
        计数，不计成功也不计失败——稀疏域（两融/龙虎榜/大宗…）逐标的遍历
        天然大量空结果，计入失败会拖垮成功率与域健康判定。
        """
        key = f"{market}:{source}:{domain}"
        now = time.time()
        with self._stats_lock:
            if key not in self._stats:
                self._stats[key] = {
                    "market": market,
                    "data_source": source,
                    "domain": domain,
                    "success_count": 0,
                    "failure_count": 0,
                    "no_data_count": 0,
                    "total_latency_ms": 0,
                    "call_count": 0,
                    "last_success_at": None,
                    "last_failure_at": None,
                    "last_error": None,
                    "consecutive_failures": 0,
                    "circuit_state": "closed",
                }
                self._events[key] = deque(maxlen=_MAX_EVENTS_PER_KEY)

            s = self._stats[key]
            s["call_count"] += 1
            s["total_latency_ms"] += latency_ms
            s["circuit_state"] = circuit_state
            if circuit_state == "open":
                s["open_count"] = s.get("open_count", 0) + 1

            if no_data:
                s["no_data_count"] = s.get("no_data_count", 0) + 1
            elif success:
                s["success_count"] += 1
                s["last_success_at"] = datetime.now(timezone.utc).isoformat()
                s["consecutive_failures"] = 0
            else:
                s["failure_count"] += 1
                s["last_failure_at"] = datetime.now(timezone.utc).isoformat()
                s["consecutive_failures"] = s.get("consecutive_failures", 0) + 1
                if error:
                    s["last_error"] = error

            events = self._events[key]
            events.append((now, "no_data" if no_data else ("success" if success else "failure"), latency_ms))
            # 摊销清理：丢弃窗口外的事件，避免下一次 compute 时 O(N) 扫描
            cutoff = now - _WINDOW_SECONDS
            while events and events[0][0] < cutoff:
                events.popleft()

    def mark_circuit_closed(self, market: str, source: str, domain: str) -> None:
        """运维重置熔断后的内存标记同步。

        单独存在的意义：reset 端点重置的 (market, source, domain) 可能
        在内存 _stats 中不存在（如进程刚重启），此时 get_health 返回
        None 属正常——调用方应直接更新 Mongo 快照，不必依赖内存。
        本方法只负责已存在条目的 circuit_state 字段纠正，防止后续
        30s flush 线程用内存里的旧 open 值覆盖运维重置结果。
        """
        key = f"{market}:{source}:{domain}"
        with self._stats_lock:
            if key in self._stats:
                self._stats[key]["circuit_state"] = "closed"

    def get_health(self, market: str, source: str, domain: str) -> Optional[Dict]:
        """获取健康度数据。"""
        key = f"{market}:{source}:{domain}"
        # M3 修复：在锁内获取 stats 和 events 的快照副本，
        # 避免 _compute_health 遍历 events deque 时被 record_call 的
        # popleft 并发修改导致竞态。
        with self._stats_lock:
            stats = self._stats.get(key)
            if not stats:
                return None
            stats_copy = dict(stats)
            events_copy = list(self._events.get(key, ()))
        return self._compute_health(stats_copy, events_copy)

    def get_all_health(self, market: Optional[str] = None) -> List[Dict]:
        """获取所有健康度数据。"""
        results = []
        # M3 修复：在锁内统一获取所有 key 的快照，避免遍历 _stats 期间
        # record_call 并发修改导致 RuntimeError（dictionary changed size）。
        with self._stats_lock:
            snapshots = []
            for key, stats in self._stats.items():
                if market and stats["market"] != market:
                    continue
                snapshots.append((dict(stats), list(self._events.get(key, ()))))
        for stats_copy, events_copy in snapshots:
            results.append(self._compute_health(stats_copy, events_copy))
        return results

    def _compute_health(self, stats: Dict, events: list) -> Dict:
        """根据 stats 快照和 events 快照计算健康度。

        Args:
            stats: stats dict 的浅拷贝（调用方在 _stats_lock 内获取）。
            events: events deque 的 list 快照（调用方在 _stats_lock 内获取）。
        """
        total = stats["success_count"] + stats["failure_count"]
        success_rate = stats["success_count"] / total if total > 0 else 0.0
        avg_latency = (
            stats["total_latency_ms"] / stats["call_count"]
            if stats["call_count"] > 0
            else 0
        )

        # 真实滑动窗口：扫描最近 _WINDOW_SECONDS 内的事件，计算窗口内成功率与
        # 平均延迟。no_data 事件既不算成功也不算失败，不进成功率分母；窗口内
        # 没有成败样本（全是 no_data 或无事件）时窗口指标为 None 而非 0——
        # 0 会被域健康（core/health.py）回落累计样本后误判成 unhealthy，
        # None 则正确表达「窗口内无成败结论」
        window_success = 0
        window_total = 0
        window_latency_sum = 0
        window_no_data = 0
        if events:
            now = time.time()
            cutoff = now - _WINDOW_SECONDS
            for ts, outcome, lat in events:
                if ts >= cutoff:
                    if outcome == "no_data":
                        window_no_data += 1
                        continue
                    window_total += 1
                    window_latency_sum += lat
                    if outcome == "success":
                        window_success += 1
        success_rate_1h = (
            window_success / window_total if window_total > 0 else None
        )
        avg_latency_1h = (
            window_latency_sum / window_total if window_total > 0 else None
        )

        return {
            "market": stats["market"],
            # data_source 为标准键；兼容期同步保留 legacy source 别名：
            # 内存路径（interface.get_source_health 回退分支）不经仓储投影，
            # 仍读 source 的消费方（core/health.py、sync/base_sync_service）依赖它
            "data_source": stats["data_source"],
            "source": stats["data_source"],
            "domain": stats["domain"],
            "circuit_state": stats.get("circuit_state", "closed"),
            "success_rate": round(success_rate, 4),
            "success_rate_1h": (
                round(success_rate_1h, 4) if success_rate_1h is not None else None
            ),
            "success_rate_total": round(success_rate, 4),
            "success_count": stats["success_count"],
            "failure_count": stats["failure_count"],
            "no_data_count": stats.get("no_data_count", 0),
            "no_data_count_1h": window_no_data,
            "avg_latency_ms": round(avg_latency, 1),
            "avg_latency_1h": (
                round(avg_latency_1h, 1) if avg_latency_1h is not None else None
            ),
            "avg_latency_total": round(avg_latency, 1),
            "total_calls": stats["call_count"],
            "total_calls_1h": window_total,
            "consecutive_failures": stats.get("consecutive_failures", 0),
            "open_count": stats.get("open_count", 0),
            "last_success_at": stats["last_success_at"],
            "last_failure_at": stats["last_failure_at"],
            "last_error": stats["last_error"],
        }

    def _flush_loop(self):
        while self._running:
            time.sleep(self._flush_interval)
            try:
                self._flush_to_mongo()
            except Exception as e:
                logger.error(f"健康度刷入失败: {e}", exc_info=True)

    def _flush_to_mongo(self):
        """将内存统计刷入 MongoDB。

        使用 run_async 确保在 uvicorn 主事件循环中执行 Motor 操作，
        避免后台线程中 asyncio.run() 创建新循环导致 Motor 报错。
        """
        if not self._stats:
            return

        async def _do_flush():
            # M3 修复：在锁内获取所有 stats 和 events 的快照副本，
            # 避免 _compute_health 遍历 events 时被 record_call 并发修改。
            with self._stats_lock:
                snapshots = [
                    (dict(s), list(self._events.get(k, ())))
                    for k, s in self._stats.items()
                ]
            for stats_copy, events_copy in snapshots:
                health = self._compute_health(stats_copy, events_copy)
                try:
                    await self._repo.upsert_health(
                        stats_copy["market"],
                        stats_copy["data_source"],
                        stats_copy["domain"],
                        health,
                    )
                except Exception as e:
                    logger.debug(f"刷入健康度失败: {e}")

        try:
            from app.core.async_utils import run_async, get_main_loop

            main_loop = get_main_loop()
            # 主循环未运行（启动前/关闭中/热重载），跳过刷入避免 Motor 循环冲突
            if main_loop is None or not main_loop.is_running():
                return
            run_async(_do_flush())
        except Exception as e:
            logger.debug(f"健康度刷入失败: {e}")
