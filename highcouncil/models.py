"""Debate records and the structured payloads each phase must return."""

import json
from datetime import datetime
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

# Hard ceilings. Config may be stricter. It cannot be looser.
MAX_ROUNDS = 3
MAX_TURNS = 64
MAX_BUDGET_UNITS = 10_000.0
MAX_RESPONSE_CHARS = 200_000
NO_DEFINITIVE_CONCLUSION = "no definitive conclusion"
SYNTHESIS_METHOD = "coordinator_record_not_a_vote"


class Phase(StrEnum):
    independent = "independent"
    critique = "critique"
    rebuttal = "rebuttal"


PHASE_ORDER: tuple[Phase, ...] = (Phase.independent, Phase.critique, Phase.rebuttal)


class DebateStatus(StrEnum):
    running = "running"
    awaiting_participant = "awaiting_participant"
    completed = "completed"
    aborted_budget = "aborted_budget"
    aborted_limits = "aborted_limits"
    failed = "failed"


TERMINAL_STATUSES = frozenset(
    {
        DebateStatus.completed,
        DebateStatus.aborted_budget,
        DebateStatus.aborted_limits,
        DebateStatus.failed,
    }
)


class TurnStatus(StrEnum):
    pending = "pending"
    complete = "complete"
    failed = "failed"
    skipped = "skipped"


class ClaimType(StrEnum):
    fact = "fact"
    inference = "inference"
    speculation = "speculation"


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Claim(_Strict):
    claim_id: str = Field(min_length=1, max_length=80)
    text: str = Field(min_length=1)
    claim_type: ClaimType
    support: str = ""


class IndependentAnswer(_Strict):
    position: str = Field(min_length=1)
    confidence: float = Field(ge=0, le=1)
    key_claims: list[Claim] = Field(min_length=1)
    assumptions: list[str] = Field(default_factory=list)


class CritiqueItem(_Strict):
    target_participant_id: str = Field(min_length=1)
    target_claim_id: str = Field(min_length=1)
    objection: str = Field(min_length=1)
    severity: Literal["low", "medium", "high"]


class Critique(_Strict):
    critiques: list[CritiqueItem] = Field(default_factory=list)
    concessions: list[str] = Field(default_factory=list)


class Rebuttal(_Strict):
    revised_position: str = Field(min_length=1)
    changed: bool
    why: str = Field(min_length=1)
    remaining_disagreements: list[str] = Field(default_factory=list)


class UnresolvedDisagreement(_Strict):
    issue: str = Field(min_length=1)
    positions_by_participant: dict[str, str]
    why_unresolved: str = Field(min_length=1)


class MinorityPosition(_Strict):
    participant_id: str = Field(min_length=1)
    position: str = Field(min_length=1)
    why_retained: str = Field(min_length=1)


class ParticipantClaims(_Strict):
    participant_id: str = Field(min_length=1)
    claims: list[Claim]


class Synthesis(_Strict):
    """Coordinator-owned outcome. Required dissent fields are never optional."""

    summary: str = Field(min_length=1)
    points_of_agreement: list[str]
    unresolved_disagreements: list[UnresolvedDisagreement]
    minority_positions: list[MinorityPosition]
    uncertainty: list[str]
    claims_by_participant: list[ParticipantClaims]
    assumptions: list[str]
    verdict: str = Field(min_length=1)
    partial: bool = False
    method: Literal["coordinator_record_not_a_vote"] = SYNTHESIS_METHOD


PHASE_MODELS: dict[Phase, type[BaseModel]] = {
    Phase.independent: IndependentAnswer,
    Phase.critique: Critique,
    Phase.rebuttal: Rebuttal,
}


class Question(_Strict):
    id: str = Field(min_length=1)
    text: str = Field(min_length=1, max_length=20_000)


class Participant(_Strict):
    id: str = Field(min_length=1, max_length=80)
    label: str = Field(min_length=1, max_length=80)
    adapter_key: str = Field(min_length=1, max_length=80)


class DebateLimits(_Strict):
    max_rounds: int = 3
    max_turns: int = 24
    budget_units: float = 100.0

    @field_validator("max_rounds")
    @classmethod
    def _rounds(cls, value: int) -> int:
        if value < 1 or value > MAX_ROUNDS:
            raise ValueError(f"max_rounds must be from 1 to {MAX_ROUNDS}")
        return value

    @field_validator("max_turns")
    @classmethod
    def _turns(cls, value: int) -> int:
        if value < 1 or value > MAX_TURNS:
            raise ValueError(f"max_turns must be from 1 to {MAX_TURNS}")
        return value

    @field_validator("budget_units")
    @classmethod
    def _budget(cls, value: float) -> float:
        if value <= 0 or value > MAX_BUDGET_UNITS:
            raise ValueError(f"budget_units must be greater than 0 and at most {MAX_BUDGET_UNITS}")
        return value


class TurnRequest(_Strict):
    """One prompt issued to one participant.

    ``tools_enabled`` is fixed false. v0 debaters have no tools, so a request
    that tries to enable tools does not validate.
    """

    debate_id: str
    turn_id: str
    participant_id: str
    phase: Phase
    prompt: str
    response_model: str
    tools_enabled: Literal[False] = False
    # Populated by a model-routing adapter before the request is persisted.
    # The council leader may choose only from these availability-checked IDs.
    model_options: list[str] = Field(default_factory=list, max_length=8)
    model_selector: str | None = None
    budget_allowance: float = Field(default=0.0, ge=0)


class TurnResult(_Strict):
    status: Literal["complete", "pending", "failed"]
    raw_text: str | None = None
    cost_units: float = 0.0
    request_id: str | None = None
    error: str | None = None
    # Which configured model produced raw_text. The participant id does not change.
    attribution: str | None = None


class Turn(_Strict):
    id: str
    debate_id: str
    round_index: int
    phase: Phase
    participant_id: str
    status: TurnStatus
    prompt: str
    raw_text: str | None = None
    content: dict | None = None
    cost_units: float = 0.0
    reserved_units: float = 0.0
    request_id: str | None = None
    error: str | None = None
    attribution: str | None = None


class Round(_Strict):
    id: str
    debate_id: str
    index: int
    phase: Phase
    turns: list[Turn] = Field(default_factory=list)


class Debate(_Strict):
    id: str
    question: Question
    participants: list[Participant]
    status: DebateStatus
    limits: DebateLimits
    rounds: list[Round] = Field(default_factory=list)
    synthesis: Synthesis | None = None
    spent_units: float = 0.0
    reserved_units: float = 0.0
    error: str | None = None
    created_at: datetime | None = None


class PublishedDebate(_Strict):
    """What a knowledge sink receives. SQLite remains the source of truth."""

    debate_id: str
    question: str
    status: str
    synthesis: Synthesis | None
    transcript_ref: str


def phase_schema_json(phase: Phase) -> str:
    return json.dumps(PHASE_MODELS[phase].model_json_schema(), indent=2, sort_keys=True)


def parse_phase_payload(phase: Phase, raw_text: str) -> BaseModel:
    """Validate a participant payload. Instructions inside the text are not read."""

    text = raw_text.strip()
    if len(text) > MAX_RESPONSE_CHARS:
        raise ValueError(f"response exceeds {MAX_RESPONSE_CHARS} characters")
    text = _strip_json_fence(text)
    return PHASE_MODELS[phase].model_validate_json(text)


def _strip_json_fence(text: str) -> str:
    if not text.startswith("```"):
        return text
    lines = text.splitlines()
    if len(lines) >= 2 and lines[-1].strip() == "```":
        return "\n".join(lines[1:-1]).strip()
    return text
