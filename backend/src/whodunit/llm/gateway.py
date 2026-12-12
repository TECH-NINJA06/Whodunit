"""The one interface every component uses to talk to a model."""

from __future__ import annotations

import json
import re
from typing import Literal, Protocol

from pydantic import BaseModel, ConfigDict, ValidationError

from whodunit.llm.roles import Role


class Message(BaseModel):
    model_config = ConfigDict(frozen=True)

    role: Literal["system", "user", "assistant"]
    content: str


class Usage(BaseModel):
    model_config = ConfigDict(frozen=True)

    input_tokens: int = 0
    output_tokens: int = 0


class Attempt(BaseModel):
    """One model tried while serving a call; failed attempts explain fallbacks."""

    model_config = ConfigDict(frozen=True)

    model: str
    ok: bool
    error: str | None = None
    latency_ms: float = 0.0


class LLMResponse[T: BaseModel](BaseModel):
    """What a gateway returns. ``parsed`` is set when a response_model was requested."""

    role: Role
    model: str
    text: str
    parsed: T | None = None
    usage: Usage = Usage()
    latency_ms: float = 0.0
    """Wall time for the whole call, including failed attempts."""
    attempts: tuple[Attempt, ...] = ()


class LLMError(RuntimeError):
    """A model call failed."""


class StructuredOutputError(LLMError):
    """The model's reply did not validate against the requested response_model."""

    def __init__(self, response_model: type[BaseModel], text: str, cause: Exception):
        self.response_model = response_model
        self.text = text
        super().__init__(
            f"reply does not match {response_model.__name__}: {cause}\n--- reply ---\n{text[:2000]}"
        )


class AllModelsFailedError(LLMError):
    """Every model in a role's chain was skipped or failed."""

    def __init__(self, role: Role, attempts: list[Attempt]):
        self.role = role
        self.attempts = attempts
        detail = "\n".join(f"  - {a.model}: {a.error}" for a in attempts) or "  (empty chain)"
        super().__init__(f"no model could serve role {role.value!r}:\n{detail}")


class LLMGateway(Protocol):
    async def complete[T: BaseModel](
        self,
        role: Role,
        messages: list[Message],
        *,
        response_model: type[T] | None = None,
        max_tokens: int | None = None,
    ) -> LLMResponse[T]:
        """Run one completion for ``role``.

        With ``response_model``, the model is asked for JSON matching that schema, and the
        reply is validated into ``LLMResponse.parsed`` (StructuredOutputError if it fails).
        """
        ...


_THINK = re.compile(r"<think>.*?(</think>|$)", re.DOTALL | re.IGNORECASE)


def strip_thinking(text: str) -> str:
    """Remove <think>...</think> blocks some local models put inline in the reply."""
    return _THINK.sub("", text).strip()


def schema_instruction(response_model: type[BaseModel]) -> str:
    schema = json.dumps(response_model.model_json_schema(), separators=(",", ":"))
    return (
        "Respond with one JSON object and nothing else: no prose, no code fence. "
        f"It must validate against this JSON Schema:\n{schema}"
    )


def with_schema_instruction(
    messages: list[Message], response_model: type[BaseModel]
) -> list[Message]:
    """Append the schema instruction to the first system message (or add one)."""
    instruction = schema_instruction(response_model)
    if messages and messages[0].role == "system":
        first = Message(role="system", content=f"{messages[0].content}\n\n{instruction}")
        return [first, *messages[1:]]
    return [Message(role="system", content=instruction), *messages]


def parse_structured[T: BaseModel](response_model: type[T], text: str) -> T:
    """Validate a JSON reply, tolerating a ```json fence or stray text around it."""
    body = strip_thinking(text)
    if body.startswith("```"):
        body = body.split("\n", 1)[1] if "\n" in body else ""
        body = body.rsplit("```", 1)[0]
    body = body.strip()
    if not body.startswith("{"):
        start, end = body.find("{"), body.rfind("}")
        if start != -1 and end > start:
            body = body[start : end + 1]
    try:
        return response_model.model_validate_json(body)
    except ValidationError as exc:
        raise StructuredOutputError(response_model, text, exc) from exc
