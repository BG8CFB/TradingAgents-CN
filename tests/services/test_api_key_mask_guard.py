"""数据源 API Key / Secret 的脱敏回显防护守卫。

前端展示的是脱敏形态（前 6 位 + "..." + 后 6 位）。若保存时把该回显值当真值落库，
真实密钥会被掩码覆盖 → 该数据源此后所有取数失败（实测发生过：Tushare 令牌被写成
15 字符掩码，导致财务/资金流/两融等全部 `token 不对`）。

掩码生成必须与 GET 回显走同一个函数（api_key_utils.truncate_api_key，内部会
strip），否则库内密钥带首尾空白时掩码对不上，未改密钥的保存也会被拒。
"""

from __future__ import annotations

import pytest

from app.routers.config.data_sources import resolve_submitted_api_key
from app.utils.api_key_utils import is_truncated_api_key, truncate_api_key

FULL_KEY = "dde8ac7d39990edfd9cf39f022e5723fefffbfc738ec090bf59cc3c3"
MASKED = "dde8ac...9cc3c3"  # 真实掩码 = 前6位 + "..." + 后6位


def test_mask_format_matches_frontend_display():
    assert truncate_api_key(FULL_KEY) == MASKED
    assert len(MASKED) == 15


@pytest.mark.parametrize("length", [13, 15, 20, 64, 200])
def test_echo_of_every_key_length_is_recognised_as_mask(length):
    """任意长度密钥的回显掩码提交回来都判定为「未修改」。

    掩码形态只由 truncate_api_key 一处定义（is_truncated_api_key 走同一个函数），
    回显格式调整时识别自动跟随，不会出现「回显是掩码、识别却当成新密钥落库」。
    """
    key = "".join(chr(97 + i % 26) for i in range(length))
    echo = truncate_api_key(key)
    assert echo != key
    assert is_truncated_api_key(echo) is True

    value, error = resolve_submitted_api_key(echo, key)
    assert error is None
    assert value == key


def test_short_value_with_ellipsis_is_not_a_mask():
    """长度不到 13 的值回显时原样展示、不生成掩码，含省略号也不按掩码处理。

    本地模型常用占位式 key（如 "sk-..."），这些值必须照常保存。
    """
    for candidate in ("sk-...", "abc...def", "..."):
        assert is_truncated_api_key(candidate) is False
        value, error = resolve_submitted_api_key(candidate, None)
        assert error is None, candidate
        assert value == candidate


class TestResolveSubmittedApiKey:
    def test_unchanged_mask_keeps_stored_full_key(self):
        """掩码与现值一致 = 用户没改过 → 必须保留库内完整密钥，绝不能写回掩码。"""
        value, error = resolve_submitted_api_key(MASKED, FULL_KEY)
        assert error is None
        assert value == FULL_KEY

    def test_mismatched_mask_is_rejected(self):
        """掩码对不上现值 → 拒收（否则真实密钥被覆盖）。"""
        value, error = resolve_submitted_api_key("aaaaaa...bbbbbb", FULL_KEY)
        assert error and "脱敏" in error
        assert value == FULL_KEY, "拒收时不得改动已有密钥"

    def test_mask_without_stored_key_is_rejected(self):
        """新增数据源时提交掩码 → 没有现值可比对，一律拒收。"""
        value, error = resolve_submitted_api_key(MASKED, None)
        assert error is not None
        assert value == ""

    def test_full_key_is_saved_as_is(self):
        _, error = resolve_submitted_api_key(FULL_KEY, None)
        new_key = "0123456789abcdef0123456789abcdef0123456789abcdef01234567"
        value, err2 = resolve_submitted_api_key(new_key, FULL_KEY)
        assert error is None and err2 is None
        assert value == new_key

    def test_placeholder_values_are_not_treated_as_masks(self):
        """占位符/自定义本地模型 key 不能被误判成掩码（否则会拒掉正常保存）。"""
        for candidate in ("your-openai-api-key", "local-model", "", "sk-abc.def.ghi"):
            value, error = resolve_submitted_api_key(candidate, FULL_KEY)
            assert error is None, candidate
            assert value == candidate

    def test_none_keeps_current(self):
        value, error = resolve_submitted_api_key(None, FULL_KEY)
        assert error is None and value == FULL_KEY

    def test_none_without_current_is_empty(self):
        value, error = resolve_submitted_api_key(None, None)
        assert error is None and value == ""

    def test_mask_of_whitespace_padded_stored_key_matches_echo(self):
        """库内密钥带首尾空白：GET 回显按 strip 后的掩码展示，用户原样提交
        回显值（未改密钥）必须判定为「未修改」，保留库内值。"""
        padded = f"  {FULL_KEY}  "
        echoed_mask = truncate_api_key(padded)  # GET 回显实际展示的值
        assert echoed_mask == MASKED
        value, error = resolve_submitted_api_key(echoed_mask, padded)
        assert error is None
        assert value == padded, "未修改密钥时保留库内原值"

    def test_new_key_is_saved_stripped(self):
        """新输入的密钥去首尾空白后落库：与 GET 回显的 strip 口径一致，
        避免带空白的密钥再次进入「保存被拒」的死循环。"""
        value, error = resolve_submitted_api_key(f"  {FULL_KEY}  ", None)
        assert error is None
        assert value == FULL_KEY
