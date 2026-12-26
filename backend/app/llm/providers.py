"""Concrete LLM providers. Anthropic-first (spec §5 build posture), OpenAI optional.

API keys are passed in per call (resolved by the LLM service from the firm's in-app config or
the environment), so a key set in the Admin console takes effect without a restart."""
from __future__ import annotations

from typing import Any, AsyncGenerator

from app.core.config import settings
from app.core.logging import get_logger
from app.llm import prices
from app.llm.base import LLMMessage, LLMResult, is_cut_off

log = get_logger("aurea.llm")

# Cache one client per key so we don't rebuild on every call.
_anthropic_clients: dict[str, object] = {}
_openai_clients: dict[str, object] = {}


# Prompt caching (B-633). The provider reads a request as tools, then system, then messages, and caches the prefix up to
# a block marked like this, for five minutes from its last use. The conversation sends the same tool catalogue and the
# same instructions on every round, so both are marked: the catalogue's last tool, and the instructions. A prefix shorter
# than the model's minimum is not cached, with no error. The mark is added here, on the way out, and is no part of a
# tool's definition: the catalogue's fingerprint (llm/fingerprint.tools) reads names, descriptions and schemas only.
CACHE_MARK = {"type": "ephemeral"}


def cached_tools(tools: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The catalogue as sent: the same tools in the same order, the last one carrying the cache mark. A copy: the
    caller's list and its tools are left as they were."""
    return [*tools[:-1], {**tools[-1], "cache_control": dict(CACHE_MARK)}] if tools else tools


def cached_system(system: str) -> list[dict[str, Any]]:
    return [{"type": "text", "text": system, "cache_control": dict(CACHE_MARK)}]


def usage_of(usage) -> dict[str, int]:
    """The tokens a response reports. The cache counts are kept only where the provider gave them."""
    out = {"input_tokens": int(getattr(usage, "input_tokens", 0) or 0), "output_tokens": int(getattr(usage, "output_tokens", 0) or 0)}
    for key in ("cache_creation_input_tokens", "cache_read_input_tokens"):
        value = getattr(usage, key, None)
        if isinstance(value, int):
            out[key] = value
    return out


class AnthropicProvider:
    name = "anthropic"

    def _client(self, api_key: str):
        if api_key not in _anthropic_clients:
            from anthropic import AsyncAnthropic

            _anthropic_clients[api_key] = AsyncAnthropic(api_key=api_key)
        return _anthropic_clients[api_key]

    async def complete(
        self, *, system: str, messages: list[LLMMessage], model: str, api_key: str,
        max_tokens: int = 1024, temperature: float = 0.4, schema: dict | None = None,
    ) -> LLMResult:
        kwargs = dict(
            model=model, system=system, max_tokens=max_tokens,
            messages=[{"role": m.role, "content": m.content} for m in messages],
        )
        # A temperature goes only to a model known to accept one (llm/prices.accepts_temperature): the newer models
        # refuse it. The result says what was sent, so the call's record does (B-624).
        sent = temperature if prices.accepts_temperature(model) else None
        if sent is not None:
            kwargs["temperature"] = sent
        if schema:
            # Tool-shaped output (B-625): the model answers by calling the one tool, so the shape is the schema's and
            # nothing is fished out of free text.
            kwargs["tools"] = [{"name": schema["name"], "description": schema.get("description", ""), "input_schema": schema["input_schema"]}]
            kwargs["tool_choice"] = {"type": "tool", "name": schema["name"]}
        resp = await self._client(api_key).messages.create(**kwargs)
        text = "".join(b.text for b in resp.content if getattr(b, "type", "") == "text")
        data = next((b.input for b in resp.content if getattr(b, "type", "") == "tool_use"), None) if schema else None
        return LLMResult(text=text, model=model, provider=self.name, stop_reason=resp.stop_reason, data=data,
                         usage=usage_of(resp.usage), temperature=sent)

    async def stream(
        self, *, system: str, messages: list[dict[str, Any]], model: str, api_key: str,
        tools: list[dict[str, Any]] | None = None, max_tokens: int = 1024, temperature: float = 0.4,
    ) -> AsyncGenerator[dict[str, Any], None]:
        """Stream a completion. `messages` is raw Anthropic message-format dicts (not
        LLMMessage) — content may be a plain string or a list of content blocks
        (text/tool_use/tool_result), so a multi-round tool-use loop can pass back its
        own turn plus the tool results Claude is waiting on.

        Yields {"type": "text", "text": delta} chunks as prose arrives, then a final
        {"type": "done", "tool_uses": [...], "content_blocks": [...], "stop_reason": ...}.
        Tool-use input JSON is never streamed as text — the SDK's text_stream only
        carries text content blocks, so a tool call Claude decides to make is never
        partially visible to the user. content_blocks is Claude's full turn (text +
        tool_use, JSON-serializable dicts) for the caller to append as the next
        "assistant" message if it continues the loop with tool results.
        """
        kwargs: dict[str, Any] = dict(model=model, system=cached_system(system), max_tokens=max_tokens, messages=messages)
        sent = temperature if prices.accepts_temperature(model) else None
        if sent is not None:
            kwargs["temperature"] = sent
        if tools:
            kwargs["tools"] = cached_tools(tools)

        async with self._client(api_key).messages.stream(**kwargs) as stream:
            async for text in stream.text_stream:
                yield {"type": "text", "text": text}
            final = await stream.get_final_message()

        content_blocks = []
        tool_uses = []
        for b in final.content:
            btype = getattr(b, "type", "")
            if btype == "text":
                content_blocks.append({"type": "text", "text": b.text})
            elif btype == "tool_use":
                content_blocks.append({"type": "tool_use", "id": b.id, "name": b.name, "input": b.input})
                tool_uses.append({"id": b.id, "name": b.name, "input": b.input})

        usage = getattr(final, "usage", None)
        yield {
            "type": "done", "tool_uses": tool_uses, "content_blocks": content_blocks,
            "stop_reason": final.stop_reason, "usage": usage_of(usage), "temperature": sent,
        }


class OpenAIProvider:
    name = "openai"

    def _client(self, api_key: str):
        if api_key not in _openai_clients:
            from openai import AsyncOpenAI

            _openai_clients[api_key] = AsyncOpenAI(api_key=api_key)
        return _openai_clients[api_key]

    async def complete(
        self, *, system: str, messages: list[LLMMessage], model: str, api_key: str,
        max_tokens: int = 1024, temperature: float = 0.4, schema: dict | None = None,
    ) -> LLMResult:
        import json

        extra: dict[str, Any] = {}
        if schema:
            system = system + "\nAnswer with one JSON object matching this schema, and nothing else: " + json.dumps(schema["input_schema"])
            extra["response_format"] = {"type": "json_object"}
        resp = await self._client(api_key).chat.completions.create(
            model=model or settings.openai_model, max_tokens=max_tokens, temperature=temperature,
            messages=[{"role": "system", "content": system}]
            + [{"role": m.role, "content": m.content} for m in messages], **extra,
        )
        choice = resp.choices[0]
        # "length" is this provider's word for an answer cut off at the limit; the record keeps the one word for it.
        stop = "max_tokens" if choice.finish_reason == "length" else choice.finish_reason
        text = choice.message.content or ""
        data = None
        if schema and not is_cut_off(stop):      # half a structure is not handed on as data (B-625)
            try:
                parsed = json.loads(text)
                data = parsed if isinstance(parsed, dict) else None
            except ValueError:
                data = None
        return LLMResult(text=text, model=model, provider=self.name, stop_reason=stop, data=data,
                         temperature=temperature)


def get_provider(name: str) -> AnthropicProvider | OpenAIProvider | None:
    if name == "anthropic":
        return AnthropicProvider()
    if name == "openai":
        return OpenAIProvider()
    return None
