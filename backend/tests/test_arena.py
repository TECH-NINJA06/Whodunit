"""The agent-vs-agent arena: matchups, pinned model chains, the leaderboard."""

import asyncio

from test_verifier import gateway as scripted

from whodunit.arena import Matchup, allowed_models, leaderboard, matchup_settings, play_matchup
from whodunit.config import LOCAL, Settings
from whodunit.llm.roles import Role
from whodunit.verifier.detective import Profile


def test_each_side_is_pinned_to_its_one_model():
    settings = Settings(_env_file=None)
    m = Matchup(case_id="c", detective_model="groq/openai/gpt-oss-20b")
    pinned = matchup_settings(settings, m)
    assert pinned.chain_for(Role.DETECTIVE) == ["groq/openai/gpt-oss-20b"]
    assert pinned.chain_for(Role.SUSPECT) == [LOCAL]
    assert pinned.chain_for(Role.EXTRACTOR) == [LOCAL]  # extraction follows the suspects
    assert pinned.chain_for(Role.DIRECTOR) == settings.chain_for(Role.DIRECTOR)  # untouched


def test_only_configured_models_are_allowed():
    allowed = allowed_models(Settings(_env_file=None))
    assert LOCAL in allowed and "groq/openai/gpt-oss-20b" in allowed
    assert "openai/gpt-5" not in allowed


def test_a_matchup_plays_a_real_game(blackwood):
    m = Matchup(case_id=blackwood.world.case.id, profile=Profile.GOSSIP_FIRST)
    gw = scripted(blackwood, killer_for=lambda _s: "butler")
    record, session = asyncio.run(play_matchup(blackwood, gw, m))
    assert session.status == "closed" and record["session_id"] == session.id
    assert record["solved"] and record["profile"] == "gossip_first"
    assert record["detective_model"] == LOCAL == record["suspect_model"]
    assert record["cost"]["calls_by_role"]["detective"] > 0


def test_leaderboard_ranks_by_solve_rate_then_score():
    def rec(detective, solved, score):
        return {
            "detective_model": detective, "profile": "methodical", "suspect_model": "s",
            "solved": solved, "full_solve": False, "score": score, "actions_used": 30,
            "cost": {"calls": 100},
        }  # fmt: skip

    rows = leaderboard(
        [
            rec("weak", False, 0),
            rec("weak", True, 70),
            rec("strong", True, 90),
            rec("strong", True, 80),
        ]
    )
    assert [(r["detective_model"], r["solve_rate"], r["mean_score"]) for r in rows] == [
        ("strong", 1.0, 85.0),
        ("weak", 0.5, 35.0),
    ]
