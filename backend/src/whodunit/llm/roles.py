from enum import StrEnum


class Role(StrEnum):
    """Every LLM call in the system is made on behalf of one role."""

    DIRECTOR = "director"  # case generation
    PLANNER = "planner"  # cover-story planning
    SUSPECT = "suspect"  # in-character reply drafts
    EXTRACTOR = "extractor"  # reply -> structured claims
    JUDGE = "judge"  # in-game free-form contradiction fallback
    DETECTIVE = "detective"  # simulated detectives in the verifier
    EVALUATOR = "evaluator"  # offline metrics (lie consistency, leaks); never in the game loop
