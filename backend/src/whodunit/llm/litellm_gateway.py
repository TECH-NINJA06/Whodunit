"""Provider-agnostic gateway over LiteLLM with an ordered fallback chain per role.

For each call it walks the role's chain (default: Ollama -> Groq -> Gemini):
  * models whose provider has no API key are skipped;
  * models in cooldown (recent rate limit, connection failure, timeout) are skipped;
  * a model that errors, returns nothing, or returns JSON that does not validate is
    recorded as a failed attempt, and the next model is tried.
Every attempt is returned on the response, so fallbacks are visible in traces and evals.

Sampling parameters (temperature, top_p) are not sent; variety comes from prompts.
Structured output uses plain JSON mode plus the schema in the prompt, because that is
the one form Ollama, Groq and Gemini all accept.
"""

from __future__ import annotations

import asyncio
import math
import re
import time
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel

from whodunit.llm.gateway import (
    AllModelsFailedError,
    Attempt,
    LLMError,
    LLMResponse,
    Message,
    StructuredOutputError,
    Usage,
    parse_structured,
    strip_thinking,
    with_schema_instruction,
)
from whodunit.llm.quota import QuotaGuard, estimate_tokens
from whodunit.llm.roles import Role

if TYPE_CHECKING:
    from whodunit.config import Settings

_PERMANENT = math.inf


def provider_of(model: str) -> str:
    return model.split("/", 1)[0] if "/" in model else ""


def is_local(model: str) -> bool:
    return provider_of(model) in {"ollama", "ollama_chat"}


class LiteLLMGateway:
    def __init__(
        self,
        settings: Settings | None = None,
        *,
        client: Any = None,
        quota: QuotaGuard | None = None,
    ):
        """``client`` stands in for the litellm module (tests); default imports litellm."""
        if client is None:
            try:
                import litellm as client
            except ImportError as exc:  # pragma: no cover - depends on install
                raise LLMError("LiteLLMGateway needs the 'llm' extra: uv sync --extra llm") from exc
        if settings is None:
            from whodunit.config import get_settings

            settings = get_settings()
        litellm = client
        litellm.drop_params = True  # drop params a provider does not support, don't fail
        litellm.suppress_debug_info = True
        self._litellm = litellm
        self._settings = settings
        self._cooldown_until: dict[str, float] = {}
        self.quota = quota or QuotaGuard(
            settings.quotas,
            default_for_provider=settings.provider_default_quotas,
            state_path=settings.usage_state_path,
        )

    # --- chain bookkeeping -------------------------------------------------------------

    def _blocked(self, model: str) -> str | None:
        """Reasons that waiting cannot fix: a missing key or a permanent error."""
        provider = provider_of(model)
        if provider == "groq" and self._settings.groq_api_key is None:
            return "skipped: GROQ_API_KEY not set"
        if provider == "gemini" and self._settings.gemini_api_key is None:
            return "skipped: GEMINI_API_KEY not set"
        if self._cooldown_until.get(model, 0.0) == _PERMANENT:
            return "skipped: disabled after a permanent error"
        return None

    def skip_reason(self, model: str, est_tokens: int = 0) -> str | None:
        """Why a model would be skipped right now, or None if it is usable."""
        blocked = self._blocked(model)
        if blocked:
            return blocked
        until = self._cooldown_until.get(model, 0.0)
        if until > time.monotonic():
            return f"skipped: cooling down for {until - time.monotonic():.0f}s"
        return self.quota.skip_reason(model, est_tokens)

    def _cool_down(self, model: str, exc: Exception) -> None:
        name = type(exc).__name__
        if name in {"AuthenticationError", "NotFoundError", "PermissionDeniedError"}:
            self._cooldown_until[model] = _PERMANENT
        elif name in {
            "RateLimitError",
            "APIConnectionError",
            "Timeout",
            "ServiceUnavailableError",
            "InternalServerError",
        }:
            delay = self._settings.cooldown_s
            if name == "RateLimitError":
                delay = retry_after_seconds(str(exc)) or delay
            self._cooldown_until[model] = time.monotonic() + delay

    def _kwargs(self, model: str, messages: list[Message], max_tokens: int) -> dict[str, Any]:
        s = self._settings
        kwargs: dict[str, Any] = {
            "model": model,
            "messages": [m.model_dump() for m in messages],
            "max_tokens": max_tokens,
            "timeout": s.llm_timeout_s,
        }
        provider = provider_of(model)
        if is_local(model):
            kwargs["api_base"] = s.ollama_base_url
            kwargs["think"] = s.ollama_think
            kwargs["num_ctx"] = s.ollama_num_ctx
        else:
            kwargs["reasoning_effort"] = s.reasoning_effort
        if provider == "groq" and s.groq_api_key is not None:
            kwargs["api_key"] = s.groq_api_key.get_secret_value()
        if provider == "gemini" and s.gemini_api_key is not None:
            kwargs["api_key"] = s.gemini_api_key.get_secret_value()
        return kwargs

    async def ping(self, model: str) -> Attempt:
        """Send a tiny prompt to one model, ignoring the chain. For `whodunit models --ping`."""
        messages = [Message(role="user", content="Reply with the single word: ready")]
        reason = self.skip_reason(model, estimate_tokens(messages[0].content))
        if reason:
            return Attempt(model=model, ok=False, error=reason)
        started = time.perf_counter()
        self.quota.record(model, estimate_tokens(messages[0].content))
        try:
            # Room for thinking models (Gemini 3.5, gpt-oss) to reason before answering.
            raw = await self._litellm.acompletion(**self._kwargs(model, messages, 1_000))
        except Exception as exc:
            return _failed(model, f"{type(exc).__name__}: {exc}", started)
        text = strip_thinking(raw.choices[0].message.content or "")
        if not text:
            return _failed(model, "empty reply", started)
        return Attempt(model=model, ok=True, latency_ms=_ms_since(started))

    # --- the call ----------------------------------------------------------------------

    async def complete[T: BaseModel](
        self,
        role: Role,
        messages: list[Message],
        *,
        response_model: type[T] | None = None,
        max_tokens: int | None = None,
    ) -> LLMResponse[T]:
        chain = self._settings.chain_for(role)
        prompt = with_schema_instruction(messages, response_model) if response_model else messages
        budget = max_tokens or self._settings.llm_max_tokens
        attempts: list[Attempt] = []
        call_started = time.perf_counter()

        response = await self._walk_chain(
            role, chain, prompt, response_model, budget, attempts, call_started
        )
        # If the chain is blocked only by things that pass (a rate-limit cooldown, a
        # per-minute cap), wait for the first model to come back and try again, up to
        # max_wait_s in total, rather than failing every call in the meantime.
        waited = 0.0
        while response is None and waited < self._settings.max_wait_s:
            wait = self._seconds_until_a_model_frees_up(chain, _prompt_tokens(prompt))
            if wait is None:
                break
            if wait > self._settings.max_wait_s - waited:
                break  # e.g. a daily limit: the provider says hours, not minutes
            await asyncio.sleep(wait)
            waited += wait
            response = await self._walk_chain(
                role, chain, prompt, response_model, budget, attempts, call_started
            )
        if response is None:
            raise AllModelsFailedError(role, attempts)
        return response

    def _seconds_until_a_model_frees_up(self, chain: list[str], est_tokens: int) -> float | None:
        now = time.monotonic()
        waits = []
        for model in chain:
            if self._blocked(model):
                continue
            cooldown = max(0.0, self._cooldown_until.get(model, 0.0) - now)
            if self.quota.skip_reason(model, est_tokens):
                quota_wait = self.quota.seconds_until_available(model, est_tokens)
                if quota_wait is None:
                    continue  # daily cap: nothing to wait for today
                cooldown = max(cooldown, quota_wait)
            waits.append(cooldown)
        return min(waits) + 0.05 if waits else None

    async def _walk_chain[T: BaseModel](
        self,
        role: Role,
        chain: list[str],
        prompt: list[Message],
        response_model: type[T] | None,
        budget: int,
        attempts: list[Attempt],
        call_started: float,
    ) -> LLMResponse[T] | None:
        est_tokens = _prompt_tokens(prompt)
        for model in chain:
            reason = self.skip_reason(model, est_tokens)
            if reason:
                attempts.append(Attempt(model=model, ok=False, error=reason))
                continue

            kwargs = self._kwargs(model, prompt, budget)
            if response_model is not None:
                kwargs["response_format"] = {"type": "json_object"}

            started = time.perf_counter()
            self.quota.record(model, est_tokens)  # counted even if the call then fails
            try:
                raw = await self._litellm.acompletion(**kwargs)
            except Exception as exc:  # LiteLLM maps provider errors onto its own classes
                self._cool_down(model, exc)
                attempts.append(_failed(model, f"{type(exc).__name__}: {exc}", started))
                continue

            text = strip_thinking(raw.choices[0].message.content or "")
            if not text:
                attempts.append(_failed(model, "empty reply", started))
                continue
            parsed = None
            if response_model is not None:
                try:
                    parsed = parse_structured(response_model, text)
                except StructuredOutputError as exc:
                    attempts.append(_failed(model, f"invalid JSON: {exc}", started))
                    continue

            attempts.append(Attempt(model=model, ok=True, latency_ms=_ms_since(started)))
            usage = getattr(raw, "usage", None)
            return LLMResponse[response_model or BaseModel](  # type: ignore[index]
                role=role,
                model=model,
                text=text,
                parsed=parsed,
                usage=Usage(
                    input_tokens=getattr(usage, "prompt_tokens", 0) or 0,
                    output_tokens=getattr(usage, "completion_tokens", 0) or 0,
                ),
                latency_ms=_ms_since(call_started),
                attempts=tuple(attempts),
            )
        return None


_RETRY_IN = re.compile(
    r"(?:try again|retry) in\s+(?:(\d+)h)?(?:(\d+)m(?!s))?(?:(\d+(?:\.\d+)?)(ms|s))?",
    re.IGNORECASE,
)
_RETRY_DELAY = re.compile(r"retryDelay\W+(\d+(?:\.\d+)?)s")


def retry_after_seconds(message: str) -> float | None:
    """Parse a provider's 'try again in 1m2.5s' (Groq) or 'retryDelay: 17s' (Gemini)."""
    if m := _RETRY_DELAY.search(message):
        return float(m.group(1)) + 0.5
    if (m := _RETRY_IN.search(message)) and any(m.groups()):
        hours, minutes, amount, unit = m.groups()
        seconds = int(hours or 0) * 3600 + int(minutes or 0) * 60
        if amount:
            seconds += float(amount) / (1000 if unit == "ms" else 1)
        return seconds + 0.5
    return None


def _prompt_tokens(messages: list[Message]) -> int:
    return estimate_tokens("".join(m.content for m in messages))


def _ms_since(started: float) -> float:
    return (time.perf_counter() - started) * 1000


def _failed(model: str, error: str, started: float) -> Attempt:
    return Attempt(model=model, ok=False, error=error[:500], latency_ms=_ms_since(started))
