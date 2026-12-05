"""熔断器 — 按 source × market × domain 粒度隔离故障。

键维度说明：market 缺省为 ""（历史两段键），跨市场同名源（如 akshare
曾同时服务 CN/HK）互不传染；显式传入 market 的调用方（fallback_router）
获得三段键隔离。

冷却阶梯支持按数据源配置（从 source_limits.yaml 读取）：
- 每个源可独立设置 ``circuit_initial_cooldown`` 与 ``circuit_max_cooldown``
- 阶梯自动从 initial → max 生成（3 档：initial、initial*2、max）
- 未配置的源回退到全局默认 [60, 120, 300, 600]
- 错误类型倍率继续叠加（1x ~ 5x），封顶 3600s
"""

import logging
import threading
import time
from typing import Dict, List, Optional, Tuple

from app.data.schema.base.enums import CircuitState
from app.data.sources.base.error_codes import DataErrorCode

logger = logging.getLogger(__name__)

FAILURE_THRESHOLD = 3
WINDOW_SECONDS = 300
# 全局默认冷却阶梯（向后兼容旧测试与未配置源）
COOLDOWN_STEPS: List[int] = [60, 120, 300, 600]
# half-open 探测请求挂起超过该时长视为卡死，允许新探测通过
_HALF_OPEN_PROBE_TIMEOUT = 60.0
# 单源冷却时间绝对上限
_ABSOLUTE_MAX_COOLDOWN = 3600

_ERROR_COOLDOWN_MULTIPLIERS = {
    DataErrorCode.RATE_LIMITED: 2,
    DataErrorCode.AUTH_FAILED: 5,
    DataErrorCode.TOKEN_INVALID: 5,
    DataErrorCode.NETWORK_TIMEOUT: 1,
    DataErrorCode.CONNECTION_ERROR: 1,
    DataErrorCode.SERVICE_UNAVAILABLE: 1.5,  # 上游 5xx 短暂故障，与 SERVER_ERROR 同档
    DataErrorCode.SERVER_ERROR: 1.5,
    DataErrorCode.DATA_INVALID: 1,
    DataErrorCode.INSUFFICIENT_CREDITS: 5,
}

# 业务性「空结果 / 标的不存在 / 源不支持该域」不是源故障，一律不计入失败、不熔断。
# 逐标的遍历的域（两融 / 龙虎榜 / 资金流 / 大宗…）天然只有部分标的有数据，
# 若把空结果计入失败，连续 FAILURE_THRESHOLD 次空结果就会打开熔断，
# 同域后续标的被整体短路 —— 表现为「SYNC_SUCCESS 但只入库标的表开头几百只」。
_NON_FAILURE_CODES = {
    DataErrorCode.EMPTY_RESULT,
    DataErrorCode.SYMBOL_NOT_FOUND,
    DataErrorCode.NOT_SUPPORTED,
}


def _build_cooldown_steps(initial: int, max_cooldown: int) -> List[int]:
    """根据 initial 与 max 生成单调递增的三档冷却阶梯。

    阶梯含义：第 1 次熔断用 initial，第 2 次用 initial*2，
    第 3 次及以后直接用 max_cooldown。
    """
    initial = max(1, int(initial))
    max_cooldown = max(initial, int(max_cooldown))
    mid = min(initial * 2, max_cooldown)
    return [initial, mid, max_cooldown]


def load_source_cooldown_config() -> Dict[str, List[int]]:
    """从 source_limits.yaml 读取每个源的冷却阶梯。

    YAML 字段（由本文档熔断参数表维护）：
        circuit_initial_cooldown: 初始冷却秒数
        circuit_max_cooldown:     最大冷却秒数

    Returns:
        dict[source_name -> [initial, mid, max]]，读取失败或未配置返回空 dict。
    """
    try:
        from app.data.config import load_yaml
        limits_config = load_yaml("source_limits.yaml")
    except Exception as e:
        logger.warning(f"加载熔断冷却配置失败，使用默认阶梯: {e}")
        return {}

    result: Dict[str, List[int]] = {}
    for source, cfg in limits_config.items():
        if not isinstance(cfg, dict):
            continue
        initial = cfg.get("circuit_initial_cooldown")
        max_cd = cfg.get("circuit_max_cooldown")
        if initial is None or max_cd is None:
            continue
        result[source] = _build_cooldown_steps(int(initial), int(max_cd))
    return result


class CircuitBreaker:
    """三态熔断器: Closed → Open → HalfOpen。

    可选传入 ``source_cooldown_config`` 按 source 定制冷却阶梯，
    未提供时通过 :func:`load_source_cooldown_config` 自动加载，
    加载失败或源缺失则回退到 :data:`COOLDOWN_STEPS`。
    """

    def __init__(self, source_cooldown_config: Optional[Dict[str, List[int]]] = None):
        self._states: Dict[Tuple[str, str, str], dict] = {}
        self._lock = threading.Lock()
        # 记录探测开始时间戳；超时未回调则视为卡死，允许新探测
        self._half_open_probing: Dict[Tuple[str, str, str], float] = {}
        # 当前在途探测的令牌（调用链身份）：授予探测时递增发放，回调
        # （record_failure 豁免分支 / clear_probe）只有令牌匹配才允许清理
        # 该探测——防止更早发出、晚到的旧请求误清别人的探测标记后放出
        # 第二个并发探测。0 不是合法令牌（acquire_permission 用 0 表示
        # Closed 态常规放行、无探测义务）。
        self._probe_granted: Dict[Tuple[str, str, str], int] = {}
        self._probe_token_seq = 0
        # 按 source 定制的冷却阶梯；None 表示未启用定制，使用全局默认
        if source_cooldown_config is None:
            try:
                source_cooldown_config = load_source_cooldown_config()
            except Exception as e:
                logger.warning(f"熔断冷却配置加载失败，全部源使用默认阶梯: {e}")
                source_cooldown_config = {}
        self._source_steps: Dict[str, List[int]] = source_cooldown_config or {}

    def _get_steps(self, source: str) -> List[int]:
        """返回该 source 应使用的冷却阶梯。"""
        return self._source_steps.get(source) or COOLDOWN_STEPS

    def _get_state(self, source: str, domain: str = "", market: str = "") -> dict:
        key = (source, domain, market)
        if key not in self._states:
            steps = self._get_steps(source)
            self._states[key] = {
                "state": CircuitState.CLOSED,
                "failures": [],
                "trip_count": 0,
                "opened_at": 0,
                "cooldown": steps[0],
                "last_success": 0,
            }
        return self._states[key]

    def acquire_permission(
        self, source: str, domain: str = "", market: str = ""
    ) -> Optional[int]:
        """熔断检查 + 半开探测许可获取。

        Returns:
            None — 请求应被拒绝（熔断打开且未到冷却、或已有别的调用链持有
            在途探测）。
            0 — 熔断器 Closed，常规放行（本链无探测义务）。
            正整数 — 半开探测令牌：本链是当前唯一探测，结束时必须经
            record_success / record_failure / clear_probe（带令牌）回报，
            否则应调 clear_probe 清理（外层超时取消路径由 fetch_source 的
            finally 兜底）。

        同一调用链内需要多次熔断检查时，持有首次返回的令牌跳过后续检查
        （探测链的许可不因别的调用链触发跳闸而失效——半开探测的意义就是
        验证源是否恢复）。
        """
        with self._lock:
            state = self._get_state(source, domain, market)
            key = (source, domain, market)

            if state["state"] == CircuitState.CLOSED:
                return 0

            if state["state"] == CircuitState.OPEN:
                elapsed = time.time() - state["opened_at"]
                if elapsed >= state["cooldown"]:
                    state["state"] = CircuitState.HALF_OPEN
                    logger.info(f"熔断器半开: {source}/{domain}")
                    # 落入下方 HALF_OPEN 的授予逻辑
                else:
                    return None

            # HALF_OPEN：无在途探测或探测已超时 → 授予新探测令牌；否则拒绝
            probe_started = self._half_open_probing.get(key)
            if probe_started is not None and (time.time() - probe_started) < _HALF_OPEN_PROBE_TIMEOUT:
                return None  # 已有探测请求在执行且未超时，拒绝新请求
            self._probe_token_seq += 1
            self._half_open_probing[key] = time.time()
            self._probe_granted[key] = self._probe_token_seq
            return self._probe_token_seq

    def is_open(self, source: str, domain: str = "", market: str = "") -> bool:
        """判断熔断器是否打开（请求应被拒绝）。

        半开态下无在途探测时，本调用即授予探测并放行（返回 False）；
        探测在途期间对后续调用返回 True。同一调用链需要多次检查时请改用
        :meth:`acquire_permission` 持有令牌，避免把「自己是刚获准的探测」
        误判成「已有别人的探测在途」。
        """
        return self.acquire_permission(source, domain, market) is None

    def get_state(self, source: str, domain: str = "", market: str = "") -> CircuitState:
        with self._lock:
            return self._get_state(source, domain, market)["state"]

    def record_success(self, source: str, domain: str = "", market: str = "") -> None:
        with self._lock:
            state = self._get_state(source, domain, market)
            state["state"] = CircuitState.CLOSED
            state["failures"] = []
            state["last_success"] = time.time()
            state["trip_count"] = max(0, state["trip_count"] - 1)
            self._half_open_probing.pop((source, domain, market), None)
            self._probe_granted.pop((source, domain, market), None)

    def record_failure(
        self,
        source: str,
        domain: str = "",
        error_code: Optional[DataErrorCode] = None,
        market: str = "",
        probe_token: Optional[int] = None,
    ) -> None:
        """记录一次失败。

        参数顺序保持旧位置语义 ``(source, domain, error_code)``；
        market 为新增关键字参数（缺省 "" 表示历史两段键）。

        Args:
            probe_token: 调用链的探测令牌（fetch_source 传入）。0 表示本链
                不是探测（如熔断跳闸前发出、晚到的旧请求），不得清理在途
                探测的标记；正数且与当前授予一致时才清理。None（未指明，
                兼容旧调用/测试）视为可能来自探测链，照旧清理。
        """
        # 业务性空结果（该标的/该日无数据、源不支持该域）不算源故障：不计失败、不熔断。
        # 但半开探测的生命周期必须正常终止：探测请求返回豁免类结果是「无结论」，
        # 需清掉探测标记并保持半开，让下一个请求成为新探测——否则 _probe_granted
        # 永久残留，is_open() 对该 key 恒返回 False，熔断器被永久禁用。
        # 清理有令牌门槛：只有持有当前探测令牌的调用链才能终结这次探测。
        if error_code in _NON_FAILURE_CODES:
            key = (source, domain, market)
            with self._lock:
                if probe_token is not None and probe_token <= 0:
                    return  # 非探测链（Closed 态放行的常规请求）：无权清理在途探测
                if probe_token is not None and self._probe_granted.get(key) != probe_token:
                    return  # 令牌已过期/被轮换（探测超时后新探测已发出）
                if key in self._probe_granted or key in self._half_open_probing:
                    self._half_open_probing.pop(key, None)
                    self._probe_granted.pop(key, None)
            return
        with self._lock:
            state = self._get_state(source, domain, market)
            now = time.time()

            state["failures"] = [t for t in state["failures"] if now - t < WINDOW_SECONDS]
            state["failures"].append(now)

            if state["state"] == CircuitState.HALF_OPEN:
                self._trip(source, domain, market, error_code)
                return

            if len(state["failures"]) >= FAILURE_THRESHOLD:
                self._trip(source, domain, market, error_code)

    def _trip(self, source: str, domain: str, market: str, error_code: Optional[DataErrorCode] = None) -> None:
        """触发熔断。注意：必须在 self._lock 内调用（由 record_failure 持有锁）。"""
        state = self._get_state(source, domain, market)
        steps = self._get_steps(source)
        state["state"] = CircuitState.OPEN
        state["opened_at"] = time.time()
        state["trip_count"] += 1
        # 跳闸即切断：OPEN 态不得残留探测许可，否则 is_open() 恒放行、熔断失效
        key = (source, domain, market)
        self._half_open_probing.pop(key, None)
        self._probe_granted.pop(key, None)

        idx = min(state["trip_count"] - 1, len(steps) - 1)
        base_cooldown = steps[idx]
        multiplier = _ERROR_COOLDOWN_MULTIPLIERS.get(error_code, 1)
        # 上限取该源阶梯最大值与全局绝对上限的较小者（保底不超过 1 小时）
        source_cap = steps[-1]
        cap = min(source_cap, _ABSOLUTE_MAX_COOLDOWN)
        state["cooldown"] = min(int(base_cooldown * multiplier), cap)

        logger.warning(f"熔断器打开: {source}/{market}/{domain}, 冷却 {state['cooldown']}s (错误: {error_code})")

    def clear_probe(
        self, source: str, domain: str = "", market: str = "",
        probe_token: Optional[int] = None,
    ) -> None:
        """清除探测标记（不改变熔断状态）。

        当 fallback_router 获得探测许可后走了不向熔断器回报的退出路径
        （provider 获取失败、批量模式不支持、请求被外层超时取消等），
        需调用本方法清除探测标记，否则 ``_probe_granted`` 残留会使
        ``acquire_permission`` 持续拒绝新探测（或旧实现的恒放行），
        半开状态跨冷却周期不自愈。

        Args:
            probe_token: 调用链令牌。正数且与当前授予一致（或未指明）才清理；
                0 或不匹配的令牌不清理别人的探测。两个标记
                （``_probe_granted`` / ``_half_open_probing``）一并清除，
                只清许可不清时间戳会让「探测在途」判定多挂 60 秒。
        """
        with self._lock:
            key = (source, domain, market)
            if probe_token is not None and self._probe_granted.get(key) != probe_token:
                return
            self._probe_granted.pop(key, None)
            self._half_open_probing.pop(key, None)

    def get_trip_count(self, source: str, domain: str = "", market: str = "") -> int:
        """获取熔断器跳闸次数。"""
        with self._lock:
            return self._get_state(source, domain, market).get("trip_count", 0)

    def reset(self, source: str, domain: str = "", market: str = "") -> None:
        """手动重置熔断器到 Closed 状态（含探测标记，防止残留许可禁用熔断）。"""
        with self._lock:
            state = self._get_state(source, domain, market)
            steps = self._get_steps(source)
            state["state"] = CircuitState.CLOSED
            state["failures"] = []
            state["trip_count"] = 0
            state["opened_at"] = 0
            state["cooldown"] = steps[0]
            key = (source, domain, market)
            self._half_open_probing.pop(key, None)
            self._probe_granted.pop(key, None)
            logger.info(f"熔断器已重置: {source}/{market}/{domain}")
