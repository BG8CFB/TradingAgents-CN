"""通过真实登录用户和独立 MongoDB 验证筛选策略、附加条件及运行快照。"""

import pytest

from app.data.storage.mongo.repositories.factor_scores_repo import FactorScoresRepo

pytestmark = pytest.mark.requires_db


@pytest.fixture
async def strategy_rows(isolated_mongo_db):
    """同一交易日三只股票中两只命中放量突破，其中一只属于银行业。"""
    count = await FactorScoresRepo().upsert_many(
        [
            {
                "symbol": "TESTR001",
                "trade_date": "2026-09-11",
                "name": "甲",
                "industry": "银行",
                "bias_ma20": 3.0,
                "turnover_amp": 2.0,
                "macd_golden_days": 3,
                "main_inflow_5d": 1e8,
                "score_short_term": 95.0,
                "score_balanced": 80.0,
                "score_value": 40.0,
                "ret_5d": 5.0,
            },
            {
                "symbol": "TESTR002",
                "trade_date": "2026-09-11",
                "name": "乙",
                "industry": "医药",
                "bias_ma20": 1.0,
                "turnover_amp": 1.6,
                "macd_golden_days": 2,
                "main_inflow_5d": 5e7,
                "score_short_term": 88.0,
                "score_balanced": 70.0,
                "score_value": 50.0,
                "ret_5d": 2.0,
            },
            {
                "symbol": "TESTR003",
                "trade_date": "2026-09-11",
                "name": "丙",
                "industry": "电子",
                "bias_ma20": -1.0,
                "turnover_amp": 3.0,
                "macd_golden_days": 4,
                "main_inflow_5d": 2e8,
                "score_short_term": 99.0,
                "score_balanced": 90.0,
                "score_value": 60.0,
                "ret_5d": 8.0,
            },
        ],
        market="CN",
    )
    assert count == 3


async def _run_strategy(client, conditions):
    response = await client.post(
        "/api/screening/run",
        json={"strategy_id": "volume_breakout", "conditions": conditions},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["success"] is True
    data = body["data"]
    assert data["run_id"]

    saved = await client.get(f"/api/screening/runs/{data['run_id']}")
    assert saved.status_code == 200
    snapshot = saved.json()["data"]
    assert snapshot["strategy_id"] == "volume_breakout"
    assert snapshot["total"] == data["total"]
    assert snapshot["items"] == data["items"]
    return data


async def test_strategies_endpoint(user_client):
    """真实 JWT 鉴权后返回六个内置策略和默认标记。"""
    response = await user_client.get("/api/screening/strategies")
    assert response.status_code == 200
    body = response.json()
    assert body["success"] is True
    strategies = body["data"]["strategies"]
    assert len(strategies) == 6
    assert any(s["is_default"] for s in strategies)


async def test_run_strategy_branch_with_extra_condition(user_client, strategy_rows):
    """附加行业条件只命中银行股，响应包含策略风格和数据日期。"""
    data = await _run_strategy(user_client, {"children": [{"field": "industry", "op": "eq", "value": "银行"}]})
    assert data["total"] == 1
    assert data["items"][0]["symbol"] == "TESTR001"
    assert data["strategy"] == "volume_breakout"
    assert data["style"] == "short_term"
    assert data["as_of"] == "2026-09-11"


async def test_run_strategy_branch_ignores_non_whitelist_fields(user_client, strategy_rows):
    """不在因子白名单中的 close 条件不会排除命中策略的股票。"""
    data = await _run_strategy(user_client, {"children": [{"field": "close", "op": "eq", "value": 999}]})
    assert data["total"] == 2
    assert {row["symbol"] for row in data["items"]} == {"TESTR001", "TESTR002"}


async def test_run_strategy_empty_factor_data_full_shape(user_client):
    """独立库尚无因子分时仍返回完整响应，包括策略风格。"""
    data = await _run_strategy(user_client, {})
    assert data["total"] == 0
    assert data["items"] == []
    assert data["as_of"] is None
    assert data["strategy"] == "volume_breakout"
    assert data["style"] == "short_term"
