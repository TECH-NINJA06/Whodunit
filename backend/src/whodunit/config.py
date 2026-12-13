"""Runtime settings, read from environment variables (prefix ``WHODUNIT_``) or ``.env``."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic import AliasChoices, Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

from whodunit.llm.quota import Limits
from whodunit.llm.roles import Role

# Conservative caps that stay under Gemini's free tier.
GEMINI_FREE_TIER_CAPS: dict[str, Limits] = {
    "gemini/gemini-3.5-flash": Limits(rpm=5, rpd=20, tpm=100_000),
    "gemini/gemini-3.5-flash-lite": Limits(rpm=10, rpd=100, tpm=100_000),
}
GEMINI_UNKNOWN_MODEL_CAPS = Limits(rpm=5, rpd=20, tpm=100_000)
# Groq's free plan never bills; pacing to its limits just avoids 429 churn.
GROQ_FREE_PLAN_CAPS = Limits(rpm=30, rpd=1_000, tpm=8_000)

LOCAL = "ollama_chat/qwen3.5:4b"
GROQ_STRONG = "groq/openai/gpt-oss-120b"
GROQ_SMALL = "groq/openai/gpt-oss-20b"
GEMINI_STRONG = "gemini/gemini-3.5-flash"
GEMINI_SMALL = "gemini/gemini-3.5-flash-lite"

_STRONG_CHAIN = f"{LOCAL},{GROQ_STRONG},{GEMINI_STRONG}"
_SMALL_CHAIN = f"{LOCAL},{GROQ_SMALL},{GEMINI_SMALL}"
# Hosted first: extraction recall was 88% on Groq gpt-oss-20b vs 41% on the local 4B.
_EXTRACTOR_CHAIN = f"{GROQ_SMALL},{GEMINI_SMALL},{LOCAL}"
# Hosted only: a 4B local judge makes the metrics noisy.
_EVALUATOR_CHAIN = f"{GEMINI_STRONG},{GEMINI_SMALL},{GROQ_STRONG}"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="WHODUNIT_", env_file=".env", extra="ignore", populate_by_name=True
    )

    # Writing a whole mystery is the hardest reasoning job in the system: hosted first.
    # The planner (cover stories, the most calls per case) uses the 20b model's own quota.
    models_director: str = f"{GROQ_STRONG},{GEMINI_STRONG},{LOCAL}"
    models_planner: str = f"{GROQ_SMALL},{GEMINI_SMALL},{LOCAL}"
    models_suspect: str = _STRONG_CHAIN
    models_extractor: str = _EXTRACTOR_CHAIN
    models_judge: str = _SMALL_CHAIN
    models_detective: str = _SMALL_CHAIN
    models_evaluator: str = _EVALUATOR_CHAIN

    groq_api_key: SecretStr | None = Field(
        default=None, validation_alias=AliasChoices("WHODUNIT_GROQ_API_KEY", "GROQ_API_KEY")
    )
    gemini_api_key: SecretStr | None = Field(
        default=None,
        validation_alias=AliasChoices(
            "WHODUNIT_GEMINI_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY"
        ),
    )
    ollama_base_url: str = "http://localhost:11434"
    ollama_num_ctx: int = Field(default=16_384, ge=2_048)
    """Ollama's default context window is far too small for 40-turn transcripts."""
    ollama_think: bool = False
    """Ollama thinking models (qwen3.5) spend minutes thinking unless this is off."""
    reasoning_effort: str = "low"
    """Passed to hosted reasoning models (gpt-oss, Gemini); dropped where unsupported."""

    quotas: dict[str, Limits] = Field(default_factory=lambda: dict(GEMINI_FREE_TIER_CAPS))
    """Hard client-side caps per model."""
    provider_default_quotas: dict[str, Limits] = Field(
        default_factory=lambda: {
            "gemini": GEMINI_UNKNOWN_MODEL_CAPS,
            "groq": GROQ_FREE_PLAN_CAPS,
        }
    )
    """Caps for any model of a provider that has no entry in ``quotas``."""
    usage_state_path: Path = Path(".whodunit/usage.json")
    """Where request counts are kept, so separate runs share one daily count."""

    database_url: str | None = None
    """Postgres for claims, finished sessions and ratings."""
    redis_url: str | None = None
    """Redis for live session state."""
    cases_dir: str = "cases"

    llm_max_tokens: int = Field(default=4_000, ge=1)
    llm_timeout_s: float = Field(default=120.0, gt=0)
    cooldown_s: float = Field(default=60.0, ge=0)
    """How long a model that hit a rate limit or connection error is skipped."""
    max_wait_s: float = Field(default=600.0, ge=0)
    """Longest one call waits for rate-limited models to come back before failing."""

    def chain_for(self, role: Role) -> list[str]:
        raw: str = getattr(self, f"models_{role.value}")
        return [m.strip() for m in raw.split(",") if m.strip()]


@lru_cache
def get_settings() -> Settings:
    return Settings()
