"""Configured limits and the hard ceilings are enforced by the coordinator."""

from pathlib import Path

import pytest
from pydantic import ValidationError
from support import run_debate

from highcouncil.demo import dissenting_pair
from highcouncil.models import MAX_ROUNDS, DebateLimits, DebateStatus, Phase, TurnRequest


def test_max_rounds_stops_after_the_configured_phase(tmp_path: Path) -> None:
    question = "Short debate"
    debate, adapters, _store = run_debate(
        f"sqlite:///{tmp_path / 'debate.db'}",
        question,
        dissenting_pair(question),
        limits=DebateLimits(max_rounds=1),
    )
    phases = {phase for adapter in adapters.values() for _k, _p, phase, _prompt in adapter.calls}
    assert phases == {Phase.independent.value}
    assert debate.status is DebateStatus.completed
    assert [rnd.phase for rnd in debate.rounds] == [Phase.independent]
    assert debate.synthesis is not None


def test_max_turns_aborts_before_the_next_call(tmp_path: Path) -> None:
    question = "Turn cap"
    debate, adapters, _store = run_debate(
        f"sqlite:///{tmp_path / 'debate.db'}",
        question,
        dissenting_pair(question),
        limits=DebateLimits(max_turns=1, budget_units=100),
    )
    calls = [call for adapter in adapters.values() for call in adapter.calls]
    assert len(calls) == 1
    assert calls[0][0] == "request"
    assert debate.status is DebateStatus.aborted_limits
    assert debate.synthesis is not None
    assert debate.synthesis.partial is True
    assert debate.synthesis.verdict == "no definitive conclusion"


def test_round_ceiling_is_rejected() -> None:
    with pytest.raises(ValidationError):
        DebateLimits(max_rounds=MAX_ROUNDS + 1)
    with pytest.raises(ValidationError):
        DebateLimits(max_turns=0)
    with pytest.raises(ValidationError):
        DebateLimits(budget_units=0)


def test_tools_cannot_be_enabled() -> None:
    with pytest.raises(ValidationError):
        TurnRequest(
            debate_id="d",
            turn_id="t",
            participant_id="alpha",
            phase=Phase.independent,
            prompt="hello",
            response_model="independent",
            tools_enabled=True,
        )
