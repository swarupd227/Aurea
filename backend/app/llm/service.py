"""The LLM service the rest of the platform calls.

Responsibilities:
  * choose the model for a task class (advice / narrative / classify), honouring per-firm
    overrides set in the Admin console;
  * resolve the API key from the firm's in-app config first, then the environment;
  * route to the default provider (Anthropic) and fall back to a secondary provider;
  * ALWAYS return something usable — when no key is configured or a call fails, it returns a
    deterministic, clearly-labelled fallback so regulated workflows still produce an artefact."""
from __future__ import annotations

import time

from typing import Any, AsyncGenerator, Callable

from app.llm import platform_key
from app.core.config import settings
from app.core.logging import get_logger
from app.llm import fingerprint
from app.llm.base import LLMMessage, LLMResult
from app.llm.providers import get_provider
from app.llm.redaction import NOTE, Masker, StreamRestorer

log = get_logger("aurea.llm")

TASK_DEFAULTS = {
    "advice": settings.model_advice,
    "narrative": settings.model_narrative,
    "classify": settings.model_classify,
}


def route_of(task: str) -> str:
    """The routing task a caller's task is routed as: itself if it is one of the three, else advice."""
    return task if task in TASK_DEFAULTS else "advice"


def firm_llm_creds(firm) -> dict:
    """Credentials for a firm: its in-app config (Admin) first, then the platform's default (B-641, `platform_key`), which
    falls back to the deployment's."""
    cfg = (getattr(firm, "llm_config", None) or {})
    return {
        "anthropic_api_key": cfg.get("anthropic_api_key") or platform_key.current(),
        "openai_api_key": cfg.get("openai_api_key") or settings.openai_api_key,
    }


class LLMService:
    def __init__(self) -> None:
        self.primary = "anthropic"
        self.secondary = "openai"

    def model_for(self, task: str, firm_model_config: dict | None = None) -> str:
        """The model a task runs on: the firm's routing, else the platform's default. A caller's own label for its work
        ("client_comms", "glide_path_memo") is not a route, so it runs as advice, on the firm's model for advice: before
        B-602 such a call took the platform's default and passed the firm's routing by."""
        task = route_of(task)
        if firm_model_config and firm_model_config.get(task):
            return firm_model_config[task]
        return TASK_DEFAULTS[task]

    def _keys(self, creds: dict | None) -> dict:
        creds = creds or {}
        return {
            "anthropic": creds.get("anthropic_api_key") or platform_key.current(),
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
        prompt_fp: str | None = None,
        schema: dict | None = None,
    ) -> LLMResult:
        """`schema` asks for tool-shaped output (B-625): the result's `data` is the schema's shape, unmasked, and None when
        the model gave none or was cut off. `prompt_fp` is the fingerprint of the caller's instructions as written, where it has a template; without one
        the system text as given is fingerprinted, before masking, so the same instructions read the same every call."""
        model = self.model_for(task, firm_model_config)
        keys = self._keys(creds)
        prompt_fp = prompt_fp or fingerprint.of(system)

        # Personal data is masked before anything leaves the process (llm/redaction.py). `mask` has no default, so a
        # new caller cannot send text without saying what is hidden in it.
        system, prompt = mask.system(system), mask.mask(prompt)
        if mask.count:
            system += NOTE
        messages = [LLMMessage(role="user", content=prompt)]
        request_fp = fingerprint.request(system, prompt)      # what would leave the process, already masked

        # Cost cap reached → don't call a live model; fall through to the deterministic path.
        providers = () if force_fallback else (
            (self.primary,) if not allow_fallback else (self.primary, self.secondary))
        began = time.perf_counter()      # the caller's wait for the whole answer, a provider that failed first included
        for provider_name in providers:
            key = keys["anthropic"] if provider_name == "anthropic" else keys["openai"]
            if not key:
                continue
            provider = get_provider(provider_name)
            use_model = model if provider_name == "anthropic" else settings.openai_model
            try:
                result = await provider.complete(
                    system=system, messages=messages, model=use_model, api_key=key,
                    max_tokens=max_tokens, temperature=temperature, **({"schema": schema} if schema else {}),
                )
                result.text = mask.restore(result.text)
                if result.data is not None:
                    import json

                    # A structure cut off at the length limit is incomplete, so it is not handed on as data.
                    result.data = None if result.cut_off else json.loads(mask.restore(json.dumps(result.data)))
                result.redacted_count = mask.count
                result.prompt_fp, result.request_fp = prompt_fp, request_fp
                result.latency_ms = _ms(began)
                return result
            except Exception as exc:  # pragma: no cover - network dependent
                log.warning("llm_provider_failed", provider=provider_name, error=str(exc))
                continue

        text = fallback() if fallback else _generic_fallback(system, prompt)
        return LLMResult(text=text, model="deterministic-fallback", provider="none", is_fallback=True,
                         stop_reason="cost_cap" if force_fallback else "fallback", prompt_fp=prompt_fp)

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
        force_fallback: bool = False,
        prompt_fp: str | None = None,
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

        The final "done" event says what the call ran on (B-602): the model, the provider, the tokens, and fingerprints
        of the instructions, the tools offered and what was sent. `force_fallback` is the firm's cost cap reached: no
        model is called, and the reply says so.

        The instructions and the tool catalogue are sent marked for the provider's prompt cache (B-633, llm/providers.py).
        The marks are added as the request leaves and are in none of the three fingerprints, which are taken here from
        the instructions, the messages and the catalogue as the caller gave them.
        """
        model = self.model_for(task, firm_model_config)
        key = self._keys(creds)["anthropic"]
        ran_on = {"prompt_fp": prompt_fp or fingerprint.of(system), "tools_fp": fingerprint.tools(tools)}
        if force_fallback or not key:
            yield {"type": "text", "text": COST_CAP_REACHED if force_fallback else _generic_fallback(system, "")}
            yield {"type": "done", "tool_uses": [], "content_blocks": [], "stop_reason": "cost_cap" if force_fallback else "fallback",
                   "model": "deterministic-fallback", "provider": "none", "is_fallback": True, "usage": {},
                   "redacted_count": 0, "request_fp": None, "latency_ms": None, "first_token_ms": None, "temperature": None, **ran_on}
            return

        system, messages = mask.system(system), mask.mask_messages(messages)
        if mask.count:
            system += NOTE
        ran_on = {**ran_on, "model": model, "provider": "anthropic", "is_fallback": False,
                  "request_fp": fingerprint.request(system, messages, tools)}
        restorer = StreamRestorer(mask)
        provider = get_provider("anthropic")
        # Timed from the request leaving (B-602): to the first words the model streamed, and to the whole answer. A round
        # that streamed no words (it only asked for tools) has no first-token time.
        began, first_token_ms = time.perf_counter(), None
        try:
            async for event in provider.stream(
                system=system, messages=messages, model=model, api_key=key,
                tools=tools, max_tokens=max_tokens, temperature=temperature,
            ):
                if event["type"] == "text":
                    if first_token_ms is None:
                        first_token_ms = _ms(began)
                    text = restorer.feed(event["text"])
                    if text:
                        yield {"type": "text", "text": text}
                    continue
                rest = restorer.flush()
                if rest:
                    yield {"type": "text", "text": rest}
                yield {**event, "tool_uses": [{**t, "input": mask.restore_value(t["input"])} for t in event["tool_uses"]],
                       "content_blocks": mask.restore_blocks(event["content_blocks"]),
                       "redacted_count": mask.count, "latency_ms": _ms(began), "first_token_ms": first_token_ms, **ran_on}
        except Exception as exc:  # pragma: no cover - network dependent
            log.warning("llm_stream_failed", error=str(exc))
            yield {"type": "text", "text": f"I hit an error talking to the model ({exc}). Please try again."}
            yield {"type": "done", "tool_uses": [], "content_blocks": [], "stop_reason": "error", "usage": {},
                   "redacted_count": mask.count, "latency_ms": None, "first_token_ms": first_token_ms, "temperature": None, **ran_on}


# Said in place of a reply when the firm's monthly model cost cap is reached (core/foundation.py, rulebook.SETTINGS).
COST_CAP_REACHED = ("The firm's monthly model cost cap has been reached, so I can't answer in words until an administrator "
                    "raises it. Nothing was read or changed.")


def _ms(began: float) -> int:
    return int(round((time.perf_counter() - began) * 1000))


def _generic_fallback(system: str, prompt: str) -> str:
    return (
        "[Deterministic fallback — no LLM provider configured]\n\n"
        "An AI-authored narrative is unavailable because no model provider is connected. "
        "The structured data, evidence and lineage behind this item remain complete and "
        "auditable; configure an Anthropic API key in Configuration → Models to enable "
        "plain-language rationale."
    )


llm_service = LLMService()
