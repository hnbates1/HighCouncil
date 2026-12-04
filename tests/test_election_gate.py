"""The optional election gate must fail closed and must not erase dissent."""

import asyncio

from sqlalchemy import text

from highcouncil.coordinator import Coordinator
from highcouncil.demo import dissenting_pair
from highcouncil.election import Status
from highcouncil.election_service import ElectionService
from highcouncil.fake import FakeAdapter
from highcouncil.models import DebateLimits, DebateStatus, Participant
from highcouncil.store import DebateStore


def _participants() -> list[Participant]:
    return [
        Participant(id="alpha", label="Alpha", adapter_key="alpha"),
        Participant(id="beta", label="Beta", adapter_key="beta"),
    ]


def _adapters() -> dict[str, FakeAdapter]:
    scripts = dissenting_pair("Which head may open this debate?")
    return {key: FakeAdapter(key, phases) for key, phases in scripts.items()}


def _audit(store: DebateStore, debate_id: str) -> list[tuple[str, str]]:
    with store.engine.connect() as connection:
        rows = connection.execute(
            text("SELECT action, detail FROM audit_log WHERE debate_id = :debate_id"),
            {"debate_id": debate_id},
        ).fetchall()
    return [(row[0], row[1]) for row in rows]


def test_missing_or_outside_head_issues_no_turns(tmp_path):
    store = DebateStore(f"sqlite:///{tmp_path / 'debate.db'}")
    limits = DebateLimits(max_rounds=1)

    class Outsider:
        def status(self, topic):
            return {"status": Status.ELECTED, "winner": "outsider"}

    debate = asyncio.run(
        Coordinator(store, _adapters(), elections=Outsider()).start(
            "Question", _participants(), limits
        )
    )
    assert debate.rounds == []
    assert any(
        detail == "elected head is not a debate participant"
        for _, detail in _audit(store, debate.id)
    )

    class Missing:
        def status(self, topic):
            raise KeyError(topic)

    other = DebateStore(f"sqlite:///{tmp_path / 'other.db'}")
    blocked = asyncio.run(
        Coordinator(other, _adapters(), elections=Missing()).start(
            "Question", _participants(), limits
        )
    )
    assert blocked.rounds == []
    assert blocked.status is DebateStatus.running
    assert any(detail == "no election for this debate" for _, detail in _audit(other, blocked.id))


def test_elected_participant_opens_debate_and_keeps_dissent(tmp_path):
    now = [0]
    service = ElectionService(
        tmp_path / "elections.db",
        {"alpha": "token-alpha", "beta": "token-beta"},
        "owner",
        clock=lambda: now[0],
    )
    store = DebateStore(f"sqlite:///{tmp_path / 'debate.db'}")
    coordinator = Coordinator(store, _adapters(), elections=service)
    limits = DebateLimits(max_rounds=1)
    blocked = asyncio.run(coordinator.start("Question", _participants(), limits))
    assert blocked.rounds == []

    service.start(blocked.id, {"alpha", "beta"}, {"alpha", "beta"}, "owner", duration=5)
    for voter, token in (("alpha", "token-alpha"), ("beta", "token-beta")):
        service.vote(blocked.id, voter, "alpha", "qualified", token, generation=1, round_number=1)
    now[0] = 5
    assert service.close(blocked.id, "owner").winner == "alpha"

    debate = asyncio.run(coordinator.resume(blocked.id))
    assert debate.rounds
    assert debate.synthesis is not None
    positions = debate.synthesis.unresolved_disagreements[0].positions_by_participant
    assert "alpha" in positions and "beta" in positions
    claim_ids = {
        claim.claim_id for group in debate.synthesis.claims_by_participant for claim in group.claims
    }
    assert "ALPHA_CLAIM_ADAPTATION" in claim_ids
    assert "BETA_CLAIM_REPLICATORS" in claim_ids
