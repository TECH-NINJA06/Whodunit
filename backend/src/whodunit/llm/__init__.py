"""Role-based LLM access. Import LiteLLMGateway from whodunit.llm.litellm_gateway."""

from whodunit.llm.fake import FakeGateway
from whodunit.llm.gateway import (
    AllModelsFailedError,
    Attempt,
    LLMError,
    LLMGateway,
    LLMResponse,
    Message,
    StructuredOutputError,
    Usage,
    parse_structured,
    strip_thinking,
)
from whodunit.llm.roles import Role

__all__ = [
    "AllModelsFailedError",
    "Attempt",
    "FakeGateway",
    "LLMError",
    "LLMGateway",
    "LLMResponse",
    "Message",
    "Role",
    "StructuredOutputError",
    "Usage",
    "parse_structured",
    "strip_thinking",
]
