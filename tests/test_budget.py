"""The budget guard runs before the adapter is called."""

from pathlib import Path

from support import run_debate

from highcouncil.demo import dissenting_pair
from highcouncil.models import DebateLimits, DebateStatus, TurnStatus


def test_budget_stops_before_the_call_that_would_exceed_it(tmp_path: Path) -> None:
    question = "Budget"
    debate, adapters, _store = run_debate(
        f"sqlite:///{tmp_path / 'debate.db'}",
        question,
        dissenting_pair(question),
        limits=DebateLimits(budget_units=1, max_turns=24),
        adapter_options={"alpha": {"cost_units": 1.0}, "beta": {"cost_units": 1.0}},
    )
    called = [adapter.participant_id for adapter in adapters.values() if adapter.calls]
    assert called == ["alpha"]
    assert debate.status is DebateStatus.aborted_budget
    assert debate.spent_units == 1.0
    assert debate.reserved_units == 0.0
    completed = [turn for rnd in debate.rounds for turn in rnd.turns]
    assert len(completed) == 1
    assert completed[0].status is TurnStatus.complete
    assert debate.synthesis is not None
    assert debate.synthesis.partial is True
