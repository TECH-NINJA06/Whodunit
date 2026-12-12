from datetime import datetime

from whodunit.config import GEMINI_FREE_TIER_CAPS, Settings
from whodunit.llm.quota import PACIFIC, Limits, QuotaGuard
from whodunit.llm.roles import Role


class Clock:
    def __init__(self, t: float):
        self.t = t

    def __call__(self) -> float:
        return self.t


def pacific(y, mo, d, h, mi) -> float:
    return datetime(y, mo, d, h, mi, tzinfo=PACIFIC).timestamp()


def test_per_minute_cap_frees_after_the_window():
    clock = Clock(pacific(2026, 12, 13, 10, 0))
    g = QuotaGuard({"gemini/x": Limits(rpm=2)}, clock=clock)
    g.record("gemini/x", 10)
    g.record("gemini/x", 10)
    assert "per-minute cap" in g.skip_reason("gemini/x")
    assert 0 < g.seconds_until_available("gemini/x") <= 60
    clock.t += 61
    assert g.skip_reason("gemini/x") is None


def test_daily_cap_resets_at_midnight_pacific():
    clock = Clock(pacific(2026, 12, 13, 23, 58))
    g = QuotaGuard({"gemini/x": Limits(rpd=1)}, clock=clock)
    g.record("gemini/x", 10)
    assert "daily cap" in g.skip_reason("gemini/x")
    assert g.seconds_until_available("gemini/x") is None  # nothing to wait for today
    clock.t += 3 * 60  # 00:01 PT next day
    assert g.skip_reason("gemini/x") is None


def test_token_cap_counts_the_estimate_before_sending():
    g = QuotaGuard({"gemini/x": Limits(tpm=1_000)})
    g.record("gemini/x", 800)
    assert g.skip_reason("gemini/x", est_tokens=100) is None
    assert "token cap" in g.skip_reason("gemini/x", est_tokens=300)


def test_counts_persist_across_processes(tmp_path):
    path = tmp_path / "usage.json"
    first = QuotaGuard({"gemini/x": Limits(rpd=2)}, state_path=path)
    first.record("gemini/x", 5)
    first.record("gemini/x", 5)
    second = QuotaGuard({"gemini/x": Limits(rpd=2)}, state_path=path)
    assert "daily cap" in second.skip_reason("gemini/x")


def test_unlisted_gemini_models_get_the_provider_default():
    g = QuotaGuard({}, default_for_provider={"gemini": Limits(rpd=3)})
    assert g.limits_for("gemini/gemini-9-ultra") == Limits(rpd=3)
    assert g.limits_for("groq/openai/gpt-oss-120b") is None
    g.record("groq/openai/gpt-oss-120b", 10)  # uncapped models are not tracked
    assert g.skip_reason("groq/openai/gpt-oss-120b") is None


def test_every_gemini_model_in_every_chain_is_capped():
    s = Settings(_env_file=None)
    guard = QuotaGuard(s.quotas, default_for_provider=s.provider_default_quotas)
    gemini_models = {m for role in Role for m in s.chain_for(role) if m.startswith("gemini/")}
    assert gemini_models
    for model in gemini_models:
        limits = guard.limits_for(model)
        assert limits and limits.rpm and limits.rpd and limits.tpm, model
    assert set(GEMINI_FREE_TIER_CAPS) <= set(s.quotas)


def test_quotas_overridable_from_env(monkeypatch):
    monkeypatch.setenv("WHODUNIT_QUOTAS", '{"gemini/gemini-3.5-flash": {"rpm": 2, "rpd": 7}}')
    s = Settings(_env_file=None)
    assert s.quotas["gemini/gemini-3.5-flash"] == Limits(rpm=2, rpd=7)
