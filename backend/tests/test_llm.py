import asyncio
from types import SimpleNamespace

import pytest
from pydantic import BaseModel

from whodunit.config import Settings
from whodunit.llm import (
    AllModelsFailedError,
    FakeGateway,
    LLMError,
    Message,
    Role,
    StructuredOutputError,
    parse_structured,
    strip_thinking,
)
from whodunit.llm.litellm_gateway import LiteLLMGateway, retry_after_seconds
from whodunit.llm.quota import Limits, QuotaGuard


class Verdict(BaseModel):
    contradicts: bool
    reason: str


def run(coro):
    return asyncio.run(coro)


USER = [Message(role="user", content="Do these contradict?")]
GOOD_JSON = '{"contradicts": true, "reason": "two places at once"}'


# --- fake gateway --------------------------------------------------------------------


def test_fake_returns_queued_text_in_order():
    gw = FakeGateway({Role.SUSPECT: ["first", "second"]})
    assert run(gw.complete(Role.SUSPECT, USER)).text == "first"
    assert run(gw.complete(Role.SUSPECT, USER)).text == "second"
    assert [c.role for c in gw.calls] == [Role.SUSPECT, Role.SUSPECT]


def test_fake_parses_structured_replies():
    gw = FakeGateway({Role.JUDGE: [Verdict(contradicts=True, reason="pantry vs garden")]})
    response = run(gw.complete(Role.JUDGE, USER, response_model=Verdict))
    assert response.parsed == Verdict(contradicts=True, reason="pantry vs garden")


def test_fake_reply_can_depend_on_messages():
    gw = FakeGateway({Role.SUSPECT: [lambda msgs: msgs[-1].content.upper()]})
    assert run(gw.complete(Role.SUSPECT, USER)).text == "DO THESE CONTRADICT?"


def test_fake_fails_loudly_when_script_runs_out():
    with pytest.raises(LLMError, match="no reply queued for role 'director'"):
        run(FakeGateway().complete(Role.DIRECTOR, USER))


# --- parsing helpers -----------------------------------------------------------------


def test_bad_structured_reply_raises():
    with pytest.raises(StructuredOutputError):
        parse_structured(Verdict, '{"contradicts": "maybe"}')


@pytest.mark.parametrize(
    "text",
    [
        GOOD_JSON,
        f"```json\n{GOOD_JSON}\n```",
        f"<think>hmm, let me see</think>{GOOD_JSON}",
        f"Here you go: {GOOD_JSON} Hope that helps.",
    ],
)
def test_parse_structured_tolerates_wrappers(text):
    assert parse_structured(Verdict, text).contradicts is True


def test_strip_thinking_handles_unclosed_block():
    assert strip_thinking("<think>still thinking...") == ""
    assert strip_thinking("<think>x</think> Yes, sir.") == "Yes, sir."


# --- settings ------------------------------------------------------------------------


def _settings(**overrides) -> Settings:
    base = {"groq_api_key": None, "gemini_api_key": None, "cooldown_s": 60}
    return Settings(_env_file=None, **{**base, **overrides})


def test_every_role_has_a_chain_and_none_uses_anthropic():
    settings = _settings()
    for role in Role:
        chain = settings.chain_for(role)
        assert chain
        assert not any(m.startswith("anthropic/") for m in chain)


def test_default_chains_go_local_then_groq_then_gemini():
    chain = _settings().chain_for(Role.SUSPECT)
    assert [m.split("/")[0] for m in chain] == ["ollama_chat", "groq", "gemini"]


def test_chain_is_overridable(monkeypatch):
    monkeypatch.setenv("WHODUNIT_MODELS_SUSPECT", "ollama_chat/llama3, groq/x ")
    assert Settings(_env_file=None).chain_for(Role.SUSPECT) == ["ollama_chat/llama3", "groq/x"]


def test_provider_keys_read_from_standard_env_names(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "gsk-test")
    monkeypatch.setenv("GEMINI_API_KEY", "gem-test")
    s = Settings(_env_file=None)
    assert s.groq_api_key.get_secret_value() == "gsk-test"
    assert s.gemini_api_key.get_secret_value() == "gem-test"


# --- fallback gateway with a stand-in litellm ----------------------------------------


class RateLimitError(Exception):
    pass


class APIConnectionError(Exception):
    pass


class NotFoundError(Exception):
    pass


def _reply(content: str):
    return SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content=content))],
        usage=SimpleNamespace(prompt_tokens=10, completion_tokens=5),
    )


class StubLiteLLM:
    """Plays a script per model: each entry is reply text or an exception to raise."""

    def __init__(self, script: dict[str, list]):
        self.script = {model: list(items) for model, items in script.items()}
        self.calls: list[dict] = []

    async def acompletion(self, **kwargs):
        self.calls.append(kwargs)
        item = self.script[kwargs["model"]].pop(0)
        if isinstance(item, Exception):
            raise item
        return _reply(item)


LOCAL, GROQ, GEMINI = "ollama_chat/m", "groq/m", "gemini/m"
CHAIN = f"{LOCAL},{GROQ},{GEMINI}"


def _gateway(script, quota=None, **settings) -> tuple[LiteLLMGateway, StubLiteLLM]:
    stub = StubLiteLLM(script)
    s = _settings(**{"models_suspect": CHAIN, "models_evaluator": CHAIN, **settings})
    return LiteLLMGateway(s, client=stub, quota=quota or QuotaGuard({})), stub


def test_first_model_answers():
    gw, stub = _gateway({LOCAL: ["Good evening, sir."]})
    response = run(gw.complete(Role.SUSPECT, USER))
    assert response.model == LOCAL
    assert response.text == "Good evening, sir."
    assert [a.ok for a in response.attempts] == [True]
    call = stub.calls[0]
    assert call["think"] is False and call["api_base"].startswith("http")
    assert call["num_ctx"] >= 16_384
    assert "temperature" not in call


def test_falls_back_and_skips_providers_without_keys():
    gw, stub = _gateway(
        {LOCAL: [APIConnectionError("ollama down")], GEMINI: ["from gemini"]},
        gemini_api_key="gem",
    )
    response = run(gw.complete(Role.SUSPECT, USER))
    assert response.model == GEMINI
    assert [(a.model, a.ok) for a in response.attempts] == [
        (LOCAL, False),
        (GROQ, False),
        (GEMINI, True),
    ]
    assert "GROQ_API_KEY not set" in response.attempts[1].error
    assert stub.calls[-1]["api_key"] == "gem"
    assert stub.calls[-1]["reasoning_effort"] == "low"


def test_failed_model_cools_down_and_is_skipped_next_time():
    gw, stub = _gateway(
        {LOCAL: [RateLimitError("slow down")], GROQ: ["one", "two"]}, groq_api_key="gsk"
    )
    run(gw.complete(Role.SUSPECT, USER))
    second = run(gw.complete(Role.SUSPECT, USER))
    assert second.text == "two"
    assert "cooling down" in second.attempts[0].error
    assert sum(1 for c in stub.calls if c["model"] == LOCAL) == 1


def test_permanent_errors_disable_a_model():
    gw, _ = _gateway({LOCAL: [NotFoundError("no such model")], GROQ: ["ok"]}, groq_api_key="g")
    run(gw.complete(Role.SUSPECT, USER))
    assert "disabled" in gw.skip_reason(LOCAL)


def test_invalid_json_falls_through_to_next_model():
    gw, stub = _gateway({LOCAL: ["not json at all"], GROQ: [GOOD_JSON]}, groq_api_key="g")
    response = run(gw.complete(Role.EVALUATOR, USER, response_model=Verdict))
    assert response.model == GROQ
    assert response.parsed.contradicts is True
    assert "invalid JSON" in response.attempts[0].error
    # JSON mode is requested and the schema is in the prompt.
    assert stub.calls[0]["response_format"] == {"type": "json_object"}
    assert '"contradicts"' in stub.calls[0]["messages"][0]["content"]


def test_empty_or_thinking_only_reply_falls_through():
    gw, _ = _gateway({LOCAL: ["<think>hmm</think>"], GROQ: ["Yes, sir."]}, groq_api_key="g")
    assert run(gw.complete(Role.SUSPECT, USER)).text == "Yes, sir."


def test_all_models_failing_raises_with_every_attempt():
    gw, _ = _gateway({LOCAL: [NotFoundError("gone")]})
    with pytest.raises(AllModelsFailedError) as info:
        run(gw.complete(Role.SUSPECT, USER))
    assert len(info.value.attempts) == 3


def test_waits_out_a_cooldown_instead_of_failing():
    """Only Ollama is usable and it hiccups once: wait for it rather than fail."""
    gw, stub = _gateway({LOCAL: [APIConnectionError("busy"), "Back again, sir."]}, cooldown_s=0.05)
    response = run(gw.complete(Role.SUSPECT, USER))
    assert response.text == "Back again, sir."
    assert sum(1 for c in stub.calls if c["model"] == LOCAL) == 2


def test_does_not_wait_hours_for_a_daily_limit():
    gw, _ = _gateway({LOCAL: [RateLimitError("Limit on tokens per day. Please try again in 2h3m")]})
    started = __import__("time").perf_counter()
    with pytest.raises(AllModelsFailedError):
        run(gw.complete(Role.SUSPECT, USER))
    assert __import__("time").perf_counter() - started < 1.0


def test_does_not_wait_when_nothing_will_recover():
    gw, _ = _gateway({LOCAL: ["never reached"]})
    gw._cooldown_until[LOCAL] = float("inf")  # disabled for good
    with pytest.raises(AllModelsFailedError):
        run(gw.complete(Role.SUSPECT, USER))


def test_gemini_at_its_cap_is_never_called():
    quota = QuotaGuard({GEMINI: Limits(rpd=1)})
    gw, stub = _gateway(
        {LOCAL: [NotFoundError("no such model")], GEMINI: ["first", "second"]},
        quota=quota,
        gemini_api_key="gem",
    )
    assert run(gw.complete(Role.SUSPECT, USER)).text == "first"
    with pytest.raises(AllModelsFailedError) as info:
        run(gw.complete(Role.SUSPECT, USER))
    assert "daily cap reached" in info.value.attempts[-1].error
    assert sum(1 for c in stub.calls if c["model"] == GEMINI) == 1


def test_per_minute_cap_waits_instead_of_failing():
    quota = QuotaGuard({GEMINI: Limits(rpm=1)}, window_s=0.1)
    gw, _ = _gateway(
        {GEMINI: ["one", "two"]}, quota=quota, models_suspect=GEMINI, gemini_api_key="gem"
    )
    run(gw.complete(Role.SUSPECT, USER))
    assert run(gw.complete(Role.SUSPECT, USER)).text == "two"


def test_rate_limit_uses_the_providers_retry_hint():
    gw, _ = _gateway(
        {LOCAL: [RateLimitError("Rate limit reached. Please try again in 2.5s.")], GROQ: ["ok"]},
        groq_api_key="g",
    )
    run(gw.complete(Role.SUSPECT, USER))
    remaining = gw._cooldown_until[LOCAL] - __import__("time").monotonic()
    assert 2.0 < remaining <= 3.0


@pytest.mark.parametrize(
    ("message", "seconds"),
    [
        ("Please try again in 7.66s.", 8.16),
        ("Please try again in 1m2.5s.", 63.0),
        ("Please try again in 450ms", 0.95),
        ("Please try again in 2h0m0s", 7200.5),
        ('{"retryDelay": "17s"}', 17.5),
        ("something else went wrong", None),
    ],
)
def test_retry_after_parsing(message, seconds):
    assert retry_after_seconds(message) == (pytest.approx(seconds) if seconds else None)


@pytest.mark.slow
def test_real_litellm_module_loads(tmp_path):
    pytest.importorskip("litellm")
    gw = LiteLLMGateway(_settings(usage_state_path=tmp_path / "usage.json"))
    assert gw.skip_reason("groq/openai/gpt-oss-120b") == "skipped: GROQ_API_KEY not set"
