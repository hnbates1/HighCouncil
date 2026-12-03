"""Subscription-first debate through the real coordinator, queue, and SQLite."""

import asyncio
import json
from pathlib import Path

import pytest

from highcouncil.adapters.manual import ManualTransportAdapter
from highcouncil.cli import main
from highcouncil.coordinator import Coordinator
from highcouncil.manual_transport import PRESENTED_TOKEN_ENV, TOKEN_ENV, ManualTransport
from highcouncil.manual_transport import main as queue_main
from highcouncil.models import (
    Claim,
    ClaimType,
    Critique,
    CritiqueItem,
    DebateLimits,
    DebateStatus,
    IndependentAnswer,
    Participant,
    Phase,
    Rebuttal,
    TurnStatus,
)
from highcouncil.store import DebateStore

TOKEN = "test-token"
CHATGPT_CLAIM = "CHATGPT_CLAIM"
GROK_CLAIM = "GROK_CLAIM"
DISAGREEMENT = "Whether adaptation outruns replicator rewriting is unsettled."
QUESTION = "Which civilization would prevail?"


def _participants() -> list[Participant]:
    return [
        Participant(id="chatgpt", label="chatgpt", adapter_key="chatgpt"),
        Participant(id="grok", label="grok", adapter_key="grok"),
    ]


def _answer(position: str, claim_id: str, claim: str) -> str:
    payload = IndependentAnswer(
        position=position,
        confidence=0.4,
        key_claims=[
            Claim(
                claim_id=claim_id,
                text=claim,
                claim_type=ClaimType.speculation,
                support="in-universe reasoning, not a measured fact",
            )
        ],
        assumptions=["The scenario stays inside the stated fiction."],
    )
    return payload.model_dump_json()


def _scripts() -> dict[str, dict[str, str]]:
    chatgpt_position = "ChatGPT holds that the Borg prevail."
    grok_position = "Grok holds that the Asurans prevail."
    return {
        "chatgpt": {
            "independent": _answer(
                chatgpt_position,
                CHATGPT_CLAIM,
                "Adaptation overcomes a fixed opposing technology.",
            ),
            "critique": Critique(
                critiques=[
                    CritiqueItem(
                        target_participant_id="grok",
                        target_claim_id=GROK_CLAIM,
                        objection="Replicator rewriting is asserted without a limit on adaptation.",
                        severity="high",
                    )
                ],
                concessions=[],
            ).model_dump_json(),
            "rebuttal": Rebuttal(
                revised_position=chatgpt_position,
                changed=False,
                why="The critique does not show a bound on adaptation.",
                remaining_disagreements=[DISAGREEMENT],
            ).model_dump_json(),
        },
        "grok": {
            "independent": _answer(
                grok_position,
                GROK_CLAIM,
                "Replicator technology can rewrite an opponent faster than adaptation.",
            ),
            "critique": Critique(
                critiques=[
                    CritiqueItem(
                        target_participant_id="chatgpt",
                        target_claim_id=CHATGPT_CLAIM,
                        objection=(
                            "Adaptation is not shown to survive a rewrite of its own pattern."
                        ),
                        severity="high",
                    )
                ],
                concessions=[],
            ).model_dump_json(),
            "rebuttal": Rebuttal(
                revised_position=grok_position,
                changed=False,
                why="The objection to rewriting was not answered.",
                remaining_disagreements=[DISAGREEMENT],
            ).model_dump_json(),
        },
    }


def _coordinator(tmp_path: Path, transport: ManualTransport) -> tuple[Coordinator, DebateStore]:
    store = DebateStore(f"sqlite:///{tmp_path / 'debate.db'}")
    adapters = {
        "chatgpt": ManualTransportAdapter(transport, "chatgpt"),
        "grok": ManualTransportAdapter(transport, "grok"),
    }
    return Coordinator(store, adapters), store


def _drive(coordinator: Coordinator, debate, transport: ManualTransport, scripts, token: str):
    steps = 0
    while debate.status is DebateStatus.awaiting_participant:
        steps += 1
        assert steps <= 6
        pending = [
            turn for rnd in debate.rounds for turn in rnd.turns if turn.status is TurnStatus.pending
        ]
        assert pending
        for turn in pending:
            assert turn.request_id
            exported = transport.export_prompt(turn.participant_id, turn.request_id, token=token)
            assert "untrusted debate data" in exported
            assert QUESTION in exported
            phase_json = scripts[turn.participant_id][turn.phase.value]
            payload = json.dumps({"task_id": turn.request_id, "response": phase_json})
            key = f"submit:{turn.request_id}"
            with pytest.raises(PermissionError):
                transport.submit(turn.participant_id, payload, idempotency_key=key)
            with pytest.raises(PermissionError):
                transport.submit(
                    turn.participant_id,
                    payload,
                    token="wrong-token",
                    idempotency_key=key,
                )
            first = transport.submit(
                turn.participant_id,
                payload,
                token=token,
                idempotency_key=key,
            )
            overwritten = json.dumps(
                {"task_id": turn.request_id, "response": "OVERWRITTEN_POSITION"}
            )
            replay = transport.submit(
                turn.participant_id,
                overwritten,
                token=token,
                idempotency_key=key,
            )
            assert replay.replayed is True
            assert replay.response == first.response
            assert replay.response == phase_json
        debate = asyncio.run(coordinator.resume(debate.id))
    return debate


def test_subscription_first_debate_keeps_dissent_and_rejects_bad_submits(tmp_path, monkeypatch):
    monkeypatch.delenv(TOKEN_ENV, raising=False)
    monkeypatch.delenv("HIGHCOUNCIL_MANUAL_COST_UNITS", raising=False)
    transport = ManualTransport(str(tmp_path / "queue.db"))
    with pytest.raises(PermissionError):
        transport.submit("chatgpt", "{}", idempotency_key="unset")
    monkeypatch.setenv(TOKEN_ENV, TOKEN)
    scripts = _scripts()
    coordinator, store = _coordinator(tmp_path, transport)
    debate = asyncio.run(coordinator.start(QUESTION, _participants(), DebateLimits()))
    debate = _drive(coordinator, debate, transport, scripts, TOKEN)

    assert debate.status is DebateStatus.completed
    assert debate.spent_units == 0
    assert [rnd.phase for rnd in debate.rounds] == [
        Phase.independent,
        Phase.critique,
        Phase.rebuttal,
    ]
    complete = [
        turn for rnd in debate.rounds for turn in rnd.turns if turn.status is TurnStatus.complete
    ]
    assert len(complete) == 6
    tasks = transport.db.execute("SELECT COUNT(*) FROM manual_tasks").fetchone()[0]
    keys = transport.db.execute("SELECT COUNT(*) FROM submission_keys").fetchone()[0]
    assert tasks == 6
    assert keys == 6
    for turn in debate.rounds[0].turns:
        other = GROK_CLAIM if turn.participant_id == "chatgpt" else CHATGPT_CLAIM
        assert other not in (turn.prompt or "")
    for turn in debate.rounds[1].turns:
        other = GROK_CLAIM if turn.participant_id == "chatgpt" else CHATGPT_CLAIM
        assert other in (turn.prompt or "")
    synthesis = debate.synthesis
    assert synthesis is not None
    assert synthesis.verdict == "no definitive conclusion"
    assert synthesis.partial is False
    positions = synthesis.unresolved_disagreements[0].positions_by_participant
    assert positions["chatgpt"] != positions["grok"]
    assert "Borg" in positions["chatgpt"]
    assert "Asurans" in positions["grok"]
    rendered = synthesis.model_dump_json()
    assert DISAGREEMENT in rendered
    assert "OVERWRITTEN_POSITION" not in rendered
    claim_ids = {
        claim.claim_id for group in synthesis.claims_by_participant for claim in group.claims
    }
    assert claim_ids == {CHATGPT_CLAIM, GROK_CLAIM}
    assert {item.participant_id for item in synthesis.minority_positions} == {"chatgpt", "grok"}
    transport.close()
    store.engine.dispose()


def test_turn_cap_stops_a_runaway(tmp_path, monkeypatch):
    monkeypatch.setenv(TOKEN_ENV, TOKEN)
    transport = ManualTransport(str(tmp_path / "queue.db"))
    coordinator, store = _coordinator(tmp_path, transport)
    debate = asyncio.run(
        coordinator.start(QUESTION, _participants(), DebateLimits(max_turns=1, budget_units=100))
    )
    assert debate.status is DebateStatus.awaiting_participant
    pending = [
        turn for rnd in debate.rounds for turn in rnd.turns if turn.status is TurnStatus.pending
    ]
    assert len(pending) == 1
    turn = pending[0]
    payload = json.dumps(
        {
            "task_id": turn.request_id,
            "response": _scripts()[turn.participant_id]["independent"],
        }
    )
    transport.submit(
        turn.participant_id,
        payload,
        token=TOKEN,
        idempotency_key=f"submit:{turn.request_id}",
    )
    finished = asyncio.run(coordinator.resume(debate.id))
    assert finished.status is DebateStatus.aborted_limits
    assert finished.synthesis is not None
    assert finished.synthesis.partial is True
    assert finished.synthesis.verdict == "no definitive conclusion"
    assert transport.db.execute("SELECT COUNT(*) FROM manual_tasks").fetchone()[0] == 1
    again = asyncio.run(coordinator.resume(debate.id))
    assert again.status is DebateStatus.aborted_limits
    assert transport.db.execute("SELECT COUNT(*) FROM manual_tasks").fetchone()[0] == 1
    transport.close()
    store.engine.dispose()


def test_round_cap_stops_after_the_configured_phase(tmp_path, monkeypatch):
    monkeypatch.setenv(TOKEN_ENV, TOKEN)
    monkeypatch.delenv("HIGHCOUNCIL_MANUAL_COST_UNITS", raising=False)
    transport = ManualTransport(str(tmp_path / "queue.db"))
    coordinator, store = _coordinator(tmp_path, transport)
    debate = asyncio.run(coordinator.start(QUESTION, _participants(), DebateLimits(max_rounds=1)))
    debate = _drive(coordinator, debate, transport, _scripts(), TOKEN)
    assert debate.status is DebateStatus.completed
    assert [rnd.phase for rnd in debate.rounds] == [Phase.independent]
    assert transport.db.execute("SELECT COUNT(*) FROM manual_tasks").fetchone()[0] == 2
    assert debate.synthesis is not None
    assert debate.synthesis.verdict == "no definitive conclusion"
    transport.close()
    store.engine.dispose()


def test_expired_manual_task_fails_the_turn(tmp_path, monkeypatch):
    monkeypatch.setenv(TOKEN_ENV, TOKEN)
    clock = {"now": 1_000.0}
    transport = ManualTransport(
        str(tmp_path / "queue.db"),
        ttl_seconds=1,
        clock=lambda: clock["now"],
    )
    coordinator, store = _coordinator(tmp_path, transport)
    debate = asyncio.run(coordinator.start(QUESTION, _participants(), DebateLimits(max_rounds=1)))
    assert debate.status is DebateStatus.awaiting_participant
    clock["now"] = 1_002.0
    finished = asyncio.run(coordinator.resume(debate.id))
    assert finished.status is DebateStatus.failed
    assert finished.error is not None
    assert "expired" in finished.error
    assert finished.synthesis is not None
    assert finished.synthesis.partial is True
    transport.close()
    store.engine.dispose()


def test_manual_cli_round_rejects_a_bad_token_and_a_repeat(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv(TOKEN_ENV, TOKEN)
    monkeypatch.setenv(PRESENTED_TOKEN_ENV, "wrong-token")
    db = tmp_path / "debate.db"
    queue = tmp_path / "queue.db"
    code = main(
        [
            "debate",
            QUESTION,
            "--manual",
            "--max-rounds",
            "1",
            "--db",
            str(db),
            "--queue-db",
            str(queue),
        ]
    )
    captured = capsys.readouterr()
    assert code == 3
    assert "awaiting_participant" in captured.out
    debate_id = captured.out.split("debate_id=", 1)[1].splitlines()[0]
    pending = {}
    for line in captured.out.splitlines():
        if not line.startswith("pending "):
            continue
        fields = dict(item.split("=", 1) for item in line.split()[1:])
        pending[fields["agent"]] = fields["task_id"]
    assert set(pending) == {"chatgpt", "grok"}

    scripts = _scripts()
    files = {}
    for agent, task_id in pending.items():
        path = tmp_path / f"{agent}.json"
        path.write_text(
            json.dumps({"task_id": task_id, "response": scripts[agent]["independent"]}),
            encoding="utf-8",
        )
        files[agent] = path
        rejected = queue_main(
            [
                "--db",
                str(queue),
                "submit",
                "--agent",
                agent,
                "--idempotency-key",
                task_id,
                "--payload-file",
                str(path),
            ]
        )
        assert rejected == 1

    monkeypatch.setenv(PRESENTED_TOKEN_ENV, TOKEN)
    for agent, task_id in pending.items():
        args = [
            "--db",
            str(queue),
            "submit",
            "--agent",
            agent,
            "--idempotency-key",
            task_id,
            "--payload-file",
            str(files[agent]),
        ]
        assert queue_main(args) == 0
        altered = tmp_path / f"{agent}-altered.json"
        altered.write_text(
            json.dumps({"task_id": task_id, "response": "OVERWRITTEN_POSITION"}),
            encoding="utf-8",
        )
        args[-1] = str(altered)
        assert queue_main(args) == 0
    capsys.readouterr()

    code = main(
        [
            "debate",
            "--manual",
            "--resume",
            debate_id,
            "--db",
            str(db),
            "--queue-db",
            str(queue),
        ]
    )
    resumed = capsys.readouterr()
    assert code == 0
    assert "no definitive conclusion" in resumed.out
    assert "OVERWRITTEN_POSITION" not in resumed.out
    loaded = DebateStore(f"sqlite:///{db}").load(debate_id)
    assert loaded.status is DebateStatus.completed
    assert [rnd.phase for rnd in loaded.rounds] == [Phase.independent]
    assert loaded.spent_units == 0
    transport = ManualTransport(str(queue))
    assert transport.db.execute("SELECT COUNT(*) FROM manual_tasks").fetchone()[0] == 2
    assert transport.db.execute("SELECT COUNT(*) FROM submission_keys").fetchone()[0] == 2
    transport.close()


def test_manual_cli_fails_closed_without_a_configured_token(tmp_path, monkeypatch, capsys):
    monkeypatch.delenv(TOKEN_ENV, raising=False)
    code = main(
        [
            "debate",
            QUESTION,
            "--manual",
            "--db",
            str(tmp_path / "debate.db"),
            "--queue-db",
            str(tmp_path / "queue.db"),
        ]
    )
    assert code == 1
    assert "unset" in capsys.readouterr().err
