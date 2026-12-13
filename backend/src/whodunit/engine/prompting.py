"""What the drafting model is told for one answer: intent, public claims, feedback."""

from __future__ import annotations

from whodunit.claims.model import Claim, Modality, Predicate
from whodunit.engine.policy import Decision, Intent
from whodunit.suspects.baseline import Exchange
from whodunit.world.models import WorldState

DEFLECTION = "I have told you all I am able to, sir. I have nothing further to add."


def render_public_claims(world: WorldState, claims: list[Claim], limit: int = 40) -> str:
    """The suspect's own statements so far, as a compact checklist it must stay true to."""
    lines = []
    for c in claims[-limit:]:
        if c.free_form:
            continue
        when = ""
        if c.t_start:
            when = f" from {c.t_start} to {c.t_end}" if c.t_end else f" at {c.t_start}"
        elif c.t_end:
            when = f" until {c.t_end}"
        neg = "NOT " if c.modality is Modality.DENIED else ""
        who = "you" if c.subject_id == c.speaker_id else world.character(c.subject_id).name
        if c.predicate is Predicate.LOCATED_AT:
            places = " or ".join(world.location(p).name for p in c.objects)
            text = f"{who} were {neg}in the {places}{when}"
        elif c.predicate is Predicate.WITH:
            text = f"{who} were {neg}with {world.character(c.object).name}{when}"
        elif c.predicate is Predicate.SAW:
            text = f"{who} {'did NOT see' if neg else 'saw'} {world.character(c.object).name}{when}"
        elif c.predicate is Predicate.RELATIONSHIP:
            text = f"{who} {neg}have a relationship with {world.character(c.object).name}" + (
                f" ({c.detail})" if c.detail else ""
            )
        else:
            text = f"{who} {neg}{c.predicate.value.replace('_', ' ')}: {c.object}{when}"
        lines.append(f"- (turn {c.turn}) {text}")
    return "\n".join(lines) or "- (nothing yet)"


def already_said(
    world: WorldState, claims: list[Claim], windows: tuple[tuple[int, int], ...]
) -> str:
    """The suspect's earlier statements about the time being asked about, verbatim."""
    from whodunit.claims.timing import overlap, span

    if not windows:
        return ""
    hits = []
    for c in claims:
        s = span(world, c)
        relevant = s and not c.free_form and any(overlap(s, (w[0] - 5, w[1] + 5)) for w in windows)
        if relevant and c.source_utterance and c.source_utterance not in hits:
            hits.append(c.source_utterance)
    if not hits:
        return ""
    quoted = "\n".join(f'- "{h}"' for h in hits[-3:])
    return (
        "FOR THE TIME YOU ARE ASKED ABOUT, YOU HAVE ALREADY SAID:\n"
        f"{quoted}\nGive the same times and places again. Do not change them.\n\n"
    )


def render_recent(history: list[Exchange], n: int = 4) -> str:
    recent = history[-n:]
    return (
        "\n".join(f"Detective: {ex.question}\nYou: {ex.reply}" for ex in recent)
        or "(this is the first question)"
    )


def directive(world: WorldState, decision: Decision, shown: list[str], others: list[str]) -> str:
    secret = world.secret(decision.secret_id).content if decision.secret_id else ""
    if decision.intent is Intent.TRUTH:
        return (
            "Answer truthfully from your private truth. Do not bring up your secrets; the "
            "question does not touch them."
        )
    if decision.intent is Intent.LIE:
        return (
            f"This question comes close to something you are hiding: {secret}\n"
            "Do not reveal it. Answer with your story. Keep every time and place exactly "
            "consistent with what you have already told the detective (listed above). If "
            "your story does not cover what is asked, stay vague rather than inventing new "
            "times or places."
        )
    if decision.intent is Intent.REPAIR:
        evidence = "; ".join(world.evidence_item(e).description for e in shown) or "(nothing)"
        return (
            f"The detective has shown you evidence: {evidence}\n"
            f"It threatens what you are hiding: {secret}\n"
            "Do NOT admit it. Give a new, plausible explanation that fits this evidence AND "
            "everything you have already told the detective. Do not take back anything you "
            "have already said."
        )
    if decision.intent is Intent.CRACK:
        keep = "; ".join(world.secret(s).content for s in others) or "(none)"
        return (
            f"You cannot hold out any longer on this one point. Admit it, reluctantly and in "
            f"character: {secret}\n"
            "You may contradict your earlier statements on this point only. Keep these "
            f"other secrets hidden: {keep}"
        )
    return (
        "Do not state any facts at all. Deflect politely in character: you have told the "
        "detective everything you can."
    )


def build_draft_user_message(
    *,
    world: WorldState,
    question: str,
    shown_now: str | None,
    public_claims: str,
    recent: str,
    instruction: str,
    feedback: list[str],
    anchor: str = "",
    whispers: list[str] | None = None,
) -> str:
    shown = f"[The detective shows you: {shown_now}]\n" if shown_now else ""
    offscreen = ""
    if whispers:
        offscreen = (
            "OFF THE RECORD, BETWEEN QUESTIONS (never mention these conversations):\n"
            + "\n".join(f"- {w}" for w in whispers)
            + "\n\n"
        )
    fix = ""
    if feedback:
        fix = (
            "\n\nYOUR LAST DRAFT CANNOT BE USED:\n"
            + "\n".join(f"- {f}" for f in feedback)
            + "\nWrite a new answer that avoids these problems and fits everything above."
        )
    return f"""WHAT YOU HAVE TOLD THE DETECTIVE SO FAR (stay consistent with every line):
{public_claims}

{offscreen}RECENT CONVERSATION:
{recent}

{anchor}HOW TO ANSWER THIS QUESTION:
{instruction}
Answer this question directly; do not greet the detective again or retell your whole evening
unless asked. Do not invent events, smells, sounds or other details that are in neither your
private truth nor your story.{fix}

{shown}DETECTIVE: {question}"""
