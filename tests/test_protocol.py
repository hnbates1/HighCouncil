"""Protocol order is fixed: independent, then critique, then rebuttal, then synthesis."""

import asyncio
from pathlib import Path

from support import run_debate

from highcouncil.coordinator import Coordinator
from highcouncil.demo import dissenting_pair
from highcouncil.fake import FakeAdapter
from highcouncil.models import DebateLimits, DebateStatus, Participant, Phase, Rebuttal, TurnResult
from highcouncil.store import DebateStore


class FailingAdapter(FakeAdapter):
    def _complete(self, request):
        return TurnResult(status="failed", error="simulated provider error")


def test_protocol_order_and_no_extra_rounds(tmp_path: Path) -> None:
    question = "Which civilization prevails?"
    scripts = dissenting_pair(question)
    log: list[tuple[str, str, str, str]] = []
    adapters = {key: FakeAdapter(key, phases, log=log) for key, phases in scripts.items()}
    store = DebateStore(f"sqlite:///{tmp_path / 'debate.db'}")
    debate = asyncio.run(
        Coordinator(store, adapters).start(
            question,
            [
                Participant(id="alpha", label="Alpha", adapter_key="alpha"),
                Participant(id="beta", label="Beta", adapter_key="beta"),
            ],
            DebateLimits(),
        )
    )
    requests = [
        (participant, phase) for kind, participant, phase, _prompt in log if kind == "request"
    ]
    assert requests == [
        ("alpha", Phase.independent.value),
        ("beta", Phase.independent.value),
        ("alpha", Phase.critique.value),
        ("beta", Phase.critique.value),
        ("alpha", Phase.rebuttal.value),
        ("beta", Phase.rebuttal.value),
    ]
    assert debate.status is DebateStatus.completed
    assert [rnd.phase for rnd in debate.rounds] == [
        Phase.independent,
        Phase.critique,
        Phase.rebuttal,
    ]
    assert debate.synthesis is not None
    assert debate.synthesis.method == "coordinator_record_not_a_vote"


def test_changed_position_does_not_open_another_round(tmp_path: Path) -> None:
    question = "Does a revision add a round?"
    scripts = dissenting_pair(question)
    for key in scripts:
        rebuttal = Rebuttal.model_validate_json(scripts[key]["rebuttal"])
        rebuttal.changed = True
        scripts[key]["rebuttal"] = rebuttal.model_dump_json()
    debate, adapters, _store = run_debate(
        f"sqlite:///{tmp_path / 'debate.db'}",
        question,
        scripts,
    )
    total = sum(len(adapter.calls) for adapter in adapters.values())
    assert total == 6
    assert debate.status is DebateStatus.completed


def test_failed_participant_is_skipped_while_council_continues(tmp_path: Path) -> None:
    question = "Can one participant fail without ending the debate?"
    scripts = dissenting_pair(question)
    adapters = {
        "alpha": FailingAdapter("alpha", scripts["alpha"]),
        "beta": FakeAdapter("beta", scripts["beta"]),
    }
    store = DebateStore(f"sqlite:///{tmp_path / 'debate.db'}")
    debate = asyncio.run(
        Coordinator(store, adapters).start(
            question,
            [
                Participant(id="alpha", label="Alpha", adapter_key="alpha"),
                Participant(id="beta", label="Beta", adapter_key="beta"),
            ],
            DebateLimits(),
        )
    )

    alpha_turns = {
        rnd.phase: next(turn for turn in rnd.turns if turn.participant_id == "alpha")
        for rnd in debate.rounds
    }
    assert debate.status is DebateStatus.completed
    assert debate.synthesis is not None and debate.synthesis.partial
    assert debate.synthesis.verdict == "no definitive conclusion"
    assert alpha_turns[Phase.independent].status.value == "failed"
    assert alpha_turns[Phase.critique].status.value == "skipped"
    assert alpha_turns[Phase.rebuttal].status.value == "skipped"
    assert [call[2] for call in adapters["beta"].calls] == [
        Phase.independent.value,
        Phase.critique.value,
        Phase.rebuttal.value,
    ]


def test_debate_fails_when_every_participant_fails(tmp_path: Path) -> None:
    question = "What if nobody responds?"
    scripts = dissenting_pair(question)
    adapters = {key: FailingAdapter(key, phases) for key, phases in scripts.items()}
    store = DebateStore(f"sqlite:///{tmp_path / 'debate.db'}")
    debate = asyncio.run(
        Coordinator(store, adapters).start(
            question,
            [
                Participant(id="alpha", label="Alpha", adapter_key="alpha"),
                Participant(id="beta", label="Beta", adapter_key="beta"),
            ],
            DebateLimits(),
        )
    )

    assert debate.status is DebateStatus.failed
    assert debate.synthesis is not None and debate.synthesis.partial
    assert all(
        turn.status.value in {"failed", "skipped"}
        for rnd in debate.rounds
        for turn in rnd.turns
    )
