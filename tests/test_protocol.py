"""Protocol order is fixed: independent, then critique, then rebuttal, then synthesis."""

import asyncio
from pathlib import Path

from support import run_debate

from highcouncil.coordinator import Coordinator
from highcouncil.demo import dissenting_pair
from highcouncil.fake import FakeAdapter
from highcouncil.models import DebateLimits, DebateStatus, Participant, Phase, Rebuttal
from highcouncil.store import DebateStore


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
