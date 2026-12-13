"""What each Director stage asks the model to return. Deliberately small and lenient;
code validates, repairs what it safely can, and sends the rest back as feedback."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


class PremiseDraft(BaseModel):
    title: str
    setting: str = Field(
        description="The place, e.g. 'Hollowmere Abbey, a Yorkshire country house'."
    )
    era: str = Field(description="e.g. 'winter 1931'.")
    tone: str = Field(description="One short phrase, e.g. 'snowbound and tense'.")
    victim_name: str
    victim_role: str
    victim_traits: list[str] = Field(default_factory=list)
    method: str = Field(
        description="How the victim is killed, as a short phrase that leaves physical traces."
    )
    motive: str = Field(description="The killer's motive, one sentence, without naming the killer.")


class SuspectDraft(BaseModel):
    id: str = Field(description="lowercase_snake_case, e.g. 'butler' or 'lady_clara'.")
    name: str
    role: str
    traits: list[str] = Field(default_factory=list)
    speech: str = Field(default="", description="How they talk.")
    is_killer: bool = False
    apparent_motive: str = Field(
        description="Why the detective might suspect them: a motive to kill the victim, one phrase."
    )
    secret: str = Field(
        description="A shameful secret (NOT the murder) that gives them a reason to lie tonight."
    )
    shame: float = Field(default=0.6, ge=0.0, le=1.0)
    composure: float = Field(
        default=0.6, ge=0.2, le=0.9, description="How well they hold up under pressure."
    )


class RelationshipDraft(BaseModel):
    from_id: str
    to_id: str
    kind: str
    sentiment: float = Field(default=0.0, ge=-1.0, le=1.0)


class CastDraft(BaseModel):
    suspects: list[SuspectDraft]
    relationships: list[RelationshipDraft] = Field(default_factory=list)


class RoomDraft(BaseModel):
    id: str
    name: str
    description: str = ""


class MapDraft(BaseModel):
    rooms: list[RoomDraft]
    doors: list[tuple[str, str]] = Field(
        description="Pairs of room ids joined by a door or passage."
    )
    sightlines: list[tuple[str, str]] = Field(
        default_factory=list,
        description="(from, to): from the first room you can see into the second (window, archway).",
    )
    crime_room: str = Field(description="Room id where the murder is committed.")


BeatKind = Literal["conversation", "activity", "movement", "crime", "discovery"]


class BeatDraft(BaseModel):
    id: str
    kind: BeatKind
    room: str
    participants: list[str]
    description: str
    around: str = Field(description="Rough start time, HH:MM, 24-hour.")
    minutes: int = Field(ge=1, le=120, description="How long it lasts.")
    secret_of: str | None = Field(
        default=None, description="Suspect id whose secret this beat is part of, if any."
    )


class BeatsDraft(BaseModel):
    beats: list[BeatDraft]


class EvidenceDraft(BaseModel):
    id: str
    beat: str = Field(description="The beat id that left this trace.")
    room: str
    kind: str
    description: str
    implicates: list[str] = Field(default_factory=list)
    hidden: bool = False


class EvidenceSetDraft(BaseModel):
    items: list[EvidenceDraft]


class CoverClaimDraft(BaseModel):
    text: str = Field(description="How the suspect would say it.")
    predicate: Literal["located_at", "with", "saw", "heard", "did", "knows_of", "relationship"]
    object: str
    t_start: str | None = None
    t_end: str | None = None
    denied: bool = False


class CoverDraft(BaseModel):
    notes: str = Field(description="One or two sentences of guidance for holding the story.")
    claims: list[CoverClaimDraft]


class CoverPhrasingDraft(BaseModel):
    """The planner only phrases a cover story that code has already planned."""

    notes: str = Field(description="One or two sentences of guidance for holding the story.")
    lines: list[str] = Field(
        description="One line per planned claim, in the same order, in character."
    )


class DecoysDraft(BaseModel):
    methods: list[str] = Field(description="Plausible wrong methods of death.")
