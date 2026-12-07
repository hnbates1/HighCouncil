"""Debate state machine.

Protocol, in order, and never more than ``max_rounds`` (ceiling 3):

1. independent answers, each prompt built without any other participant's text
2. critique
3. rebuttal or revision
4. synthesis built from the stored record

A pending adapter result stops the run after the current phase has been
issued as far as the budget allows. ``resume`` polls those turns and
continues. The machine does not add rounds when a participant keeps
changing position, and it does not retry a failed payload. A participant
who has failed is skipped in later phases. If fewer than two participants
can still speak, later phases make no adapter calls. Fewer than two
complete independent answers ends the debate as failed.
"""

import math
from uuid import uuid4

from highcouncil.adapter import AllowAllGate, ParticipantAdapter, ParticipationGate
from highcouncil.budget import BudgetGuard
from highcouncil.knowledge import KnowledgeSink, NullKnowledgeSink
from highcouncil.models import (
    PHASE_ORDER,
    TERMINAL_STATUSES,
    Debate,
    DebateLimits,
    DebateStatus,
    Participant,
    Phase,
    PublishedDebate,
    Turn,
    TurnRequest,
    TurnResult,
    TurnStatus,
    parse_phase_payload,
    phase_schema_json,
)
from highcouncil.prompts import build_prompt
from highcouncil.store import DebateStore
from highcouncil.synthesis import build_synthesis


class Coordinator:
    def __init__(
        self,
        store: DebateStore,
        adapters: dict[str, ParticipantAdapter],
        *,
        sink: KnowledgeSink | None = None,
        gate: ParticipationGate | None = None,
    ) -> None:
        self.store = store
        self.adapters = adapters
        self.sink = sink if sink is not None else NullKnowledgeSink()
        self.gate = gate if gate is not None else AllowAllGate()

    async def start(
        self,
        question: str,
        participants: list[Participant],
        limits: DebateLimits | None = None,
    ) -> Debate:
        self._validate(participants)
        debate_id = self.store.create_debate(question, participants, limits or DebateLimits())
        return await self.advance(debate_id)

    async def resume(self, debate_id: str) -> Debate:
        return await self.advance(debate_id)

    async def advance(self, debate_id: str) -> Debate:
        debate = self.store.load(debate_id)
        if debate.status in TERMINAL_STATUSES:
            return debate
        if not debate.rounds and not any(self.gate.allow(item.id) for item in debate.participants):
            return await self._finish(
                debate_id,
                DebateStatus.failed,
                "no participant is allowed to speak",
                partial=True,
            )
        self.store.set_status(debate_id, DebateStatus.running)
        phases = PHASE_ORDER[: debate.limits.max_rounds]
        for index, phase in enumerate(phases, start=1):
            outcome = await self._run_phase(debate_id, index, phase)
            if outcome != "done":
                return self.store.load(debate_id)
        debate = self.store.load(debate_id)
        turns = [turn for rnd in debate.rounds for turn in rnd.turns]
        failures = any(turn.status is TurnStatus.failed for turn in turns)
        authors = _independent_author_ids(debate)
        if not authors:
            first_failure = next(
                (turn.error for turn in turns if turn.status is TurnStatus.failed and turn.error),
                None,
            )
            return await self._finish(
                debate_id,
                DebateStatus.failed,
                first_failure or "no participant returned a complete response",
                partial=True,
            )
        if len(authors) < 2 and failures:
            return await self._finish(
                debate_id,
                DebateStatus.failed,
                "fewer than two participants completed an independent answer",
                partial=True,
            )
        partial = failures or len(authors) < len(debate.participants)
        return await self._finish(debate_id, DebateStatus.completed, None, partial=partial)

    def _validate(self, participants: list[Participant]) -> None:
        if len(participants) < 2:
            raise ValueError("a debate needs at least two participants")
        ids = [item.id for item in participants]
        if len(ids) != len(set(ids)):
            raise ValueError("participant ids must be unique")
        missing = sorted({item.adapter_key for item in participants} - set(self.adapters))
        if missing:
            raise KeyError(f"no adapter for: {', '.join(missing)}")

    async def _run_phase(self, debate_id: str, index: int, phase: Phase) -> str:
        round_id = self.store.ensure_round(debate_id, index, phase)
        debate = self.store.load(debate_id)
        existing = {
            turn.participant_id: turn
            for rnd in debate.rounds
            if rnd.index == index
            for turn in rnd.turns
        }
        saw_pending = False
        blocked: str | None = None
        failed_ids = _failed_participant_ids(debate)
        remaining = [item.id for item in debate.participants if item.id not in failed_ids]
        # A single remaining speaker is not a debate. Do not spend another call on them.
        quorum_lost = bool(failed_ids) and len(remaining) < 2
        for participant in debate.participants:
            turn = existing.get(participant.id)
            if turn is not None and turn.status in {TurnStatus.complete, TurnStatus.skipped}:
                continue
            if turn is not None and turn.status is TurnStatus.failed:
                continue
            if turn is not None and turn.status is TurnStatus.pending:
                outcome = await self._poll_turn(debate_id, participant.adapter_key, turn)
                if outcome == "pending":
                    saw_pending = True
                continue
            if blocked:
                continue
            if any(
                prior.participant_id == participant.id and prior.status is TurnStatus.failed
                for rnd in debate.rounds
                for prior in rnd.turns
            ):
                self.store.insert_turn(
                    debate_id=debate_id,
                    round_id=round_id,
                    participant_id=participant.id,
                    phase=phase,
                    status=TurnStatus.skipped,
                    prompt="skipped after an earlier participant error",
                    error="participant skipped after an earlier turn failed",
                )
                self.store.audit(debate_id, "participant_skipped", participant.id)
                continue
            if quorum_lost:
                self.store.insert_turn(
                    debate_id=debate_id,
                    round_id=round_id,
                    participant_id=participant.id,
                    phase=phase,
                    status=TurnStatus.skipped,
                    prompt="skipped because fewer than two participants can still speak",
                    error="council fell below two participants who can still speak",
                )
                self.store.audit(debate_id, "participant_skipped", participant.id)
                continue
            if not self.gate.allow(participant.id):
                self.store.insert_turn(
                    debate_id=debate_id,
                    round_id=round_id,
                    participant_id=participant.id,
                    phase=phase,
                    status=TurnStatus.skipped,
                    prompt="skipped by participation gate",
                )
                self.store.audit(debate_id, "participant_excluded", participant.id)
                continue
            outcome = await self._issue(debate_id, round_id, index, phase, participant.id)
            if outcome == "pending":
                saw_pending = True
            elif outcome in {"budget", "limits"}:
                blocked = outcome
        if saw_pending:
            self.store.set_status(debate_id, DebateStatus.awaiting_participant)
            self.store.audit(debate_id, "awaiting_participant", phase.value)
            return "stop"
        if blocked == "budget":
            await self._finish(
                debate_id,
                DebateStatus.aborted_budget,
                "per-debate budget exhausted before the next turn",
                partial=True,
            )
            return "stop"
        if blocked == "limits":
            await self._finish(
                debate_id,
                DebateStatus.aborted_limits,
                "turn limit reached before the next turn",
                partial=True,
            )
            return "stop"
        return "done"

    async def _issue(
        self,
        debate_id: str,
        round_id: str,
        index: int,
        phase: Phase,
        participant_id: str,
    ) -> str:
        debate = self.store.load(debate_id)
        participant = next(item for item in debate.participants if item.id == participant_id)
        if self.store.count_invocations(debate_id) >= debate.limits.max_turns:
            return "limits"
        adapter = self.adapters[participant.adapter_key]
        turn_id = uuid4().hex
        prompt = self._prompt(debate, participant.id, participant.label, phase, index)
        request = TurnRequest(
            debate_id=debate_id,
            turn_id=turn_id,
            participant_id=participant.id,
            phase=phase,
            prompt=prompt,
            response_model=phase.value,
        )
        spent, reserved = self.store.budget_state(debate_id)
        available_budget = max(0.0, debate.limits.budget_units - spent - reserved)
        prepare = getattr(adapter, "prepare_request", None)
        if prepare is not None:
            try:
                request = prepare(request, available_budget)
            except Exception as exc:
                await self._fail_new(
                    debate_id,
                    round_id,
                    participant.id,
                    phase,
                    turn_id,
                    prompt,
                    0.0,
                    exc,
                )
                return "failed"
        try:
            estimate = float(adapter.estimate_cost(request))
        except Exception as exc:
            await self._fail_new(
                debate_id, round_id, participant.id, phase, turn_id, prompt, 0.0, exc
            )
            return "failed"
        if not math.isfinite(estimate):
            if estimate == math.inf:
                return "budget"
            await self._fail_new(
                debate_id,
                round_id,
                participant.id,
                phase,
                turn_id,
                prompt,
                0.0,
                ValueError("negative cost estimate"),
            )
            return "failed"
        if estimate < 0:
            await self._fail_new(
                debate_id,
                round_id,
                participant.id,
                phase,
                turn_id,
                prompt,
                0.0,
                ValueError("negative cost estimate"),
            )
            return "failed"
        guard = BudgetGuard(debate.limits.budget_units)
        if not guard.allows(spent, reserved, estimate):
            return "budget"
        self.store.audit(debate_id, "turn_requested", f"{participant.id}:{phase.value}")
        try:
            result = await adapter.request_turn(request)
        except Exception as exc:
            await self._fail_new(
                debate_id, round_id, participant.id, phase, turn_id, prompt, estimate, exc
            )
            return "failed"
        return await self._apply_result(
            debate_id,
            round_id,
            participant.id,
            phase,
            turn_id,
            prompt,
            estimate,
            result,
            pending_is_new=True,
        )

    async def _poll_turn(self, debate_id: str, adapter_key: str, turn: Turn) -> str:
        adapter = self.adapters[adapter_key]
        request_id = turn.request_id or turn.id
        try:
            result = await adapter.poll(request_id)
        except Exception as exc:
            actual = turn.reserved_units
            self.store.settle_turn(
                debate_id,
                turn.id,
                status=TurnStatus.failed,
                raw_text=None,
                content=None,
                actual_cost=actual,
                error=_short(exc),
            )
            self.store.audit(debate_id, "turn_failed", _short(exc))
            return "failed"
        applied = await self._apply_result(
            debate_id,
            "",
            turn.participant_id,
            turn.phase,
            turn.id,
            turn.prompt,
            turn.reserved_units,
            result,
            pending_is_new=False,
        )
        return applied

    async def _apply_result(
        self,
        debate_id: str,
        round_id: str,
        participant_id: str,
        phase: Phase,
        turn_id: str,
        prompt: str,
        estimate: float,
        result: TurnResult,
        *,
        pending_is_new: bool,
    ) -> str:
        if result.status == "pending":
            request_id = result.request_id or turn_id
            if pending_is_new:
                self.store.insert_turn(
                    debate_id=debate_id,
                    round_id=round_id,
                    participant_id=participant_id,
                    phase=phase,
                    status=TurnStatus.pending,
                    prompt=prompt,
                    reserved_units=estimate,
                    request_id=request_id,
                    turn_id=turn_id,
                )
            self.store.audit(debate_id, "turn_pending", request_id)
            return "pending"
        failed = result.status == "failed" or not (result.raw_text and result.raw_text.strip())
        if failed:
            await self._record_failure(
                debate_id,
                round_id,
                participant_id,
                phase,
                turn_id,
                prompt,
                estimate,
                result,
                pending_is_new=pending_is_new,
                error=result.error or "empty or failed response",
            )
            return "failed"
        try:
            parsed = parse_phase_payload(phase, result.raw_text or "")
        except Exception as exc:
            await self._record_failure(
                debate_id,
                round_id,
                participant_id,
                phase,
                turn_id,
                prompt,
                estimate,
                result,
                pending_is_new=pending_is_new,
                error=_short(exc),
            )
            return "failed"
        actual = result.cost_units if result.cost_units >= 0 else estimate
        content = parsed.model_dump(mode="json")
        if pending_is_new:
            self.store.insert_turn(
                debate_id=debate_id,
                round_id=round_id,
                participant_id=participant_id,
                phase=phase,
                status=TurnStatus.complete,
                prompt=prompt,
                raw_text=result.raw_text,
                content=content,
                cost_units=actual,
                turn_id=turn_id,
                request_id=result.request_id,
                attribution=result.attribution,
            )
        else:
            self.store.settle_turn(
                debate_id,
                turn_id,
                status=TurnStatus.complete,
                raw_text=result.raw_text,
                content=content,
                actual_cost=actual,
                attribution=result.attribution,
            )
        if result.attribution:
            self.store.audit(debate_id, "model_answered", f"{participant_id}: {result.attribution}")
        self.store.audit(debate_id, "turn_completed", f"{participant_id}:{phase.value}")
        return "complete"

    async def _record_failure(
        self,
        debate_id: str,
        round_id: str,
        participant_id: str,
        phase: Phase,
        turn_id: str,
        prompt: str,
        estimate: float,
        result: TurnResult,
        *,
        pending_is_new: bool,
        error: str,
    ) -> None:
        actual = result.cost_units if result.cost_units > 0 else estimate
        if pending_is_new:
            self.store.insert_turn(
                debate_id=debate_id,
                round_id=round_id,
                participant_id=participant_id,
                phase=phase,
                status=TurnStatus.failed,
                prompt=prompt,
                raw_text=result.raw_text,
                cost_units=actual,
                error=error,
                turn_id=turn_id,
                request_id=result.request_id,
            )
        else:
            self.store.settle_turn(
                debate_id,
                turn_id,
                status=TurnStatus.failed,
                raw_text=result.raw_text,
                content=None,
                actual_cost=actual,
                error=error,
            )
        self.store.audit(debate_id, "turn_failed", error)

    async def _fail_new(
        self,
        debate_id: str,
        round_id: str,
        participant_id: str,
        phase: Phase,
        turn_id: str,
        prompt: str,
        estimate: float,
        exc: Exception,
    ) -> None:
        self.store.insert_turn(
            debate_id=debate_id,
            round_id=round_id,
            participant_id=participant_id,
            phase=phase,
            status=TurnStatus.failed,
            prompt=prompt,
            cost_units=estimate,
            error=_short(exc),
            turn_id=turn_id,
        )
        self.store.audit(debate_id, "turn_failed", _short(exc))

    async def _finish(
        self,
        debate_id: str,
        status: DebateStatus,
        error: str | None,
        *,
        partial: bool,
    ) -> Debate:
        self.store.set_status(debate_id, status, error)
        debate = self.store.load(debate_id)
        synthesis = build_synthesis(debate, partial=partial)
        self.store.save_synthesis(debate_id, synthesis)
        self.store.audit(debate_id, "synthesis_written", status.value)
        self._publish(debate_id)
        return self.store.load(debate_id)

    def _publish(self, debate_id: str) -> None:
        debate = self.store.load(debate_id)
        record = PublishedDebate(
            debate_id=debate.id,
            question=debate.question.text,
            status=debate.status.value,
            synthesis=debate.synthesis,
            transcript_ref=f"sqlite:{debate.id}",
        )
        try:
            self.sink.publish(record)
        except Exception as exc:
            self.store.audit(debate_id, "sink_failed", _short(exc))

    def _prompt(
        self,
        debate: Debate,
        participant_id: str,
        label: str,
        phase: Phase,
        index: int,
    ) -> str:
        own: list[tuple[Phase, str]] = []
        others: list[tuple[str, Phase, str]] = []
        labels = {item.id: item.label for item in debate.participants}
        for rnd in debate.rounds:
            if rnd.index >= index:
                continue
            for turn in rnd.turns:
                if turn.status is not TurnStatus.complete or not turn.raw_text:
                    continue
                if turn.participant_id == participant_id:
                    own.append((turn.phase, turn.raw_text))
                else:
                    others.append(
                        (
                            labels.get(turn.participant_id, turn.participant_id),
                            turn.phase,
                            turn.raw_text,
                        )
                    )
        return build_prompt(
            label=label,
            question=debate.question.text,
            phase=phase,
            schema_json=phase_schema_json(phase),
            own_prior=own,
            others=others,
        )


def _failed_participant_ids(debate: Debate) -> set[str]:
    return {
        turn.participant_id
        for rnd in debate.rounds
        for turn in rnd.turns
        if turn.status is TurnStatus.failed
    }


def _independent_author_ids(debate: Debate) -> set[str]:
    return {
        turn.participant_id
        for rnd in debate.rounds
        if rnd.phase is Phase.independent
        for turn in rnd.turns
        if turn.status is TurnStatus.complete
    }


def _short(exc: Exception) -> str:
    return f"{type(exc).__name__}: {exc}"[:500]
