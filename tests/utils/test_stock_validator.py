"""A 股代码前缀校验测试（与前端 stockValidator.ts 口径对齐）。"""

import re
from pathlib import Path

import pytest

from app.utils.stock_validator import A_SHARE_PREFIXES, StockDataPreparer


class TestAStockPrefixValidation:
    """A 股分析暂不支持 ETF / 基金（5 开头拒绝），前缀白名单与前端一致。"""

    @pytest.mark.parametrize(
        "code",
        ["000001", "600519", "688981", "300750", "920001", "430047", "870357"],
    )
    def test_valid_a_share_prefixes_pass(self, code):
        result = StockDataPreparer()._validate_format(code, "A股")
        assert result.is_valid

    @pytest.mark.parametrize("code", ["510300", "588000", "520000"])
    def test_etf_and_fund_prefixes_rejected(self, code):
        result = StockDataPreparer()._validate_format(code, "A股")
        assert not result.is_valid
        assert "ETF" in result.suggestion

    def test_non_six_digit_still_rejected(self):
        result = StockDataPreparer()._validate_format("60051", "A股")
        assert not result.is_valid
        assert "6位数字" in result.error_message

    def test_hk_us_validation_unaffected(self):
        """港股 / 美股校验不受 A 股前缀白名单影响。"""
        preparer = StockDataPreparer()
        assert preparer._validate_format("0700", "港股").is_valid
        assert preparer._validate_format("0700.HK", "港股").is_valid
        assert preparer._validate_format("AAPL", "美股").is_valid
        assert not preparer._validate_format("070", "港股").is_valid

    def test_auto_detect_routes_six_digits_to_a_share_check(self):
        """auto 检测后仍要走前缀校验：5 开头的 6 位数字被拒。"""
        preparer = StockDataPreparer()
        assert preparer._detect_market_type("510300") == "A股"
        assert not preparer._validate_format("510300", "A股").is_valid

    def test_rejection_hint_lists_the_whitelist(self):
        result = StockDataPreparer()._validate_format("510300", "A股")
        assert "/".join(A_SHARE_PREFIXES) in result.suggestion


def test_a_share_prefixes_match_frontend_validator():
    """前后端的 A 股前缀白名单是同一份口径。

    两种语言没法共用一个常量，这里读前端源码做文本锚定：一边增删前缀而另一边
    没跟上时，界面放行、后端拒绝（或反过来）。
    """
    frontend = Path(__file__).resolve().parents[2] / "frontend" / "src" / "utils" / "stockValidator.ts"
    if not frontend.exists():
        pytest.skip("本环境没有前端源码（只检出后端的容器）")
    source = frontend.read_text(encoding="utf-8")
    match = re.search(r"const A_SHARE_PREFIXES = \[([^\]]*)\]", source)
    assert match, "frontend/src/utils/stockValidator.ts 里找不到 A_SHARE_PREFIXES 定义"
    assert tuple(re.findall(r"'(\d{2})'", match.group(1))) == A_SHARE_PREFIXES
