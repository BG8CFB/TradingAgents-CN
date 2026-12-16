"""工具层三态（success / no_data / error）与格式化的守卫测试。

真实 I/O：连 Docker 的真实 MongoDB（独立测试库），工具函数经生产同款
「to_thread + run_async 桥」路径调用（分析流水线的真实链路）。
补数状态归因（empty_read_failure）与校验器 / 格式化为纯函数直测。

integration 用例不依赖外部数据源：补数失败路径选「按需刷新不支持的域」
（basic_info，数据层固定回 failed，不发出网络请求）；「无记录」路径选
无 symbol 的市场级查询（不触发补数，库空即无记录）。
"""

import asyncio
import json

import pytest

from app.engine.orchestrator.workflow.validator import validate_analyst_prompt
from app.engine.tools.common.data_access import empty_read_failure
from app.engine.tools.datasources.sentiment import _render_news_sentiment
from app.engine.tools.common.format import format_result


# ============================================================
# 真实 I/O：read_with_refresh 契约 + 工具三态（integration）
# ============================================================


@pytest.fixture
async def tool_db(mongodb_available):
    """真实 MongoDB（独立测试库）+ 主循环注册：同步工具经 run_async 桥读取。

    生产链路 = uvicorn 主循环 + 工作线程 run_coroutine_threadsafe；测试以
    pytest-asyncio 循环为主循环、asyncio.to_thread 为工作线程复现同一链路。
    init_database 为生产入口（把 motor 句柄交给 storage 层）。
    """
    from app.core.async_utils import set_main_loop
    from app.core.database import close_database, init_database
    from app.data.storage.mongo.client import reset_client

    # pytest-asyncio 每测试新循环：先清 storage 层残留的旧 motor 客户端，
    # 否则本测试读到绑定已关闭循环的句柄（"Event loop is closed"）
    reset_client()
    await init_database()
    loop = asyncio.get_running_loop()
    set_main_loop(loop)
    yield
    set_main_loop(None)
    await close_database()
    reset_client()


def _sync_read(market, domain, **kwargs):
    """工作线程里执行同步工具函数（run_async 桥回主循环），复现生产链路。"""
    from app.engine.tools.common.data_access import read_with_refresh

    return read_with_refresh(market, domain, **kwargs)


@pytest.mark.integration
@pytest.mark.asyncio
async def test_read_with_refresh_raises_on_unknown_domain(tool_db):
    """读取失败必须上抛（未知数据域）：调用方据以回传 error 三态。

    修复前失败被吞成 None，与「成功但无数据」不可区分。
    """
    with pytest.raises(Exception):  # noqa: B017 - ValueError/DataUnavailableError 均为失败信号
        await asyncio.to_thread(_sync_read, "CN", "nonexistent_domain_xyz", symbol="000001")


@pytest.mark.integration
@pytest.mark.asyncio
async def test_read_with_refresh_returns_none_when_no_data(tool_db):
    """无 symbol 的市场级查询不触发补数；库空 → None（正常无记录信号）。

    样本刻意避开按股补数：带 symbol 的空库读取会发起真实数据源请求，
    结果随网络环境漂移（CI 上等满刷新超时），不适合做回归断言。
    """
    result = await asyncio.to_thread(
        _sync_read, "CN", "daily_quotes", start_date="1990-01-01", end_date="1990-01-31"
    )
    assert result is None


@pytest.mark.integration
@pytest.mark.asyncio
async def test_read_with_refresh_raises_when_refresh_failed(tool_db):
    """库空且补数失败（按需刷新不支持的域）→ 上抛带原因的异常。

    index_quotes 已注册读取但不支持按需刷新（refresh_service 固定回
    failed + 「按需刷新暂不支持该域」，不发出网络请求），是 failed 状态
    的确定性触发器。修复前该场景被折叠成 None → 工具层报「无记录，正常
    状态」，模型把故障当事实写进报告。
    """
    with pytest.raises(RuntimeError, match="按需刷新暂不支持该域") as excinfo:
        await asyncio.to_thread(_sync_read, "CN", "index_quotes", symbol="999999")
    assert "取数失败" in str(excinfo.value)


@pytest.mark.integration
@pytest.mark.asyncio
async def test_stock_data_tool_reports_error_on_read_failure(tool_db):
    """工具层：读取异常 → status=error 且带 error_code，不是 no_data。

    在主循环线程里直接调用同步工具，触发 run_async 桥的「禁止主循环内
    调用」守卫（真实异常路径，非 mock）——工具的 except 分支必须把它转成
    error 回传。read_with_refresh 库空补数失败的上抛（上一用例）与本用例
    的异常分支组合起来，即「补数失败 → 工具 error 带原因」的完整链路。
    """
    from app.core.async_utils import set_main_loop
    from app.engine.tools.datasources.market import get_stock_data

    set_main_loop(asyncio.get_running_loop())
    try:
        out = get_stock_data(symbol="000001.SZ", current_date="2024-01-31")
    finally:
        set_main_loop(None)
    parsed = json.loads(out)
    assert parsed["status"] == "error", parsed
    assert parsed["error_code"] == "DATA_FETCH_ERROR"
    assert parsed["data"]


@pytest.mark.integration
@pytest.mark.asyncio
async def test_dragon_tiger_market_query_no_record_is_no_data(tool_db):
    """全市场龙虎榜空结果 → no_data，文案用中性说法（不断言「正常状态」）。

    无 symbol 不触发补数，库空即无记录，结果确定。个股路径的 no_data
    依赖数据源对「该股当日无榜」的确认，不在 CI 里断言。
    """
    from app.engine.tools.datasources.china_market import get_dragon_tiger_inst

    out = await asyncio.to_thread(get_dragon_tiger_inst, trade_date="20990101")
    parsed = json.loads(out)
    assert parsed["status"] == "no_data", parsed
    assert "可能尚未同步" in parsed["suggestion"]
    assert "正常状态" not in parsed["suggestion"]


@pytest.mark.integration
@pytest.mark.asyncio
async def test_block_trade_market_query_no_record_is_no_data(tool_db):
    """全市场大宗交易空结果 → no_data + 中性文案（同上，不触发补数）。"""
    from app.engine.tools.datasources.china_market import get_block_trade

    out = await asyncio.to_thread(
        get_block_trade, start_date="19900101", end_date="19900131"
    )
    parsed = json.loads(out)
    assert parsed["status"] == "no_data", parsed
    assert "可能尚未同步" in parsed["suggestion"]
    assert "正常状态" not in parsed["suggestion"]


@pytest.mark.integration
@pytest.mark.asyncio
async def test_money_flow_market_query_no_record_is_no_data(tool_db):
    """市场级资金流向（无 symbol）→ 不触发补数，库空返回 no_data + 中性文案。"""
    from app.engine.tools.datasources.capital_flow import get_money_flow

    out = await asyncio.to_thread(
        get_money_flow, start_date="19900101", end_date="19900131", query_type="market"
    )
    parsed = json.loads(out)
    assert parsed["status"] == "no_data", parsed
    assert "可能尚未同步" in parsed["suggestion"]


# ============================================================
# 真实 I/O：capital_flow 读取异常 → error（run_async 桥守卫的真实异常路径）
# ============================================================


@pytest.mark.asyncio
async def test_money_flow_read_failure_returns_error():
    """get_money_flow 读取异常 → status=error 且带 error_code（不再吞成 no_data）。

    在主循环线程里直接调用同步工具触发 run_async 桥守卫（真实异常路径，
    非 mock）：修复前该异常被 capital_flow 的内层 except 吞掉只记日志，
    落到 no_data 且 error_code 丢失。
    """
    from app.core.async_utils import set_main_loop
    from app.engine.tools.datasources.capital_flow import get_money_flow

    set_main_loop(asyncio.get_running_loop())
    try:
        out = get_money_flow(start_date="20240101", end_date="20240131", symbol="000001")
    finally:
        set_main_loop(None)
    parsed = json.loads(out)
    assert parsed["status"] == "error", parsed
    assert parsed["error_code"] == "DATA_FETCH_ERROR"
    assert parsed["data"]


@pytest.mark.asyncio
async def test_margin_trade_read_failure_returns_error():
    """get_margin_trade 读取异常 → status=error 且带 error_code（不再吞成 no_data）。"""
    from app.core.async_utils import set_main_loop
    from app.engine.tools.datasources.capital_flow import get_margin_trade

    set_main_loop(asyncio.get_running_loop())
    try:
        out = get_margin_trade(data_type="margin", start_date="20240101", end_date="20240131", symbol="000001")
    finally:
        set_main_loop(None)
    parsed = json.loads(out)
    assert parsed["status"] == "error", parsed
    assert parsed["error_code"] == "DATA_FETCH_ERROR"
    assert parsed["data"]


# ============================================================
# 纯函数：补数状态归因（empty_read_failure）
# ============================================================


class TestEmptyReadFailure:
    def test_failed_with_reason(self):
        reason = empty_read_failure({"status": "failed", "error": "所有数据源失败: 令牌无效"})
        assert reason and "令牌无效" in reason

    def test_failed_without_reason_uses_default(self):
        assert "所有数据源失败" in empty_read_failure({"status": "failed", "error": None})

    def test_timeout(self):
        assert "超时" in empty_read_failure({"status": "timeout", "error": "超时 (30s)"})

    def test_skipped_with_lock_reason(self):
        assert "另一刷新正在进行" in empty_read_failure({"status": "skipped", "error": "另一刷新正在进行"})

    def test_skipped_without_reason(self):
        """interface 在刷新服务未返回该域结果时回 skipped 且 error 为 None。"""
        assert "未完成补数" in empty_read_failure({"status": "skipped", "error": None})

    def test_refreshed_but_still_empty(self):
        reason = empty_read_failure({"status": "refreshed", "record_count": 42, "error": None})
        assert reason and "补数后仍读不到数据" in reason and "42" in reason

    def test_no_data_and_fresh_are_normal(self):
        assert empty_read_failure({"status": "no_data", "error": None}) is None
        assert empty_read_failure({"status": "fresh", "error": None}) is None

    def test_none_and_unknown_status_are_normal(self):
        assert empty_read_failure(None) is None
        assert empty_read_failure({"status": "pending", "error": None}) is None


# ============================================================
# 纯函数：情绪工具的新闻段（_render_news_sentiment）
# ============================================================


class TestNewsSentimentSection:
    """取数失败与无记录互斥。

    同一段里并列「获取失败」和「无记录」时，模型无从判断该不该信「没有新闻」，
    预加载分类也会因为标题后两行里有无记录文案而记成「预加载成功」。
    """

    @staticmethod
    def _news(*sentiments):
        return [{"sentiment": s, "source": "akshare"} for s in sentiments]

    def test_fetch_failure_yields_only_failure_section(self):
        def fetch_boom():
            raise RuntimeError("CN/news 取数失败")

        text = _render_news_sentiment("000001", "2026-12-04", "A股", fetch_boom)

        assert text == "## 新闻舆情情绪\n获取失败: CN/news 取数失败"
        assert "无记录" not in text

    def test_empty_news_yields_only_no_record_section(self):
        text = _render_news_sentiment("000001", "2026-12-04", "A股", list)

        assert text == "## 新闻舆情情绪\n无记录：该股无新闻数据，无法统计情绪（无新闻属正常状态，非接口故障）"
        assert "获取失败" not in text

    def test_counts_and_score(self):
        # 没有标签或标签不在正面 / 负面之列的都按中性计
        news = self._news("positive", "positive", "negative", None, "unexpected-label")

        text = _render_news_sentiment("000001", "2026-12-04", "A股", lambda: news)

        assert "- 正面: 2 条" in text
        assert "- 负面: 1 条" in text
        assert "- 中性: 2 条" in text
        assert "(评分: 0.20, 置信度: 低)" in text
        # 评分恰好在乐观阈值上：不高于阈值就不算乐观
        assert "市场情绪: 中性" in text

    def test_mood_and_confidence_thresholds(self):
        optimistic = self._news(*(["positive"] * 8), "negative")  # 评分 0.78，共 9 条
        bearish = self._news("positive", *(["negative"] * 11))  # 评分 -0.83，共 12 条

        def render(news):
            return _render_news_sentiment("000001", "2026-12-04", "A股", lambda: news)

        bull_text, bear_text = render(optimistic), render(bearish)

        assert "市场情绪: 乐观" in bull_text and "置信度: 低" in bull_text
        assert "市场情绪: 悲观" in bear_text and "置信度: 高" in bear_text


# ============================================================
# 纯函数：种子提示词约束（validate_analyst_prompt）
# ============================================================


class TestValidateAnalystPrompt:
    def test_template_with_concrete_stats_rejected(self):
        spec = {
            "slug": "s",
            "roleDefinition": "分析模板：\n```\n历史回测样本：1327次（含23例退市股），置信度95%\n```",
        }
        errors = validate_analyst_prompt(spec)
        assert errors and "统计值" in errors[0]

    def test_template_with_decimal_percentage_rejected(self):
        """小数形态的置信度（95.5%）同样不得漏报。"""
        spec = {
            "slug": "s",
            "roleDefinition": "分析模板：\n```\n置信度95.5%，次日上涨概率58.3%\n```",
        }
        errors = validate_analyst_prompt(spec)
        assert errors and "95.5%" in errors[0]

    def test_template_with_placeholders_accepted(self):
        spec = {
            "slug": "s",
            "roleDefinition": "分析模板：\n```\n历史回测样本：[X]次（含[X]例退市股）\n概率优势：[X]%\n```",
        }
        assert validate_analyst_prompt(spec) == []

    def test_body_stat_claims_rejected(self):
        """正文（代码块外）的无依据统计断言同样被拦截。"""
        samples = [
            "分析结论：次日上涨概率 68%。",
            "模板：历史回测准确率：75%。",
            "统计：该形态胜率 60%。",
            "规则：回测样本≥1000次才可信。",
            "预期波动+3%~+5%，建议关注。",
        ]
        for text in samples:
            spec = {"slug": "s", "roleDefinition": text}
            errors = validate_analyst_prompt(spec)
            assert errors, text
            assert "统计值" in errors[0]

    def test_rule_thresholds_in_body_accepted(self):
        """合法规则阈值（涨幅/量比/均线/涨跌停/回踩比例）不含统计语境，放行。"""
        spec = {
            "slug": "s",
            "roleDefinition": (
                "规则：涨幅≥3% 且量比>2 且站上5日均线；涨停 10% 为上限；"
                "回调深度浅（回撤前期涨幅 1/3-1/2 内）；随后缩量回测支撑位。"
            ),
        }
        assert validate_analyst_prompt(spec) == []

    def test_current_seed_file_passes(self):
        """仓库种子全部 14 个 roleDefinition 必须通过全文约束（已清洗无残留）。"""
        import json as _json
        from pathlib import Path

        seeds = _json.loads(
            (Path(__file__).parents[2] / "config" / "seeds" / "agents.json").read_text(encoding="utf-8")
        )
        assert len(seeds["agents"]) >= 14
        for entry in seeds["agents"]:
            errors = validate_analyst_prompt(entry["spec"])
            assert errors == [], (entry["spec"].get("slug"), errors)

    def test_cleaned_seed_removes_audit_phrases(self):
        """审计 §2.2 点名的问题表述不得残留在种子正文中。"""
        import json as _json
        from pathlib import Path

        seeds = _json.loads(
            (Path(__file__).parents[2] / "config" / "seeds" / "agents.json").read_text(encoding="utf-8")
        )
        by_slug = {entry["spec"]["slug"]: entry["spec"]["roleDefinition"] for entry in seeds["agents"]}
        forbidden = {
            "china-market-analyst": ["次日高开概率高", "高开概率X%", "预期补涨5-10%"],
            "market-analyst": ["历史回测准确率", "拉升概率大增"],
            "social-media-analyst": ["价格预测必须给出历史回测准确率", "历史回测准确率"],
            "short-term-capital-analyst": ["次日高开概率大", "确认为真实吸筹", "建立历史胜率数据库", "次日高开低走概率显著上升"],
            "financial-news-analyst": ["预期波动+3%~+5%", "预期股价波动超过±5%"],
        }
        for slug, phrases in forbidden.items():
            for phrase in phrases:
                assert phrase not in by_slug[slug], (slug, phrase)


# ============================================================
# 纯函数：format_result（NaN / 元数据列 / NaT）
# ============================================================


class TestFormatResult:
    def test_nan_and_none_render_as_empty(self):
        rows = [
            {"trade_date": "2024-01-02", "close": 10.0, "volume": float("nan")},
            {"trade_date": "2024-01-03", "close": None, "volume": 1000.0},
        ]
        out = format_result(rows, "T")
        assert "nan" not in out and "None" not in out
        assert "2024-01-02" in out

    def test_nat_and_pd_na_render_as_empty(self):
        """datetime64 列缺失值（pd.NaT / pd.NA）不得输出字面量。"""
        import pandas as pd

        df = pd.DataFrame(
            {
                "trade_date": pd.to_datetime(["2024-01-02", None]),
                "close": [10.0, 10.5],
                "tag": pd.array(["a", None], dtype="string"),
            }
        )
        out = format_result(df, "T")
        assert "NaT" not in out and "<NA>" not in out
        assert "2024-01-02" in out

    def test_constant_metadata_columns_hoisted(self):
        """全表同值的元数据列（symbol/data_source）提出表体，值保留在标题下。"""
        rows = [
            {"symbol": "000001", "data_source": "tushare", "trade_date": "2024-01-02", "close": 10.0},
            {"symbol": "000001", "data_source": "tushare", "trade_date": "2024-01-03", "close": 10.5},
        ]
        out = format_result(rows, "T")
        assert "**symbol**: 000001" in out
        assert "**data_source**: tushare" in out
        header_line = [ln for ln in out.splitlines() if ln.startswith("| trade_date")][0]
        assert "symbol" not in header_line  # 元数据列不再逐行重复

    def test_varying_metadata_column_stays_in_table(self):
        """元数据列取值不同（多 symbol 混装）时保留在表内，信息不丢失。"""
        rows = [
            {"symbol": "000001", "trade_date": "2024-01-02", "close": 10.0},
            {"symbol": "600519", "trade_date": "2024-01-02", "close": 1700.0},
        ]
        out = format_result(rows, "T")
        header_line = [ln for ln in out.splitlines() if ln.startswith("| symbol")][0]
        assert "close" in header_line
        assert "000001" in out and "600519" in out

    def test_all_metadata_columns_only_keeps_table(self):
        """全部列都是同值元数据时保持原表格形态（不产出空表）。"""
        rows = [{"symbol": "000001", "market": "CN"}]
        out = format_result(rows, "T")
        assert "| symbol" in out and "000001" in out

    def test_daily_quotes_projection_keeps_template_columns(self):
        """预注入投影列必须覆盖模板引用的业务列（换手率/昨收）。"""
        from app.engine.tools.datasources.registry import get_spec_by_id

        spec = get_spec_by_id("daily_quotes")
        cols = spec.inject_args["columns"]
        assert "turnover_rate" in cols and "pre_close" in cols
