"""A gateway wrapper that counts what a job costs: calls, tokens and wall time, per role
and per model. The verifier reports this per case (spec: track cost per verified case).
"""

from __future__ import annotations

import time
from collections import Counter
from dataclasses import dataclass, field
from typing import Any

from pydantic import BaseModel

from whodunit.llm.gateway import LLMError, LLMGateway, LLMResponse, Message
from whodunit.llm.roles import Role


@dataclass
class Meter:
    calls: Counter[str] = field(default_factory=Counter)
    """Per role."""
    failures: Counter[str] = field(default_factory=Counter)
    models: Counter[str] = field(default_factory=Counter)
    """Successful calls per model that served them."""
    input_tokens: int = 0
    output_tokens: int = 0
    seconds: float = 0.0

    @property
    def total_calls(self) -> int:
        return sum(self.calls.values())

    @property
    def hosted_calls(self) -> int:
        return sum(n for m, n in self.models.items() if not m.startswith(("ollama", "fake")))

    def to_dict(self) -> dict[str, Any]:
        return {
            "calls": self.total_calls,
            "calls_by_role": dict(self.calls),
            "failures": dict(self.failures),
            "calls_by_model": dict(self.models),
            "hosted_calls": self.hosted_calls,
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "seconds": round(self.seconds, 1),
        }


class MeteredGateway:
    def __init__(self, inner: LLMGateway, meter: Meter | None = None):
        self.inner = inner
        self.meter = meter or Meter()

    async def complete[T: BaseModel](
        self,
        role: Role,
        messages: list[Message],
        *,
        response_model: type[T] | None = None,
        max_tokens: int | None = None,
    ) -> LLMResponse[T]:
        m = self.meter
        m.calls[role.value] += 1
        start = time.perf_counter()
        try:
            response = await self.inner.complete(
                role, messages, response_model=response_model, max_tokens=max_tokens
            )
        except LLMError:
            m.failures[role.value] += 1
            raise
        finally:
            m.seconds += time.perf_counter() - start
        m.models[response.model] += 1
        m.input_tokens += response.usage.input_tokens
        m.output_tokens += response.usage.output_tokens
        return response
