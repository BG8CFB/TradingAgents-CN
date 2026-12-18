"""重试策略守卫测试：确定性失败必须立即上抛，不做无意义重试。

真实代码路径：with_retry 驱动真实闭包（计数器 + 按次抛异常），无任何 mock。
4xx 确定性错误（如 400 参数错）此前会被重试满 10 次（约 3 分钟）才上抛。
"""

import pytest

from app.llm.config import LLMConfig
from app.llm.core.errors import (
    AuthError,
    ContextWindowExceededError,
    LLMError,
    MissingModelKeyError,
    RateLimitError,
    TimeoutError_,
)
from app.llm.core.factory import create_client
from app.llm.retry import _should_retry, with_retry


class TestShouldRetry:
    @pytest.mark.parametrize("protocol", ["anthropic", "openai"])
    def test_missing_local_key_is_distinct_and_not_retried(self, protocol):
        with pytest.raises(MissingModelKeyError) as caught:
            create_client(protocol, config=LLMConfig(api_key=""))
        assert isinstance(caught.value, AuthError)
        assert caught.value.protocol == protocol
        assert _should_retry(caught.value) is False

    def test_remote_auth_failure_is_not_skipped(self, require_model_config):
        with pytest.raises(AuthError) as caught, require_model_config():
            raise AuthError("unauthorized", status_code=401)
        assert caught.value.status_code == 401

    def test_auth_error_not_retried(self):
        assert _should_retry(AuthError("bad key", status_code=401)) is False

    def test_deterministic_4xx_not_retried(self):
        # OpenAI 兼容网关的参数错映射为 LLMError(status_code=400)
        assert _should_retry(LLMError("invalid parameter", protocol="openai", status_code=400)) is False
        assert _should_retry(LLMError("model not found", protocol="openai", status_code=404)) is False
        assert _should_retry(LLMError("unprocessable", protocol="openai", status_code=422)) is False

    def test_context_window_exceeded_not_retried(self):
        # 超窗由 runner 的 reactive compact 专门处理，同参重发只会原样超窗
        assert _should_retry(ContextWindowExceededError("prompt too long", status_code=400)) is False

    def test_rate_limit_and_timeout_still_retried(self):
        assert _should_retry(RateLimitError("429", status_code=429)) is True
        assert _should_retry(TimeoutError_("timeout")) is True

    def test_server_error_and_network_error_still_retried(self):
        assert _should_retry(LLMError("boom", protocol="openai", status_code=500)) is True
        assert _should_retry(LLMError("conn reset", protocol="openai")) is True


class TestWithRetryBehavior:
    @pytest.mark.asyncio
    async def test_400_raises_immediately_without_retries(self):
        calls = {"n": 0}

        async def fn():
            calls["n"] += 1
            raise LLMError("invalid parameter", protocol="openai", status_code=400)

        with pytest.raises(LLMError):
            await with_retry(fn, max_retries=10)
        assert calls["n"] == 1  # 一次都没重试

    @pytest.mark.asyncio
    async def test_500_retries_then_succeeds(self):
        calls = {"n": 0}

        async def fn():
            calls["n"] += 1
            if calls["n"] == 1:
                raise LLMError("upstream boom", protocol="openai", status_code=500)
            return "ok"

        assert await with_retry(fn, max_retries=3) == "ok"
        assert calls["n"] == 2

    @pytest.mark.asyncio
    async def test_context_window_exceeded_raises_immediately(self):
        calls = {"n": 0}

        async def fn():
            calls["n"] += 1
            raise ContextWindowExceededError("prompt is too long", protocol="anthropic", status_code=400)

        with pytest.raises(ContextWindowExceededError):
            await with_retry(fn, max_retries=10)
        assert calls["n"] == 1
