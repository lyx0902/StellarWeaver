"""Chat Completions adapter, verified with real SDK transport fixtures."""

import math
import re
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import cast

import httpx
from openai import APIConnectionError, APIError, APIStatusError, APITimeoutError, AsyncOpenAI, omit
from openai.types.chat import (
    ChatCompletionMessage,
    ChatCompletionMessageParam,
    ChatCompletionToolUnionParam,
)

from stellarweaver.config import ModelConfig
from stellarweaver.context.manager import thinking_history
from stellarweaver.domain import (
    AssistantReply,
    JSONDict,
    Message,
    ModelCapabilities,
    ModelRequest,
    ModelStreamEvent,
    ToolCall,
)
from stellarweaver.policy import DS_SEARCH, GOOGLE_SEARCH
from stellarweaver.providers.base import ProviderError
from stellarweaver.providers.streaming import (
    ChatCompletionAccumulator,
    extract_extra_content,
    generated_call_id,
    usage_fields,
)
from stellarweaver.tools.web_search import sanitize_public_url


def parse_retry_after(value: str | None, *, now: datetime | None = None) -> float | None:
    """Parse seconds or HTTP-date; oversized valid delays remain too large to wait.

    The runtime compares the full delay with its remaining wall budget. In particular,
    a huge numeric header must not be silently reduced into an early retry.
    """
    if value is None:
        return None
    value = value.strip()
    if len(value) > 256:
        return math.inf if value.isascii() and value.isdecimal() else None
    if re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", value):
        return float(value)
    try:
        date = parsedate_to_datetime(value)
        if date.tzinfo is None:
            date = date.replace(tzinfo=UTC)
        return max(0.0, (date - (now or datetime.now(UTC))).total_seconds())
    except (TypeError, ValueError, OverflowError):
        return None


_CONTEXT_LENGTH_CODES = frozenset(
    {
        "context_length_exceeded",
        "context_window_exceeded",
        "max_context_length_exceeded",
        "maximum_context_length_exceeded",
        "context_length_limit_exceeded",
    }
)


def _context_length_failure(exc: APIStatusError) -> bool:
    """Inspect known vendor signals, returning only a sanitized boolean.

    HTTP 413 alone describes a payload limit and must not trigger model-context
    compaction. A generic HTTP 400 likewise remains a non-retryable config error.
    """
    if exc.status_code not in {400, 413}:
        return False
    body = exc.body
    if not isinstance(body, dict):
        return False
    error = body.get("error", body)
    if not isinstance(error, dict):
        return False
    for key in ("code", "type"):
        code = error.get(key)
        if isinstance(code, str) and code.casefold() in _CONTEXT_LENGTH_CODES:
            return True
    message = error.get("message")
    if not isinstance(message, str):
        return False
    # Bound examination of an untrusted error body; no vendor text is emitted.
    text = message[:8192].casefold()
    if any(text == code or text.startswith(code + ":") for code in _CONTEXT_LENGTH_CODES):
        return True
    marker = r"(?:maximum\s+)?context\s+(?:length|window)"
    return bool(
        re.search(marker + r"\s+(?:(?:has\s+been|is|was)\s+)?exceed(?:s|ed)?\b", text)
        or re.search(r"\bexceed(?:s|ed)?\s+(?:(?:the|model's|maximum)\s+)*" + marker, text)
        or re.search(r"too\s+(?:long|large)\s+for\s+(?:(?:the|model's)\s+)*" + marker, text)
        or re.search(
            r"maximum\s+context\s+length.{0,300}(?:however.{0,100}requested|messages\s+resulted)",
            text,
            re.DOTALL,
        )
        or re.search(
            r"input\s+token\s+count.{0,120}exceeds\s+the\s+maximum(?:\s+number\s+of\s+tokens)?",
            text,
            re.DOTALL,
        )
    )


def _provider_failure(
    exc: Exception, *, usage: JSONDict | None = None, partial_stream: bool = False
) -> ProviderError:
    if isinstance(exc, (APITimeoutError, httpx.TimeoutException)):
        message = "Model request timed out; no response was committed"
        retryable = True
    elif isinstance(exc, (APIConnectionError, httpx.TransportError)):
        message = "Model connection failed; no response was committed"
        retryable = True
    elif isinstance(exc, APIStatusError):
        context_length_exceeded = _context_length_failure(exc)
        return ProviderError(
            (
                f"Model API returned HTTP {exc.status_code}; model context length exceeded"
                if context_length_exceeded
                else f"Model API returned HTTP {exc.status_code}; check provider configuration"
            ),
            retryable=exc.status_code in (408, 409, 429) or 500 <= exc.status_code <= 599,
            retry_after_seconds=parse_retry_after(exc.response.headers.get("retry-after")),
            status_code=exc.status_code,
            usage=usage,
            partial_stream=partial_stream,
            context_length_exceeded=context_length_exceeded,
        )
    else:
        # SDK exception strings/vendor bodies may contain credentials or raw input.
        message = "Model protocol failed; no response was committed"
        retryable = False
    return ProviderError(message, retryable=retryable, usage=usage, partial_stream=partial_stream)


def serialize_message(
    message: Message,
    *,
    include_reasoning: bool = False,
    include_provider_extra: bool = False,
) -> JSONDict:
    value: JSONDict = {"role": message.role, "content": message.content}
    if include_reasoning and message.role == "assistant":
        value["reasoning_content"] = message.reasoning_content
    if include_provider_extra and message.role == "assistant" and message.provider_extra:
        value["extra_content"] = message.provider_extra
    if message.tool_calls:
        serialized_calls: list[JSONDict] = []
        for call in message.tool_calls:
            item: JSONDict = {
                "id": call.call_id,
                "type": "function",
                "function": {"name": call.name, "arguments": call.arguments_json},
            }
            if include_provider_extra and call.provider_extra:
                item["extra_content"] = call.provider_extra
            serialized_calls.append(item)
        value["tool_calls"] = serialized_calls
    if message.role == "tool":
        if not message.tool_call_id:
            raise ProviderError("Tool result is missing its tool_call_id")
        value["tool_call_id"] = message.tool_call_id
    return value


def _public_sources(message: ChatCompletionMessage) -> tuple[JSONDict, ...]:
    """Project evidence from executed server searches and prioritize cited sources."""
    steps = (message.model_extra or {}).get("server_tool_calls")
    if not isinstance(steps, list):
        return ()
    sources: dict[str, JSONDict] = {}
    for step in steps:
        if not isinstance(step, dict) or not isinstance(step.get("calls"), list):
            continue
        for call in step["calls"]:
            if not isinstance(call, dict) or call.get("status") != "completed":
                continue
            if call.get("kind") not in ("search", "deep_search"):
                continue
            values = call.get("sources")
            if not isinstance(values, list):
                continue
            for item in values:
                if not isinstance(item, dict):
                    continue
                url = sanitize_public_url(item.get("url"))
                if url is None:
                    continue
                limits = {"title": 180, "snippet": 400, "published_at": 40}
                fields = {
                    key: item[key][:limit]
                    for key, limit in limits.items()
                    if isinstance(item.get(key), str) and item[key]
                }
                sources.setdefault(url, {"url": url, **fields})
    cited = dict.fromkeys(
        citation.url
        for annotation in message.annotations or []
        if (citation := getattr(annotation, "url_citation", None)) and isinstance(citation.url, str)
    )
    ordered_urls = dict.fromkeys([*cited, *sources])
    return tuple(sources[url] for url in ordered_urls if url in sources)[:6]


def _gemini_public_sources(candidate: JSONDict) -> tuple[tuple[JSONDict, ...], int]:
    """Extract sanitized web sources and executed query count from Gemini groundingMetadata."""
    grounding = candidate.get("groundingMetadata")
    if not isinstance(grounding, dict):
        return (), 0
    raw_queries = grounding.get("webSearchQueries")
    query_count = (
        sum(1 for item in raw_queries if isinstance(item, str) and item.strip())
        if isinstance(raw_queries, list)
        else 0
    )
    raw_chunks = grounding.get("groundingChunks")
    if not isinstance(raw_chunks, list):
        return (), query_count
    indexed: dict[int, JSONDict] = {}
    for idx, chunk in enumerate(raw_chunks):
        if not isinstance(chunk, dict):
            continue
        web = chunk.get("web")
        if not isinstance(web, dict):
            continue
        url = sanitize_public_url(web.get("uri") or web.get("url"))
        if url is None:
            continue
        entry: JSONDict = {"url": url}
        title = web.get("title")
        if isinstance(title, str) and title.strip():
            entry["title"] = title.strip()[:180]
        indexed[idx] = entry
    cited_indices: list[int] = []
    raw_supports = grounding.get("groundingSupports")
    if isinstance(raw_supports, list):
        for support in raw_supports:
            if not isinstance(support, dict):
                continue
            chunk_indices = support.get("groundingChunkIndices")
            if isinstance(chunk_indices, list):
                for idx in chunk_indices:
                    if isinstance(idx, int) and idx in indexed:
                        cited_indices.append(idx)
    ordered_indices = dict.fromkeys([*cited_indices, *indexed])
    deduped: dict[str, JSONDict] = {}
    for idx in ordered_indices:
        entry = indexed[idx]
        deduped.setdefault(str(entry["url"]), entry)
    return tuple(deduped.values())[:6], query_count


def _gemini_usage_fields(data: JSONDict, *, query_count: int) -> JSONDict | None:
    usage_meta = data.get("usageMetadata")
    parsed: JSONDict = {}
    if isinstance(usage_meta, dict):
        raw_prompt = usage_meta.get("promptTokenCount")
        tool_use_prompt = usage_meta.get("toolUsePromptTokenCount")
        candidates_tokens = usage_meta.get("candidatesTokenCount")
        thoughts_tokens = usage_meta.get("thoughtsTokenCount")
        total_tokens = usage_meta.get("totalTokenCount")
        cached_tokens = usage_meta.get("cachedContentTokenCount")
        if isinstance(raw_prompt, int):
            parsed["prompt_tokens"] = raw_prompt + (
                tool_use_prompt if isinstance(tool_use_prompt, int) else 0
            )
        if isinstance(candidates_tokens, int) or isinstance(thoughts_tokens, int):
            parsed["completion_tokens"] = (
                candidates_tokens if isinstance(candidates_tokens, int) else 0
            ) + (thoughts_tokens if isinstance(thoughts_tokens, int) else 0)
        if isinstance(thoughts_tokens, int):
            parsed["reasoning_tokens"] = thoughts_tokens
        if isinstance(total_tokens, int):
            parsed["total_tokens"] = total_tokens
        if isinstance(cached_tokens, int):
            parsed["prompt_cache_hit_tokens"] = cached_tokens
    if query_count > 0:
        parsed["tool_search"] = query_count
    return parsed or None


class OpenAICompatibleChatProvider:
    """One request per complete call; SDK retries disabled for visible budget accounting."""

    def __init__(
        self,
        config: ModelConfig,
        api_key: str,
        *,
        client: AsyncOpenAI | None = None,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        if not api_key.strip():
            raise ValueError("An API key is required for the real model provider")
        self.config = config
        self._api_key = api_key
        self._owns_client = client is None
        self._owns_http_client = client is None and http_client is None
        self._http_client: httpx.AsyncClient | None = (
            http_client
            if http_client is not None
            else (
                httpx.AsyncClient(
                    timeout=config.request_timeout_seconds,
                    follow_redirects=False,
                )
                if client is None
                else None
            )
        )
        self._client = (
            client.with_options(max_retries=0)
            if client is not None
            else AsyncOpenAI(
                api_key=api_key,
                base_url=config.base_url,
                timeout=config.request_timeout_seconds,
                max_retries=0,
                http_client=self._http_client,
            )
        )

    def capabilities(self) -> ModelCapabilities:
        settings: JSONDict = {"model": self.config.model}
        if self.config.provider == "deepseek":
            settings["thinking"] = self.config.thinking
            if self._thinking_enabled:
                settings["reasoning_effort"] = self.config.reasoning_effort
        elif self.config.provider == "gemini":
            settings["thinking"] = "enabled"
            settings["reasoning_effort"] = self._gemini_effort()
        return ModelCapabilities(
            tool_calling=self.config.supports_tools,
            streaming=self.config.supports_streaming,
            parallel_tool_calls=False,
            context_window_tokens=self.config.context_window_tokens,
            requires_reasoning_history=self._thinking_enabled,
            request_settings=settings,
            web_search=self._web_search_available,
            web_search_tool_name=GOOGLE_SEARCH if self._is_gemini else DS_SEARCH,
        )

    @property
    def _is_gemini(self) -> bool:
        return self.config.provider == "gemini"

    @property
    def _gemini_supports_minimal(self) -> bool:
        return self._is_gemini and self.config.model == "gemini-helium"

    def _gemini_effort(self) -> str:
        if self.config.reasoning_effort == "minimal":
            return "minimal" if self._gemini_supports_minimal else "low"
        if self.config.reasoning_effort in {"low", "medium", "high", "xhigh"}:
            return self.config.reasoning_effort
        return "xhigh" if self.config.reasoning_effort == "max" else "high"

    @property
    def _web_search_available(self) -> bool:
        if not self.config.supports_tools:
            return False
        if self.config.provider == "deepseek" and self.config.model == "deepseek-flash":
            return True
        return self.config.provider == "gemini" and self.config.model in {
            "gemini-4-neon",
            "gemini-helium",
        }

    def _gemini_generate_content_url(self) -> str:
        base = self.config.base_url.rstrip("/")
        if base.endswith("/openai"):
            base = base[: -len("/openai")]
        return f"{base}/models/{self.config.model}:generateContent"

    async def _complete_gemini_web_search(self, request: ModelRequest) -> AssistantReply:
        if not self._web_search_available or request.tools:
            raise ProviderError("Gemini Google Search requires a separate Gemini request")
        if len(request.messages) != 1 or request.messages[0].role != "user":
            raise ProviderError("Gemini Google Search accepts one public query")
        payload: JSONDict = {
            "contents": [
                {
                    "role": "user",
                    "parts": [{"text": request.messages[0].content}],
                }
            ],
            "tools": [{"googleSearch": {}}],
            "generationConfig": {
                "maxOutputTokens": min(request.max_output_tokens, self.config.max_output_tokens),
                "thinkingConfig": {"thinkingLevel": "low"},
            },
        }
        headers = {
            "x-goog-api-key": self._api_key,
            "Content-Type": "application/json",
        }
        http_client = self._http_client or getattr(self._client, "_client", None)
        if not isinstance(http_client, httpx.AsyncClient):
            raise ProviderError("Gemini Google Search requires an async HTTP client")
        try:
            response = await http_client.post(
                self._gemini_generate_content_url(),
                headers=headers,
                json=payload,
                timeout=self.config.request_timeout_seconds,
            )
        except httpx.TimeoutException as exc:
            raise ProviderError(
                "Model request timed out; no response was committed", retryable=True
            ) from exc
        except httpx.HTTPError as exc:
            raise ProviderError(
                "Model connection failed; no response was committed", retryable=True
            ) from exc

        if response.status_code >= 400:
            raise ProviderError(
                f"Model API returned HTTP {response.status_code}; check provider configuration",
                retryable=response.status_code in (408, 409, 429)
                or 500 <= response.status_code <= 599,
                retry_after_seconds=parse_retry_after(response.headers.get("retry-after")),
                status_code=response.status_code,
            )
        try:
            data = response.json()
        except ValueError as exc:
            raise ProviderError(
                "Model protocol failed; no response was committed", retryable=False
            ) from exc
        if not isinstance(data, dict):
            raise ProviderError(
                "Model protocol failed; no response was committed", retryable=False
            )
        candidates = data.get("candidates")
        if not isinstance(candidates, list) or not candidates or not isinstance(candidates[0], dict):
            usage = _gemini_usage_fields(data, query_count=0)
            raise ProviderError(
                "Expected at least one candidate from Gemini Google Search", usage=usage
            )
        candidate = candidates[0]
        sources, query_count = _gemini_public_sources(candidate)
        usage = _gemini_usage_fields(data, query_count=query_count)
        content = candidate.get("content")
        text_parts: list[str] = []
        if isinstance(content, dict) and isinstance(content.get("parts"), list):
            for part in content["parts"]:
                if (
                    isinstance(part, dict)
                    and isinstance(part.get("text"), str)
                    and not part.get("thought")
                ):
                    text_parts.append(part["text"])
        raw_finish = candidate.get("finishReason")
        if raw_finish == "STOP":
            stop_reason = "stop"
        elif raw_finish == "MAX_TOKENS":
            stop_reason = "length"
        elif isinstance(raw_finish, str) and raw_finish:
            stop_reason = raw_finish.lower()
        else:
            stop_reason = "stop"
        model_version = data.get("modelVersion")
        return AssistantReply(
            text="".join(text_parts).strip(),
            stop_reason=stop_reason,
            usage=usage,
            provider_model=model_version if isinstance(model_version, str) else self.config.model,
            web_sources=sources,
        )

    @property
    def _thinking_enabled(self) -> bool:
        return self.config.provider == "deepseek" and self.config.thinking == "enabled"

    def _vendor_parameters(self, *, disable_thinking: bool = False) -> JSONDict | None:
        if self.config.provider == "gemini":
            # Gemini 4 / Helium cannot disable thinking ("none" is rejected);
            # use the lowest supported tier ("minimal" on Helium, "low" on Neon)
            # when a caller requests disable_thinking.
            lowest = "minimal" if self._gemini_supports_minimal else "low"
            return {"reasoning_effort": lowest if disable_thinking else self._gemini_effort()}
        if self.config.provider != "deepseek":
            return None
        if disable_thinking:
            return {"thinking": {"type": "disabled"}}
        body: JSONDict = {"thinking": {"type": self.config.thinking}}
        if self._thinking_enabled:
            body["reasoning_effort"] = self.config.reasoning_effort
        return body

    def _messages(self, request: ModelRequest) -> list[ChatCompletionMessageParam]:
        include_reasoning = (
            self._thinking_enabled and not request.disable_thinking and bool(request.tools)
        )
        include_provider_extra = self._is_gemini
        history = thinking_history(request.messages) if include_reasoning else request.messages
        return cast(
            list[ChatCompletionMessageParam],
            [
                serialize_message(
                    message,
                    include_reasoning=include_reasoning,
                    include_provider_extra=include_provider_extra,
                )
                for message in history
            ],
        )

    async def complete(self, request: ModelRequest) -> AssistantReply:
        if request.tools and not self.config.supports_tools:
            raise ProviderError("Configured provider does not support function tools")
        tools = list(request.tools)
        extra_body = self._vendor_parameters(disable_thinking=request.disable_thinking)
        if request.web_search:
            if self._is_gemini:
                return await self._complete_gemini_web_search(request)
            if not self._web_search_available or tools:
                raise ProviderError(
                    "DeepSeek server search requires a separate DeepSeek Flash request"
                )
            if len(request.messages) != 1 or request.messages[0].role != "user":
                raise ProviderError("DeepSeek server search accepts one public query")
            tools = [{"type": "deepseek_web_search"}]
            extra_body = {"thinking": {"type": "disabled"}}
        try:
            response = await self._client.chat.completions.create(
                model=self.config.model,
                messages=self._messages(request),
                tools=(cast(list[ChatCompletionToolUnionParam], tools) if tools else omit),
                max_tokens=min(request.max_output_tokens, self.config.max_output_tokens),
                stream=False,
                extra_body=extra_body,
            )
        except (APIError, httpx.HTTPError) as exc:
            raise _provider_failure(exc) from exc
        usage = usage_fields(response.usage) if response.usage is not None else None
        if not response.choices or len(response.choices) != 1:
            raise ProviderError("Expected exactly one complete assistant choice", usage=usage)
        choice = response.choices[0]
        if choice.finish_reason is None:
            raise ProviderError("Model response did not include a complete stop reason")
        calls: list[ToolCall] = []
        seen: set[str] = set()
        raw_calls = choice.message.tool_calls or []
        reserved_ids = {item.id for item in raw_calls if item.id} if self._is_gemini else set()
        for idx, call in enumerate(raw_calls):
            if call.type != "function":
                raise ProviderError("Provider returned an unsupported tool call type")
            call_id = call.id or (generated_call_id(idx, reserved_ids) if self._is_gemini else "")
            if not call_id or not call.function.name or call_id in seen:
                raise ProviderError("Provider returned an invalid or duplicate tool call ID")
            seen.add(call_id)
            calls.append(
                ToolCall(
                    call_id,
                    call.function.name,
                    call.function.arguments,
                    provider_extra=extract_extra_content(call) if self._is_gemini else None,
                )
            )
        finish_reason = choice.finish_reason
        if self._is_gemini and calls and finish_reason == "stop":
            finish_reason = "tool_calls"
        if finish_reason != "length" and bool(calls) != (finish_reason == "tool_calls"):
            raise ProviderError(
                "Model response tool calls do not match its stop reason", usage=usage
            )
        reasoning = None
        if self._thinking_enabled and not request.disable_thinking and request.tools:
            value = getattr(choice.message, "reasoning_content", None)
            if isinstance(value, str):
                reasoning = value
            elif finish_reason in {"stop", "tool_calls", "end_turn"}:
                raise ProviderError(
                    "DeepSeek thinking response omitted the reasoning field required for tool conversations",
                    usage=usage,
                )
        provider_extra = extract_extra_content(choice.message) if self._is_gemini else None
        return AssistantReply(
            text=choice.message.content or "",
            tool_calls=tuple(calls),
            stop_reason=finish_reason,
            usage=usage,
            reasoning_content=reasoning,
            provider_extra=provider_extra,
            provider_model=response.model,
            provider_fingerprint=response.system_fingerprint,
            web_sources=_public_sources(choice.message) if request.web_search else (),
        )

    async def stream(self, request: ModelRequest) -> AsyncIterator[ModelStreamEvent]:
        if request.web_search or not self.config.supports_streaming:
            # Explicitly configured fallback produces one complete response, with no
            # intermediate arguments or pretend streamed network request.
            reply = await self.complete(request)
            yield ModelStreamEvent("response.completed", reply=reply)
            return
        if request.tools and not self.config.supports_tools:
            raise ProviderError("Configured provider does not support function tools")
        accumulator = ChatCompletionAccumulator(
            max_output_tokens=min(request.max_output_tokens, self.config.max_output_tokens),
            capture_reasoning=(
                self._thinking_enabled and not request.disable_thinking and bool(request.tools)
            ),
            capture_provider_extra=self._is_gemini,
            normalize_tool_finish=self._is_gemini,
            detect_repetition=request.detect_repetition,
        )
        try:
            response = await self._client.chat.completions.create(
                model=self.config.model,
                messages=self._messages(request),
                tools=(
                    cast(list[ChatCompletionToolUnionParam], list(request.tools))
                    if request.tools
                    else omit
                ),
                max_tokens=min(request.max_output_tokens, self.config.max_output_tokens),
                stream=True,
                stream_options={"include_usage": True},
                extra_body=self._vendor_parameters(disable_thinking=request.disable_thinking),
            )
            async with response:
                async for chunk in response:
                    text = accumulator.feed(chunk)
                    if text:
                        yield ModelStreamEvent("text.delta", text=text)
            reply = accumulator.finish()
        except (APIError, httpx.HTTPError) as exc:
            raise _provider_failure(
                exc, usage=accumulator.usage, partial_stream=accumulator.partial
            ) from exc
        except (AttributeError, TypeError, ValueError) as exc:
            raise ProviderError(
                "Model stream returned invalid protocol data; no response was committed",
                usage=accumulator.usage,
                partial_stream=accumulator.partial,
            ) from exc
        yield ModelStreamEvent("response.completed", reply=reply)

    async def aclose(self) -> None:
        try:
            if self._owns_client:
                await self._client.close()
        finally:
            if self._owns_http_client and self._http_client is not None:
                await self._http_client.aclose()
