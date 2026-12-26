"""Concrete LLM providers. Anthropic-first (spec §5 build posture), OpenAI optional.

API keys are passed in per call (resolved by the LLM service from the firm's in-app config or
the environment), so a key set in the Admin console takes effect without a restart."""
from __future__ import annotations

from typing import Any, AsyncGenerator

from app.llm.prices import accepts_temperature
from app.core.config import settings
from app.core.logging import get_logger
from app.llm.base import LLMMessage, LLMResult

log = get_logger("aurea.llm")

# Cache one client per key so we don't rebuild on every call.
_anthropic_clients: dict[str, object] = {}
_openai_clients: dict[str, object] = {}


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
        # A model that refuses a temperature gets none, and the call records that none was sent (B-624).
        sent = temperature if accepts_temperature(model) else None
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
        return LLMResult(text=text, model=model, provider=self.name, stop_reason=resp.stop_reason, data=data, temperature=sent,
                         usage={"input_tokens": resp.usage.input_tokens,
                                "output_tokens": resp.usage.output_tokens})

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
        kwargs: dict[str, Any] = dict(model=model, system=system, max_tokens=max_tokens, messages=messages)
        sent = temperature if accepts_temperature(model) else None
        if sent is not None:
            kwargs["temperature"] = sent
        if tools:
            kwargs["tools"] = tools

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
            "stop_reason": final.stop_reason, "temperature": sent,
            "usage": {"input_tokens": int(getattr(usage, "input_tokens", 0) or 0),
                      "output_tokens": int(getattr(usage, "output_tokens", 0) or 0)},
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
        text = choice.message.content or ""
        data = None
        if schema and choice.finish_reason not in ("length",):
            try:
                parsed = json.loads(text)
                data = parsed if isinstance(parsed, dict) else None
            except ValueError:
                data = None
        return LLMResult(text=text, model=model, provider=self.name, stop_reason=choice.finish_reason, data=data,
                         temperature=temperature)


def get_provider(name: str) -> AnthropicProvider | OpenAIProvider | None:
    if name == "anthropic":
        return AnthropicProvider()
    if name == "openai":
        return OpenAIProvider()
    return None
