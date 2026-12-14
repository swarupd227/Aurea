"""The LLM service the rest of the platform calls.

Responsibilities:
  * choose the model for a task class (advice / narrative / classify), honouring per-firm
    overrides set in the Admin console;
  * resolve the API key from the firm's in-app config first, then the environment;
  * route to the default provider (Anthropic) and fall back to a secondary provider;
  * ALWAYS return something usable — when no key is configured or a call fails, it returns a
    deterministic, clearly-labelled fallback so regulated workflows still produce an artefact."""
from __future__ import annotations

from typing import Any, AsyncGenerator, Callable

from app.core.config import settings
from app.core.logging import get_logger
from app.llm.base import LLMMessage, LLMResult
from app.llm.providers import get_provider
from app.llm.redaction import NOTE, Masker, StreamRestorer

log = get_logger("aurea.llm")

TASK_DEFAULTS = {
    "advice": settings.model_advice,
    "narrative": settings.model_narrative,
    "classify": settings.model_classify,
}


def firm_llm_creds(firm) -> dict:
    """Credentials for a firm: its in-app config (Admin) overrides the environment."""
    cfg = (getattr(firm, "llm_config", None) or {})
    return {
        "anthropic_api_key": cfg.get("anthropic_api_key") or settings.anthropic_api_key,
        "openai_api_key": cfg.get("openai_api_key") or settings.openai_api_key,
    }


class LLMService:
    def __init__(self) -> None:
        self.primary = "anthropic"
        self.secondary = "openai"

    def model_for(self, task: str, firm_model_config: dict | None = None) -> str:
        if firm_model_config and firm_model_config.get(task):
            return firm_model_config[task]
        return TASK_DEFAULTS.get(task, settings.model_advice)

    def _keys(self, creds: dict | None) -> dict:
        creds = creds or {}
        return {
            "anthropic": creds.get("anthropic_api_key") or settings.anthropic_api_key,
            "openai": creds.get("openai_api_key") or settings.openai_api_key,
        }

    def enabled(self, creds: dict | None = None) -> bool:
        k = self._keys(creds)
        return bool(k["anthropic"] or k["openai"])

    async def generate(
        self,
        *,
        task: str,
        system: str,
        prompt: str,
        mask: Masker,
        firm_model_config: dict | None = None,
        creds: dict | None = None,
        max_tokens: int = 1200,
        temperature: float = 0.4,
        fallback: Callable[[], str] | None = None,
        allow_fallback: bool = True,
        force_fallback: bool = False,
    ) -> LLMResult:
        model = self.model_for(task, firm_model_config)
        keys = self._keys(creds)

        # Personal data is masked before anything leaves the process (llm/redaction.py). `mask` has no default, so a
        # new caller cannot send text without saying what is hidden in it.
        system, prompt = mask.system(system), mask.mask(prompt)
        if mask.count:
            system += NOTE
        messages = [LLMMessage(role="user", content=prompt)]

        # Cost cap reached → don't call a live model; fall through to the deterministic path.
        providers = () if force_fallback else (
            (self.primary,) if not allow_fallback else (self.primary, self.secondary))
        for provider_name in providers:
            key = keys["anthropic"] if provider_name == "anthropic" else keys["openai"]
            if not key:
                continue
            provider = get_provider(provider_name)
            use_model = model if provider_name == "anthropic" else settings.openai_model
            try:
                result = await provider.complete(
                    system=system, messages=messages, model=use_model, api_key=key,
                    max_tokens=max_tokens, temperature=temperature,
                )
                result.text = mask.restore(result.text)
                result.redacted_count = mask.count
                return result
            except Exception as exc:  # pragma: no cover - network dependent
                log.warning("llm_provider_failed", provider=provider_name, error=str(exc))
                continue

        text = fallback() if fallback else _generic_fallback(system, prompt)
        return LLMResult(text=text, model="deterministic-fallback", provider="none", is_fallback=True)

    async def stream(
        self,
        *,
        task: str,
        system: str,
        messages: list[dict[str, Any]],
        mask: Masker,
        tools: list[dict[str, Any]] | None = None,
        firm_model_config: dict | None = None,
        creds: dict | None = None,
        max_tokens: int = 1500,
        temperature: float = 0.4,
    ) -> AsyncGenerator[dict[str, Any], None]:
        """Stream a completion with optional native tool-use. Anthropic only — streaming
        multi-provider fallback isn't worth the complexity while it's the only configured
        provider in practice. `messages` is raw Anthropic-format dicts (see
        providers.stream()), not LLMMessage — a multi-round tool-use loop needs to pass
        back tool_use/tool_result content blocks, which LLMMessage's plain-string
        content can't carry. Yields {"type": "text"|"done", ...}. On failure, yields a
        single "done" event with no tool_uses and a fallback message wrapped as a
        "text" event first, so the caller's accumulation logic doesn't need a separate
        error path.

        What goes out is masked (llm/redaction.py) and what comes back is restored: the text as it streams, and the
        inputs of the tools asked for, so a tool runs on the real values.
        """
        model = self.model_for(task, firm_model_config)
        key = self._keys(creds)["anthropic"]
        if not key:
            yield {"type": "text", "text": _generic_fallback(system, "")}
            yield {"type": "done", "tool_uses": [], "content_blocks": [], "stop_reason": "fallback"}
            return

        system, messages = mask.system(system), mask.mask_messages(messages)
        if mask.count:
            system += NOTE
        restorer = StreamRestorer(mask)
        provider = get_provider("anthropic")
        try:
            async for event in provider.stream(
                system=system, messages=messages, model=model, api_key=key,
                tools=tools, max_tokens=max_tokens, temperature=temperature,
            ):
                if event["type"] == "text":
                    text = restorer.feed(event["text"])
                    if text:
                        yield {"type": "text", "text": text}
                    continue
                rest = restorer.flush()
                if rest:
                    yield {"type": "text", "text": rest}
                yield {**event, "tool_uses": [{**t, "input": mask.restore_value(t["input"])} for t in event["tool_uses"]],
                       "content_blocks": mask.restore_blocks(event["content_blocks"])}
        except Exception as exc:  # pragma: no cover - network dependent
            log.warning("llm_stream_failed", error=str(exc))
            yield {"type": "text", "text": f"I hit an error talking to the model ({exc}). Please try again."}
            yield {"type": "done", "tool_uses": [], "content_blocks": [], "stop_reason": "error"}


def _generic_fallback(system: str, prompt: str) -> str:
    return (
        "[Deterministic fallback — no LLM provider configured]\n\n"
        "An AI-authored narrative is unavailable because no model provider is connected. "
        "The structured data, evidence and lineage behind this item remain complete and "
        "auditable; configure an Anthropic API key in Configuration → Models to enable "
        "plain-language rationale."
    )


llm_service = LLMService()
