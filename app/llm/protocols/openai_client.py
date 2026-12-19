"""
OpenAI 兼容协议客户端（官方 openai SDK）

核心职责：
- canonical（Anthropic 风格 content blocks）↔ OpenAI chat/completions 消息双向转换
  - tool_use → assistant.tool_calls[{id, function:{name, arguments}}]
  - tool_result → role:"tool" 消息（必须排在同轮 user 文本之前，否则 OpenAI 400）
- 流式：stream_options.include_usage=true
"""

import json
from contextlib import aclosing
from typing import Any, AsyncGenerator, AsyncIterator, Dict, List, Optional

from app.constants.llm_defaults import DEFAULT_MAX_TOKENS
from ..core.base import BaseLLMClient, StreamEvent
from ..core.errors import (
    AuthError,
    ContextWindowExceededError,
    LLMError,
    RateLimitError,
    TimeoutError_,
)
from ..core.types import (
    ChatResponse,
    Message,
    Role,
    StopReason,
    TextBlock,
    ToolDef,
    ToolResultBlock,
    ToolUseBlock,
    Usage,
)
from ..tools.pairing import ensure_pairing
from .thinking import merge_openai_thinking_params

_FINISH_MAP = {
    "stop": StopReason.END_TURN,
    "tool_calls": StopReason.TOOL_USE,
    "length": StopReason.MAX_TOKENS,
}


def _completion_usage(raw: Any) -> Usage:
    """Chat Completions 的总输入已含缓存读取，部分网关省略用量或明细。"""
    details = getattr(raw, "prompt_tokens_details", None)
    return Usage(
        input_tokens=getattr(raw, "prompt_tokens", 0) or 0,
        output_tokens=getattr(raw, "completion_tokens", 0) or 0,
        cache_read_input_tokens=getattr(details, "cached_tokens", 0) or 0,
    )


def _translate_error(e: Exception) -> LLMError:
    status = getattr(e, "status_code", None)
    msg = str(e)
    body = getattr(e, "body", None) or {}
    err = body.get("error", {}) if isinstance(body, dict) else {}
    code = err.get("code", "")
    if status in (401, 403) or code in ("invalid_api_key", "authentication_error"):
        return AuthError(msg, protocol="openai", status_code=status)
    if status == 429 or code == "rate_limit_exceeded":
        return RateLimitError(msg, protocol="openai", status_code=status)
    if "context_length_exceeded" in msg or code == "context_length_exceeded":
        return ContextWindowExceededError(msg, protocol="openai", status_code=status)
    if "maximum context length" in msg:
        # vLLM 等自建网关不带结构化 code，只在 message 里携带超窗文案。
        # 原文出处：vllm-project/vllm v0.10.1 vllm/entrypoints/openai/serving_engine.py
        # （_validate_input，"This model's maximum context length is ... tokens.
        # However, you requested ..."）；与 OpenAI 官方 400 文案同形。
        return ContextWindowExceededError(msg, protocol="openai", status_code=status)
    if isinstance(e, TimeoutError):
        return TimeoutError_(msg, protocol="openai")
    return LLMError(msg, protocol="openai", status_code=status)


class OpenAILLMClient(BaseLLMClient):
    protocol = "openai"

    def __init__(
        self,
        api_key: str,
        base_url: str,
        model: str,
        timeout: float = 300.0,
        max_tokens: int = DEFAULT_MAX_TOKENS,  # 兜底默认（单一源头 llm_defaults）
        temperature: Optional[float] = None,
        thinking_budget: Optional[int] = None,
        thinking_effort: Optional[str] = None,
        provider: Optional[str] = None,
    ):
        from openai import AsyncOpenAI

        self.model = model
        self.max_tokens = max_tokens
        # 实例级默认温度（数据库每模型配置烙入；调用处显式传参可覆盖）
        self.temperature = temperature
        # 实例级默认思考参数（数据库每模型配置烙入；调用处显式传参可覆盖）。
        # 烙入实例后压缩器/子代理/fallback 等内部调用自动继承，无需透传。
        # 预算仅 vLLM 方言消费（顶层 thinking_token_budget 硬上限）
        self.thinking_budget = thinking_budget
        self.thinking_effort = thinking_effort
        # 厂家标识（数据库 provider 名），思考档位方言判定（thinking.py）
        self.provider = provider or ""
        # 重试由调用方按模型配置控制，避免每次应用重试再触发 SDK 重试。
        self._client = AsyncOpenAI(api_key=api_key, base_url=base_url, timeout=timeout, max_retries=0)

    # ── canonical → OpenAI 消息 ───────────────────────────────────

    def _to_api_messages(self, messages: List[Message], system: Optional[str]) -> List[Dict[str, Any]]:
        """canonical → OpenAI 消息列表。

        关键顺序约束：
        - 一条 canonical user 消息若同时含 tool_result 与 text，必须先产出
          role:"tool" 消息再产出 user 文本（OpenAI 要求 tool 消息紧跟对应的
          assistant.tool_calls 之后）
        - 新的 assistant tool_use 之前必须先落地上一轮挂起的 tool 结果，
          否则跨轮 tool_call 会被并进同一条 assistant——历史被改写成
          「看到 c1 结果之前就同时发起了 c1、c2」，且后端复用 tool_call id
          时同一条消息里出现重复 id
        - 发送前经 ensure_pairing 修复孤儿块（孤儿 tool_use / 无主 tool_result
          同样会被 API 以 400 拒收）
        """
        messages = ensure_pairing(messages)
        api_messages: List[Dict[str, Any]] = []
        if system:
            api_messages.append({"role": "system", "content": system})

        pending_tools: List[Dict[str, Any]] = []  # 暂存 tool 消息，保证先于 user 文本

        def flush_tools():
            api_messages.extend(pending_tools)
            pending_tools.clear()

        for msg in messages:
            if msg.role == Role.SYSTEM:
                api_messages.append({"role": "system", "content": str(msg.content)})
                continue

            for b in msg.blocks():
                if isinstance(b, TextBlock):
                    if msg.role == Role.ASSISTANT:
                        # assistant 文本之前必须先把挂起的 tool 结果冲出去：
                        # 每个 assistant(tool_calls) 都必须紧跟它自己的 tool 响应，
                        # 否则 API 以 400 拒收（insufficient tool messages following tool_calls）。
                        flush_tools()
                        api_messages.append({"role": "assistant", "content": b.text})
                    else:
                        flush_tools()
                        api_messages.append({"role": "user", "content": b.text})
                elif isinstance(b, ToolUseBlock):
                    # 先落地上一轮挂起的 tool 结果，再归并本轮 tool_use
                    flush_tools()
                    last = api_messages[-1] if api_messages else None
                    if not (last and last.get("role") == "assistant" and "tool_calls" in last):
                        last = {"role": "assistant", "content": "", "tool_calls": []}
                        api_messages.append(last)
                    last["tool_calls"].append(
                        {
                            "id": b.id,
                            "type": "function",
                            "function": {"name": b.name, "arguments": json.dumps(b.input, ensure_ascii=False)},
                        }
                    )
                elif isinstance(b, ToolResultBlock):
                    pending_tools.append(
                        {
                            "role": "tool",
                            "tool_call_id": b.tool_use_id,
                            "content": b.content,
                        }
                    )
        flush_tools()
        return api_messages

    def _to_api_tools(self, tools: Optional[List[ToolDef]]) -> Optional[List[Dict[str, Any]]]:
        if not tools:
            return None
        return [
            {
                "type": "function",
                "function": {
                    "name": t.name,
                    "description": t.description,
                    "parameters": t.params_schema or {"type": "object"},
                },
            }
            for t in tools
        ]

    def _response_to_canonical(self, resp: Any) -> ChatResponse:
        choice = resp.choices[0] if resp.choices else None
        blocks: List[Any] = []
        finish = StopReason.OTHER
        if choice:
            msg = choice.message
            if msg.content:
                blocks.append(TextBlock(text=msg.content))
            for tc in getattr(msg, "tool_calls", None) or []:
                fn = tc.function
                try:
                    args = json.loads(fn.arguments) if fn.arguments else {}
                except json.JSONDecodeError:
                    args = {"_raw": fn.arguments}
                blocks.append(ToolUseBlock(id=tc.id, name=fn.name, input=args))
            finish = _FINISH_MAP.get(choice.finish_reason, StopReason.OTHER)
            if any(isinstance(b, ToolUseBlock) for b in blocks):
                finish = StopReason.TOOL_USE
        return ChatResponse(
            message=Message(role=Role.ASSISTANT, content=blocks),
            stop_reason=finish,
            usage=_completion_usage(getattr(resp, "usage", None)),
            model=resp.model or self.model,
            raw=resp,
        )

    # ── 接口实现 ──────────────────────────────────────────────────

    async def chat(
        self,
        messages: List[Message],
        *,
        system: Optional[str] = None,
        tools: Optional[List[ToolDef]] = None,
        max_tokens: Optional[int] = None,
        temperature: Optional[float] = None,
        thinking_budget: Optional[int] = None,
        thinking_effort: Optional[str] = None,
        **kwargs,
    ) -> ChatResponse:
        params: Dict[str, Any] = {
            "model": self.model,
            "max_tokens": max_tokens or self.max_tokens,
            "messages": self._to_api_messages(messages, system),
        }
        if tools:
            params["tools"] = self._to_api_tools(tools)
        eff_temp = temperature if temperature is not None else self.temperature
        if eff_temp is not None:
            params["temperature"] = eff_temp
        # 须在 params.update(kwargs) 之前（extra_body 合并不覆盖调用方值）；
        # 调用处未显式传思考参数时回落实例默认（烙入的每模型配置）
        merge_openai_thinking_params(
            params,
            kwargs,
            provider=self.provider,
            model=self.model,
            effort=thinking_effort if thinking_effort is not None else self.thinking_effort,
            budget=thinking_budget if thinking_budget is not None else self.thinking_budget,
        )
        params.update(kwargs)
        try:
            resp = await self._client.chat.completions.create(**params)
        except Exception as e:  # noqa: BLE001
            raise _translate_error(e) from e
        return self._response_to_canonical(resp)

    async def chat_stream(
        self,
        messages: List[Message],
        *,
        system: Optional[str] = None,
        tools: Optional[List[ToolDef]] = None,
        max_tokens: Optional[int] = None,
        temperature: Optional[float] = None,
        thinking_budget: Optional[int] = None,
        thinking_effort: Optional[str] = None,
        **kwargs,
    ) -> AsyncIterator[StreamEvent]:
        params: Dict[str, Any] = {
            "model": self.model,
            "max_tokens": max_tokens or self.max_tokens,
            "messages": self._to_api_messages(messages, system),
            "stream": True,
            "stream_options": {"include_usage": True},
        }
        if tools:
            params["tools"] = self._to_api_tools(tools)
        eff_temp = temperature if temperature is not None else self.temperature
        if eff_temp is not None:
            params["temperature"] = eff_temp
        # 须在 params.update(kwargs) 之前（extra_body 合并不覆盖调用方值）；
        # 调用处未显式传思考参数时回落实例默认（烙入的每模型配置）
        merge_openai_thinking_params(
            params,
            kwargs,
            provider=self.provider,
            model=self.model,
            effort=thinking_effort if thinking_effort is not None else self.thinking_effort,
            budget=thinking_budget if thinking_budget is not None else self.thinking_budget,
        )
        params.update(kwargs)

        try:
            source = await self._client.chat.completions.create(**params)
            async with aclosing(self._stream_to_canonical(source)) as events:
                async for event in events:
                    yield event
        except Exception as e:  # noqa: BLE001
            raise _translate_error(e) from e

    async def _stream_to_canonical(
        self, source: AsyncIterator[Any]
    ) -> AsyncGenerator[StreamEvent, None]:
        """接收 SDK 增量及最终用量块，在退出响应流后给出一次完整消息。"""
        text_parts: List[str] = []
        reasoning_parts: List[str] = []  # 推理模型思考增量（vllm/Qwen/DeepSeek 系）
        tool_calls: Dict[int, Dict[str, str]] = {}  # index → {id, name, arguments}
        usage = Usage()
        finish_reason: Optional[str] = None
        model_name = self.model

        # SDK 1.x 的早期流只实现异步迭代，关闭底层响应也能覆盖提前取消的情况。
        async with aclosing(getattr(source, "response", source)):
            async for chunk in source:
                # include_usage 最终块的 choices 为空，不能在候选内容循环里读取。
                if getattr(chunk, "usage", None) is not None:
                    usage = _completion_usage(chunk.usage)
                for choice in chunk.choices or []:
                    if choice.finish_reason:
                        finish_reason = choice.finish_reason
                    delta = choice.delta
                    if not delta:
                        continue
                    if delta.content:
                        text_parts.append(delta.content)
                        yield StreamEvent("text_delta", text=delta.content)
                    # 推理内容两键兼容：vllm/SGLang/DeepSeek 用 reasoning_content，
                    # 部分网关与 OpenAI Responses 风格网关用 reasoning
                    reasoning_delta = (
                        getattr(delta, "reasoning_content", None)
                        or getattr(delta, "reasoning", None)
                    )
                    if reasoning_delta:
                        reasoning_parts.append(reasoning_delta)
                        yield StreamEvent("thinking_delta", text=reasoning_delta)
                    for tc in delta.tool_calls or []:
                        entry = tool_calls.setdefault(tc.index, {"id": "", "name": "", "arguments": ""})
                        if tc.id:
                            entry["id"] = tc.id
                        if tc.function:
                            if tc.function.name:
                                entry["name"] += tc.function.name
                            if tc.function.arguments:
                                entry["arguments"] += tc.function.arguments
                if getattr(chunk, "model", None):
                    model_name = chunk.model

        blocks: List[Any] = []
        if text_parts:
            blocks.append(TextBlock(text="".join(text_parts)))
        for idx in sorted(tool_calls):
            entry = tool_calls[idx]
            try:
                args = json.loads(entry["arguments"]) if entry["arguments"] else {}
            except json.JSONDecodeError:
                args = {"_raw": entry["arguments"]}
            blocks.append(ToolUseBlock(id=entry["id"], name=entry["name"], input=args))

        stop = StopReason.TOOL_USE if tool_calls else _FINISH_MAP.get(finish_reason, StopReason.OTHER)


        # 思考内容经 raw 透传（runner._extract_thinking_text 从 raw 提取并发
        # thinking 事件）；canonical 层不保留 reasoning，流式也无完整 SDK 响应对象，
        # 故以轻量命名空间模拟 choices[0].message 结构
        raw_thinking = None
        if reasoning_parts:
            from types import SimpleNamespace

            raw_thinking = SimpleNamespace(
                choices=[
                    SimpleNamespace(
                        message=SimpleNamespace(
                            reasoning_content="".join(reasoning_parts), reasoning=None
                        )
                    )
                ]
            )

        yield StreamEvent(
            "message",
            response=ChatResponse(
                message=Message(role=Role.ASSISTANT, content=blocks),
                stop_reason=stop,
                usage=usage,
                model=model_name,
                raw=raw_thinking,
            ),
        )

    async def count_tokens(self, messages: List[Message]) -> int:
        total = 0
        for m in messages:
            for b in m.blocks():
                if isinstance(b, ToolUseBlock):
                    total += len(b.name) + len(json.dumps(b.input, ensure_ascii=False))
                else:
                    total += len(str(getattr(b, "text", "") or getattr(b, "content", "") or ""))
        return total // 4
