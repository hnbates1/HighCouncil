"""A pending answer is stored, and a new store can resume it without re-asking."""

import asyncio
from pathlib import Path

from support import run_debate

from highcouncil.coordinator import Coordinator
from highcouncil.demo import ALPHA_CLAIM, BETA_CLAIM, dissenting_pair
from highcouncil.models import DebateStatus, Phase
from highcouncil.store import DebateStore


def test_resume_after_pending_answer_uses_sqlite(tmp_path: Path) -> None:
    question = "Can the council wait?"
    url = f"sqlite:///{tmp_path / 'debate.db'}"
    scripts = dissenting_pair(question)
    debate, adapters, store = run_debate(
        url,
        question,
        scripts,
        adapter_options={"alpha": {"pending_before_complete": 1}},
    )

    assert debate.status is DebateStatus.awaiting_participant
    assert len(debate.rounds) == 1
    assert debate.rounds[0].phase is Phase.independent
    alpha_turn = next(turn for turn in debate.rounds[0].turns if turn.participant_id == "alpha")
    beta_turn = next(turn for turn in debate.rounds[0].turns if turn.participant_id == "beta")
    assert alpha_turn.status.value == "pending"
    assert alpha_turn.request_id
    assert beta_turn.status.value == "complete"
    assert ALPHA_CLAIM not in beta_turn.prompt
    assert BETA_CLAIM not in alpha_turn.prompt
    alpha_requests = [call for call in adapters["alpha"].calls if call[0] == "request"]
    assert len(alpha_requests) == 1

    store.engine.dispose()
    resumed_store = DebateStore(url)
    loaded = resumed_store.load(debate.id)
    assert loaded.status is DebateStatus.awaiting_participant
    assert loaded.rounds[0].turns

    coordinator = Coordinator(resumed_store, adapters)
    finished = asyncio.run(coordinator.resume(debate.id))

    assert finished.status is DebateStatus.completed
    assert finished.synthesis is not None
    alpha_requests_after = [
        call
        for call in adapters["alpha"].calls
        if call[0] == "request" and call[2] == Phase.independent.value
    ]
    alpha_polls = [
        call
        for call in adapters["alpha"].calls
        if call[0] == "poll" and call[2] == Phase.independent.value
    ]
    assert len(alpha_requests_after) == 1
    assert len(alpha_polls) == 1
    claim_ids = {
        claim.claim_id
        for group in finished.synthesis.claims_by_participant
        for claim in group.claims
    }
    assert ALPHA_CLAIM in claim_ids
    assert BETA_CLAIM in claim_ids


def test_still_pending_poll_does_not_enqueue_again(tmp_path: Path) -> None:
    question = "Still waiting"
    url = f"sqlite:///{tmp_path / 'debate.db'}"
    scripts = dissenting_pair(question)
    debate, adapters, store = run_debate(
        url,
        question,
        scripts,
        adapter_options={"alpha": {"pending_before_complete": 2}},
    )
    assert debate.status is DebateStatus.awaiting_participant
    again = asyncio.run(Coordinator(store, adapters).resume(debate.id))
    assert again.status is DebateStatus.awaiting_participant
    requests = [call for call in adapters["alpha"].calls if call[0] == "request"]
    polls = [call for call in adapters["alpha"].calls if call[0] == "poll"]
    assert len(requests) == 1
    assert len(polls) == 1
    done = asyncio.run(Coordinator(store, adapters).resume(debate.id))
    assert done.status is DebateStatus.completed
    requests = [
        call
        for call in adapters["alpha"].calls
        if call[0] == "request" and call[2] == "independent"
    ]
    assert len(requests) == 1
