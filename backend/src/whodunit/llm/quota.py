"""Client-side request and token caps per model, so free-tier limits are never exceeded.

Provider free tiers are enforced per project and per day (Gemini's daily count resets at
midnight Pacific). This guard keeps our own count, persisted to a small JSON file so
separate runs share it, and refuses to send a request that would go over a cap. A model
at its cap is skipped in the chain exactly like a model without a key.

It cannot make a billing-enabled project free: Google bills every request on a project
with a linked billing account. It does bound how much is ever sent.
"""

from __future__ import annotations

import json
import os
import time
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict

PACIFIC = ZoneInfo("America/Los_Angeles")
WINDOW_S = 60.0


class Limits(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    rpm: int | None = None
    """Requests per minute."""
    rpd: int | None = None
    """Requests per day (Pacific calendar day)."""
    tpm: int | None = None
    """Input tokens per minute (estimated before sending)."""


def estimate_tokens(text: str) -> int:
    """Rough count: about 4 characters per token for English prose."""
    return max(1, len(text) // 4)


class QuotaGuard:
    def __init__(
        self,
        limits: dict[str, Limits],
        *,
        default_for_provider: dict[str, Limits] | None = None,
        state_path: Path | None = None,
        clock: Callable[[], float] = time.time,
        window_s: float = WINDOW_S,
    ):
        self._limits = limits
        self._defaults = default_for_provider or {}
        self._path = state_path
        self._clock = clock
        self._window = window_s
        self._state: dict[str, dict] = self._load()

    # --- limits ------------------------------------------------------------------------

    def limits_for(self, model: str) -> Limits | None:
        if model in self._limits:
            return self._limits[model]
        provider = model.split("/", 1)[0]
        return self._defaults.get(provider)

    # --- state -------------------------------------------------------------------------

    def _load(self) -> dict[str, dict]:
        if self._path and self._path.exists():
            try:
                return json.loads(self._path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                return {}
        return {}

    def _save(self) -> None:
        if not self._path:
            return
        self._path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self._path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self._state, indent=1), encoding="utf-8")
        os.replace(tmp, self._path)

    def _today(self) -> str:
        return datetime.fromtimestamp(self._clock(), PACIFIC).date().isoformat()

    def _entry(self, model: str) -> dict:
        entry = self._state.setdefault(model, {"day": self._today(), "today": 0, "recent": []})
        if entry["day"] != self._today():
            entry.update(day=self._today(), today=0)
        now = self._clock()
        entry["recent"] = [r for r in entry["recent"] if now - r[0] < self._window]
        return entry

    # --- checks ------------------------------------------------------------------------

    def skip_reason(self, model: str, est_tokens: int = 0) -> str | None:
        limits = self.limits_for(model)
        if limits is None:
            return None
        e = self._entry(model)
        if limits.rpd is not None and e["today"] >= limits.rpd:
            return f"skipped: daily cap reached ({e['today']}/{limits.rpd}, resets midnight PT)"
        if limits.rpm is not None and len(e["recent"]) >= limits.rpm:
            return f"skipped: per-minute cap reached ({limits.rpm} rpm)"
        used = sum(r[1] for r in e["recent"])
        if limits.tpm is not None and used + est_tokens > limits.tpm:
            return f"skipped: token cap reached ({used}+{est_tokens} > {limits.tpm} tpm)"
        return None

    def seconds_until_available(self, model: str, est_tokens: int = 0) -> float | None:
        """When a per-minute cap will free up; None if blocked for the day or not at all."""
        limits = self.limits_for(model)
        if limits is None or self.skip_reason(model, est_tokens) is None:
            return None
        e = self._entry(model)
        if limits.rpd is not None and e["today"] >= limits.rpd:
            return None
        if limits.tpm is not None and est_tokens > limits.tpm:
            return None  # this request alone exceeds the cap; waiting will not help
        oldest = min((r[0] for r in e["recent"]), default=self._clock())
        return max(0.0, oldest + self._window - self._clock())

    def record(self, model: str, tokens: int) -> None:
        """Count a request as sent. Called before sending, so failures still count."""
        if self.limits_for(model) is None:
            return
        e = self._entry(model)
        e["today"] += 1
        e["recent"].append([self._clock(), tokens])
        self._save()

    def usage(self, model: str) -> tuple[int, int]:
        """(requests today, requests in the last minute)."""
        e = self._entry(model)
        return e["today"], len(e["recent"])
