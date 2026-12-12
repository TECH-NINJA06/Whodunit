"""A scripted gateway for tests and offline runs. No network, fully deterministic."""

from __future__ import annotations

from collections import defaultdict, deque
from collections.abc import Callable
from dataclasses import dataclass

from pydantic import BaseModel

from whodunit.llm.gateway import LLMError, LLMResponse, Message, Usage, parse_structured
from whodunit.llm.roles import Role

Reply = str | BaseModel | Callable[[list[Message]], str | BaseModel]


@dataclass(frozen=True)
class RecordedCall:
    role: Role
    messages: list[Message]
    response_model: type[BaseModel] | None
    max_tokens: int | None


class FakeGateway:
    """Returns queued replies per role, in order, and records every call.

    A reply can be a string, a pydantic model (serialised to JSON), or a function of the
    messages that returns either. Running out of replies for a role raises LLMError, so a
    test fails loudly instead of silently reusing a stale reply.
    """

    def __init__(self, replies: dict[Role, list[Reply]] | None = None):
        self._queues: dict[Role, deque[Reply]] = defaultdict(deque)
        self.calls: list[RecordedCall] = []
        for role, items in (replies or {}).items():
            self.queue(role, *items)

    def queue(self, role: Role, *replies: Reply) -> None:
        self._queues[role].extend(replies)

    async def complete[T: BaseModel](
        self,
        role: Role,
        messages: list[Message],
        *,
        response_model: type[T] | None = None,
        max_tokens: int | None = None,
    ) -> LLMResponse[T]:
        self.calls.append(RecordedCall(role, list(messages), response_model, max_tokens))
        if not self._queues[role]:
            raise LLMError(f"FakeGateway has no reply queued for role {role.value!r}")
        reply = self._queues[role].popleft()
        if callable(reply) and not isinstance(reply, BaseModel):
            reply = reply(messages)
        text = reply.model_dump_json() if isinstance(reply, BaseModel) else reply
        parsed = parse_structured(response_model, text) if response_model else None
        return LLMResponse[response_model or BaseModel](  # type: ignore[index]
            role=role,
            model=f"fake/{role.value}",
            text=text,
            parsed=parsed,
            usage=Usage(),
        )
