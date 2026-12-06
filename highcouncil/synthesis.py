"""Deterministic synthesis from the stored record.

The verdict is not a vote. A position held by more participants is still only
one position. Unresolved disagreements, minority positions, uncertainty, and
each participant's claims are filled from the transcript.
"""

from collections import Counter

from highcouncil.models import (
    NO_DEFINITIVE_CONCLUSION,
    Claim,
    Critique,
    Debate,
    IndependentAnswer,
    MinorityPosition,
    ParticipantClaims,
    Phase,
    Rebuttal,
    Synthesis,
    Turn,
    TurnStatus,
    UnresolvedDisagreement,
)

_RETAINED = (
    "This position is retained because it is not a strict majority, "
    "and HighCouncil does not decide debates by vote."
)


def build_synthesis(debate: Debate, *, partial: bool) -> Synthesis:
    answers: dict[str, IndependentAnswer] = {}
    critiques: dict[str, Critique] = {}
    rebuttals: dict[str, Rebuttal] = {}
    unreadable = 0
    for turn in _complete_turns(debate):
        try:
            if turn.phase is Phase.independent and turn.content is not None:
                answers[turn.participant_id] = IndependentAnswer.model_validate(turn.content)
            elif turn.phase is Phase.critique and turn.content is not None:
                critiques[turn.participant_id] = Critique.model_validate(turn.content)
            elif turn.phase is Phase.rebuttal and turn.content is not None:
                rebuttals[turn.participant_id] = Rebuttal.model_validate(turn.content)
        except ValueError:
            unreadable += 1

    finals = {
        participant_id: (
            rebuttals[participant_id].revised_position.strip()
            if participant_id in rebuttals
            else answer.position.strip()
        )
        for participant_id, answer in answers.items()
    }
    remaining = [
        item.strip()
        for rebuttal in rebuttals.values()
        for item in rebuttal.remaining_disagreements
        if item.strip()
    ]
    objections = [
        f"{participant_id} objects to {item.target_claim_id}: {item.objection}"
        for participant_id, critique in critiques.items()
        for item in critique.critiques
        if item.severity == "high"
    ]
    distinct = set(finals.values())
    unresolved: list[UnresolvedDisagreement] = []
    if len(distinct) > 1 or remaining:
        unresolved.append(
            UnresolvedDisagreement(
                issue="final position on the question",
                positions_by_participant=dict(finals),
                why_unresolved=_why_unresolved(distinct, remaining, objections),
            )
        )

    counts = Counter(finals.values())
    population = len(finals)
    minority = [
        MinorityPosition(
            participant_id=participant_id,
            position=position,
            why_retained=_RETAINED,
        )
        for participant_id, position in finals.items()
        if population > 0 and counts[position] * 2 <= population
    ]

    claims = [
        ParticipantClaims(
            participant_id=participant.id,
            claims=list(answers[participant.id].key_claims),
        )
        for participant in debate.participants
        if participant.id in answers
    ]
    assumptions: list[str] = []
    for answer in answers.values():
        for assumption in answer.assumptions:
            if assumption not in assumptions:
                assumptions.append(assumption)
    concessions: list[str] = []
    for critique in critiques.values():
        for concession in critique.concessions:
            if concession and concession not in concessions:
                concessions.append(concession)

    everyone_answered = bool(debate.participants) and set(finals) == {
        participant.id for participant in debate.participants
    }
    agreement: list[str] = []
    if everyone_answered and len(distinct) == 1 and not remaining:
        agreement.append(next(iter(distinct)))
    agreement.extend(concessions)
    shared_claims = _shared_claim_text(claims)
    for text in shared_claims:
        if text not in agreement:
            agreement.append(text)

    uncertainty = ["Self-reported confidence is not treated as evidence."]
    uncertainty.extend(f"assumption: {item}" for item in assumptions)
    for claim_group in claims:
        for claim in claim_group.claims:
            if claim.claim_type.value == "speculation":
                uncertainty.append(f"speculation: {claim.text}")
    if partial:
        uncertainty.append(
            "The record is partial. Missing turns or phases are not agreement."
        )
    if any(turn.status is TurnStatus.failed for rnd in debate.rounds for turn in rnd.turns):
        uncertainty.append(
            "At least one participant turn failed and was skipped in later phases."
        )
    if unresolved:
        uncertainty.append("At least one disagreement remains unresolved.")
    if unreadable:
        uncertainty.append("A stored turn could not be read and was left out of the synthesis.")
    if not answers:
        uncertainty.append("No complete answer was stored.")
    attribution = _attribution_notes(debate)
    if attribution:
        uncertainty.append(
            "The model that produced a turn is recorded and is not a new participant."
        )
        uncertainty.extend(attribution)

    if not everyone_answered or unresolved or len(distinct) != 1:
        verdict = NO_DEFINITIVE_CONCLUSION
    else:
        verdict = next(iter(distinct))

    summary = _summary(debate.question.text, len(answers), bool(unresolved), partial)
    return Synthesis(
        summary=summary,
        points_of_agreement=agreement,
        unresolved_disagreements=unresolved,
        minority_positions=minority,
        uncertainty=uncertainty,
        claims_by_participant=claims,
        assumptions=assumptions,
        verdict=verdict,
        partial=partial,
    )


def _attribution_notes(debate: Debate) -> list[str]:
    notes: list[str] = []
    for turn in _complete_turns(debate):
        if turn.attribution:
            notes.append(f"{turn.participant_id} {turn.phase.value}: {turn.attribution}")
    return notes


def _complete_turns(debate: Debate) -> list[Turn]:
    turns: list[Turn] = []
    for rnd in debate.rounds:
        turns.extend(turn for turn in rnd.turns if turn.status is TurnStatus.complete)
    return turns


def _why_unresolved(distinct: set[str], remaining: list[str], objections: list[str]) -> str:
    parts = ["HighCouncil does not resolve disagreements by majority vote."]
    if len(distinct) > 1:
        parts.append("Final positions are not the same.")
    if remaining:
        parts.append("Participants still list: " + " | ".join(dict.fromkeys(remaining)))
    if objections:
        parts.append("High-severity critiques on record: " + " | ".join(objections))
    return " ".join(parts)


def _shared_claim_text(groups: list[ParticipantClaims]) -> list[str]:
    seen: dict[str, int] = {}
    for group in groups:
        texts = {claim.text for claim in group.claims}
        for text in texts:
            seen[text] = seen.get(text, 0) + 1
    return [text for text, count in seen.items() if count >= 2]


def _summary(question: str, answers: int, unresolved: bool, partial: bool) -> str:
    lead = "Partial record. " if partial else ""
    outcome = (
        "Positions diverge or a disagreement was kept, so there is no definitive conclusion."
        if unresolved or answers == 0
        else "Recorded final positions match, and nobody listed a remaining disagreement."
    )
    return (
        f"{lead}HighCouncil recorded {answers} independent answer(s) to: {question} "
        f"The outcome is not a vote. {outcome} "
        "Critiques and rebuttals stay in the transcript."
    )


def claims_of(synthesis: Synthesis, participant_id: str) -> list[Claim]:
    for group in synthesis.claims_by_participant:
        if group.participant_id == participant_id:
            return list(group.claims)
    return []
