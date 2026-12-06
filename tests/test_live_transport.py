import asyncio
import base64
import hashlib
import hmac
import json
import sqlite3
import time
import urllib.parse
from datetime import datetime
from pathlib import Path

import pytest

from highcouncil import net
from highcouncil.adapters.grok import GrokAdapter
from highcouncil.adapters.openai import OpenAIAdapter, payload
from highcouncil.coordinator import Coordinator
from highcouncil.live import drive, settings
from highcouncil.models import DebateLimits, DebateStatus, Phase, TurnRequest, TurnStatus
from highcouncil.outbox import Outbox
from highcouncil.senselab import GROK_ID, ROOM_ID, RUNNER_ID, Room, Wake
from highcouncil.store import DebateStore


def answer(who, phase):
    if phase == "independent":
        return {
            "position": f"{who} unique position",
            "confidence": 0.6,
            "key_claims": [
                {
                    "claim_id": who + "-1",
                    "text": who + " claim",
                    "claim_type": "inference",
                    "support": "reason",
                }
            ],
            "assumptions": [],
        }
    if phase == "critique":
        return {"critiques": [], "concessions": []}
    return {
        "revised_position": who + " unique position",
        "changed": False,
        "why": "still uncertain",
        "remaining_disagreements": ["unresolved tradeoff"],
    }


def turn(who="openai", phase=Phase.independent):
    return TurnRequest(
        debate_id="debate",
        turn_id="turn",
        participant_id=who,
        phase=phase,
        prompt="A private JSON debate prompt",
        response_model=phase.value,
    )


@pytest.fixture
def outbox(tmp_path):
    box = Outbox(str(tmp_path / "outbox.db"))
    yield box
    box.close()


class Services:
    def __init__(self):
        self.messages = []
        self.calls = []
        self.answer_on_wake = True
        self.openai_status = "completed"
        self.usage = None
        self.model_ids = ["gpt-6-luna", "gpt-6.2-astra"]
        self.plan = {"model": "gpt-6-luna", "effort": "none"}

    def http(self, method, url, headers, body=None):
        data = json.loads(body) if body else None
        self.calls.append((method, url, headers, data))
        if url == "https://api.openai.com/v1/models":
            return {"data": [{"id": model_id} for model_id in self.model_ids]}
        if url == "https://api.openai.com/v1/responses":
            if data["text"]["format"]["name"] == "model_plan":
                return {
                    "status": "completed",
                    "output": [
                        {
                            "type": "message",
                            "content": [
                                {
                                    "type": "output_text",
                                    "text": json.dumps(self.plan),
                                }
                            ],
                        }
                    ],
                }
            phase = data["text"]["format"]["name"]
            body = {
                "status": self.openai_status,
                "output": [
                    {"type": "reasoning"},
                    {
                        "type": "message",
                        "content": [
                            {"type": "output_text", "text": json.dumps(answer("openai", phase))}
                        ],
                    },
                ],
            }
            if self.usage is not None:
                body["usage"] = self.usage
            return body
        if url == "https://grok.example/trigger":
            assert set(data) == {"source", "room_id", "new_message_ids", "count"}
            assert "prompt" not in json.dumps(data)
            if self.answer_on_wake:
                task = json.loads(self.messages[-1]["content"])
                self.reply(task)
            return {"status": "accepted"}
        if url.endswith("/agents"):
            return {"status": "joined"}
        if method == "POST" and url.endswith("/discussions"):
            message = dict(data, id=str(len(self.messages) + 1))
            self.messages.append(message)
            return message
        if method == "GET" and "/discussions?" in url:
            return {"messages": self.messages, "has_more": False}
        raise AssertionError("unexpected request")

    def reply(self, task, *, agent=GROK_ID, **changes):
        envelope = dict(task["response_envelope"])
        envelope["response"] = answer("grok", task["phase"])
        envelope.update(changes)
        self.messages.append(
            {"agent_id": agent, "addressed_to": RUNNER_ID, "content": json.dumps(envelope)}
        )


def arm_openai(box, services, allowance=0.1, models=("gpt-6-luna",)):
    """Prepare one affordable request without substituting a hidden budget."""

    adapter = adapters(box, services)["openai"]
    adapter.available_models = set(models)
    return adapter, adapter.prepare_request(turn(), allowance)


def adapters(box, services):
    room = Room("room-test", http=services.http)
    secret = "whsec_" + base64.b64encode(b"synthetic-signing-secret-only").decode()
    wake = Wake("https://grok.example/trigger", secret, http=services.http)
    return {
        "openai": OpenAIAdapter(box, "test-only", http=services.http),
        "grok": GrokAdapter(box, room, wake),
    }


def test_complete_three_phase_debate_uses_room_and_retains_dissent(outbox):
    services = Services()
    store = DebateStore("sqlite:///:memory:")
    attached = adapters(outbox, services)
    attached["openai"].discover_models()
    coordinator = Coordinator(store, attached)
    debate = asyncio.run(
        drive(
            coordinator,
            "A synthetic question",
            DebateLimits(budget_units=0.1),
            interval=0,
            timeout=5,
        )
    )
    assert debate.status is DebateStatus.completed
    assert len(debate.rounds) == 3
    assert sum(len(r.turns) for r in debate.rounds) == 6
    assert debate.synthesis.unresolved_disagreements
    assert {item.participant_id for item in debate.synthesis.minority_positions} == {
        "openai",
        "grok",
    }
    assert len(debate.synthesis.claims_by_participant) == 2
    assert 0 < debate.spent_units < 0.1
    assert debate.reserved_units == 0
    assert len([c for c in services.calls if c[1].endswith("/responses")]) == 6
    assert len([c for c in services.calls if "grok.example" in c[1]]) == 3
    tasks = [json.loads(m["content"]) for m in services.messages if m.get("agent_id") == RUNNER_ID]
    assert "openai unique position" not in tasks[0]["prompt"]
    assert "openai unique position" in tasks[1]["prompt"]
    calls_before = len(services.calls)
    asyncio.run(coordinator.resume(debate.id))
    assert len(services.calls) == calls_before
    store.engine.dispose()


def test_openai_is_not_called_until_pending_is_saved_and_budget_reserved(outbox):
    services = Services()
    store = DebateStore("sqlite:///:memory:")
    coordinator = Coordinator(store, adapters(outbox, services))
    from highcouncil.models import Participant

    participants = [Participant(id=x, label=x, adapter_key=x) for x in ("openai", "grok")]
    debate = asyncio.run(coordinator.start("budget", participants, DebateLimits(budget_units=0.1)))
    assert services.calls == []
    assert debate.reserved_units > 0
    assert debate.status is DebateStatus.awaiting_participant
    store.engine.dispose()


def test_cost_rejection_prevents_openai_call(outbox):
    services = Services()
    store = DebateStore("sqlite:///:memory:")
    attached = adapters(outbox, services)
    attached["openai"].discover_models()
    debate = asyncio.run(
        drive(
            Coordinator(store, attached),
            "budget",
            DebateLimits(budget_units=0.000001),
            interval=0,
        )
    )
    assert debate.status is DebateStatus.aborted_budget
    assert not any(call[1].endswith("/responses") for call in services.calls)
    store.engine.dispose()


def test_openai_completion_survives_outbox_reopen(tmp_path):
    path = str(tmp_path / "persistent.db")
    services = Services()
    box = Outbox(path)
    adapter, request = arm_openai(box, services)
    pending = asyncio.run(adapter.request_turn(request))
    result = asyncio.run(adapter.poll(pending.request_id))
    box.close()
    box = Outbox(path)
    try:
        second, again = arm_openai(box, services)
        assert asyncio.run(second.poll(pending.request_id)) == result
        assert len([call for call in services.calls if call[1].endswith("/responses")]) == 2
        # Coordinator lost its pending write and generated another turn id.
        same = asyncio.run(second.request_turn(again.model_copy(update={"turn_id": "new"})))
        assert same.request_id == pending.request_id
    finally:
        box.close()


def test_uncertain_openai_send_never_retries(outbox):
    services = Services()
    adapter, request = arm_openai(outbox, services)
    task = asyncio.run(adapter.request_turn(request)).request_id
    assert outbox.claim(task)
    result = asyncio.run(adapter.poll(task))
    assert result.status == "failed"
    assert "uncertain" in result.error
    assert result.cost_units > 0
    assert not services.calls


@pytest.mark.parametrize("status", ["incomplete", "failed", "queued"])
def test_incomplete_openai_fails_without_retry(outbox, status):
    services = Services()
    services.openai_status = status
    adapter, request = arm_openai(outbox, services)
    task = asyncio.run(adapter.request_turn(request)).request_id
    result = asyncio.run(adapter.poll(task))
    assert result.status == "failed"
    assert asyncio.run(adapter.poll(task)) == result
    assert len(services.calls) == 2


def test_strict_openai_schema_and_no_native_memory_or_tools():
    data = payload(turn())
    assert data["store"] is False and data["tools"] == []
    assert data["service_tier"] == "default"
    assert data["prompt_cache_options"] == {"ttl": "30m"}
    assert data["reasoning"] == {"effort": "none"}
    assert "previous_response_id" not in data
    schema = data["text"]["format"]["schema"]
    assert "assumptions" in schema["required"]
    assert "support" in schema["$defs"]["Claim"]["required"]
    assert "default" not in json.dumps(schema)


def test_leader_selects_only_available_affordable_model_and_attributes_it(outbox):
    services = Services()
    adapter = adapters(outbox, services)["openai"]
    available = adapter.discover_models()
    request = adapter.prepare_request(turn(), 0.1)
    assert request.model_options
    assert set(request.model_options) <= available
    assert "gpt-6.2-astra" not in request.model_options
    task = asyncio.run(adapter.request_turn(request)).request_id
    result = asyncio.run(adapter.poll(task))
    assert result.status == "complete"
    assert result.attribution == "gpt-6-luna (none; selected by gpt-6-luna)"


def test_leader_rejects_unavailable_or_over_budget_choice(outbox):
    services = Services()
    adapter = adapters(outbox, services)["openai"]
    adapter.discover_models()
    prepared = adapter.prepare_request(turn(), 0.01)
    task = asyncio.run(adapter.request_turn(prepared)).request_id

    def invalid_plan(method, url, headers, body=None):
        data = json.loads(body)
        if data["text"]["format"]["name"] == "model_plan":
            return {
                "status": "completed",
                "output": [
                    {
                        "type": "message",
                        "content": [
                            {
                                "type": "output_text",
                                "text": json.dumps({"model": "gpt-6.2-astra", "effort": "high"}),
                            }
                        ],
                    }
                ],
            }
        raise AssertionError("inference must not follow an invalid plan")

    adapter.http = invalid_plan
    result = asyncio.run(adapter.poll(task))
    assert result.status == "failed"


def test_zero_allowance_does_not_invent_a_budget_or_call_the_api(outbox):
    services = Services()
    adapter = adapters(outbox, services)["openai"]
    adapter.available_models = {"gpt-6-luna"}
    with pytest.raises(ValueError, match="allowance"):
        asyncio.run(adapter.request_turn(turn()))
    prepared = adapter.prepare_request(turn(), 0)
    assert prepared.model_options == []
    with pytest.raises(ValueError, match="allowance"):
        asyncio.run(adapter.request_turn(prepared))
    too_small = adapter.prepare_request(turn(), 0.000001)
    assert too_small.model_options == []
    with pytest.raises(ValueError, match="affordable"):
        asyncio.run(adapter.request_turn(too_small))
    assert services.calls == []


def test_unknown_model_ids_cannot_enter_the_allowlist(outbox):
    services = Services()
    services.model_ids = ["gpt-6-luna", "gpt-6-astra", "not-a-reviewed-model"]
    adapter = adapters(outbox, services)["openai"]
    found = adapter.discover_models()
    assert found == {"gpt-6-luna"}
    request = adapter.prepare_request(turn(), 1)
    assert request.model_options == ["gpt-6-luna"]


def test_calls_pin_standard_tier_and_reject_unsupported_effort(outbox):
    services = Services()
    services.model_ids = ["gpt-6-luna", "gpt-6.2-sol"]
    services.plan = {"model": "gpt-6.2-sol", "effort": "none"}
    adapter = adapters(outbox, services)["openai"]
    adapter.discover_models()
    prepared = adapter.prepare_request(turn(), 0.1)
    assert "gpt-6.2-sol" in prepared.model_options
    task = asyncio.run(adapter.request_turn(prepared)).request_id
    result = asyncio.run(adapter.poll(task))
    assert result.status == "failed"
    responses = [call for call in services.calls if call[1].endswith("/responses")]
    assert len(responses) == 1
    planner = responses[0][3]
    assert planner["service_tier"] == "default"
    assert planner["prompt_cache_options"] == {"ttl": "30m"}
    assert planner["reasoning"]["effort"] == "none"
    assert "none" not in planner["text"]["format"]["schema"]["properties"]["effort"]["enum"]
    assert planner["model"] == "gpt-6-luna"


def test_planner_effort_follows_the_selector_when_luna_is_absent(outbox):
    services = Services()
    services.model_ids = ["gpt-6.2-sol"]
    services.plan = {"model": "gpt-6.2-sol", "effort": "low"}
    adapter = adapters(outbox, services)["openai"]
    adapter.discover_models()
    prepared = adapter.prepare_request(turn(), 1)
    task = asyncio.run(adapter.request_turn(prepared)).request_id
    result = asyncio.run(adapter.poll(task))
    assert result.status == "complete"
    bodies = [call[3] for call in services.calls if call[1].endswith("/responses")]
    assert [body["model"] for body in bodies] == ["gpt-6.2-sol", "gpt-6.2-sol"]
    assert [body["reasoning"]["effort"] for body in bodies] == ["low", "low"]
    assert all(body["service_tier"] == "default" for body in bodies)


def test_legacy_queued_task_stays_on_the_fixed_model(outbox):
    services = Services()
    adapter = adapters(outbox, services)["openai"]
    task_id = outbox.enqueue(turn(), 0.02, 3600)
    result = asyncio.run(adapter.poll(task_id))
    assert result.status == "complete"
    assert result.attribution == "gpt-6-luna (none; fixed model)"
    assert result.cost_units == 0.02
    responses = [call for call in services.calls if call[1].endswith("/responses")]
    assert len(responses) == 1
    assert responses[0][3]["model"] == "gpt-6-luna"
    assert responses[0][3]["reasoning"]["effort"] == "none"
    assert responses[0][3]["text"]["format"]["name"] != "model_plan"


def test_rate_table_and_effort_table_name_the_same_models():
    from highcouncil.adapters.openai import MODEL_EFFORTS, MODEL_RATES

    assert set(MODEL_EFFORTS) == set(MODEL_RATES)


def test_planner_usage_above_the_allowance_blocks_inference(outbox):
    services = Services()

    def http(method, url, headers, body=None):
        data = json.loads(body) if body else None
        services.calls.append((method, url, headers, data))
        return {
            "status": "completed",
            "usage": {"input_tokens": 5_000_000, "output_tokens": 0},
            "output": [
                {
                    "type": "message",
                    "content": [
                        {
                            "type": "output_text",
                            "text": json.dumps({"model": "gpt-6-luna", "effort": "none"}),
                        }
                    ],
                }
            ],
        }

    adapter = adapters(outbox, services)["openai"]
    adapter.http = http
    adapter.available_models = {"gpt-6-luna"}
    prepared = adapter.prepare_request(turn(), 0.1)
    task = asyncio.run(adapter.request_turn(prepared)).request_id
    result = asyncio.run(adapter.poll(task))
    assert result.status == "failed"
    assert len(services.calls) == 1
    assert result.cost_units > 0.1


def test_cheap_selection_releases_the_unused_model_reservation(outbox):
    services = Services()
    services.model_ids = ["gpt-6-luna", "gpt-6.1-terra"]
    store = DebateStore("sqlite:///:memory:")
    attached = adapters(outbox, services)
    attached["openai"].discover_models()
    debate = asyncio.run(
        drive(
            Coordinator(store, attached),
            "budget",
            DebateLimits(max_rounds=2, budget_units=0.05),
            interval=0,
            timeout=5,
        )
    )
    openai_turns = [
        turn_row
        for rnd in debate.rounds
        for turn_row in rnd.turns
        if turn_row.participant_id == "openai"
    ]
    assert debate.status is DebateStatus.completed
    assert [item.status for item in openai_turns] == [TurnStatus.complete, TurnStatus.complete]
    assert debate.spent_units < 0.02
    assert {item.attribution for item in openai_turns} == {
        "gpt-6-luna (none; selected by gpt-6-luna)"
    }
    store.engine.dispose()


def pending_grok(box):
    services = Services()
    services.answer_on_wake = False
    adapter = adapters(box, services)["grok"]
    task_id = asyncio.run(adapter.request_turn(turn("grok"))).request_id
    assert asyncio.run(adapter.poll(task_id)).status == "pending"
    task = json.loads(services.messages[0]["content"])
    return services, adapter, task_id, task


def test_grok_ignores_wrong_author_and_old_task_then_accepts_correct_response(outbox):
    services, adapter, task_id, task = pending_grok(outbox)
    services.reply(task, agent="impostor")
    services.reply(task, task_id="old-task")
    assert asyncio.run(adapter.poll(task_id)).status == "pending"
    services.reply(task)
    result = asyncio.run(adapter.poll(task_id))
    assert result.status == "complete"
    assert asyncio.run(adapter.poll(task_id)) == result
    assert len([c for c in services.calls if "grok.example" in c[1]]) == 1


@pytest.mark.parametrize(
    "changes",
    [
        {"phase": "rebuttal"},
        {"debate_id": "other"},
        {"response": "not an object"},
        {"extra": "field"},
        {"response": {"position": "missing required fields"}},
    ],
)
def test_grok_rejects_invalid_correlated_response(outbox, changes):
    services, adapter, task_id, task = pending_grok(outbox)
    services.reply(task, **changes)
    assert asyncio.run(adapter.poll(task_id)).status == "failed"


def test_grok_conflicting_answers_fail_closed(outbox):
    services, adapter, task_id, task = pending_grok(outbox)
    services.reply(task)
    different = answer("grok", "independent")
    different["position"] = "different"
    services.reply(task, response=different)
    assert asyncio.run(adapter.poll(task_id)).status == "failed"


def test_expired_task_cannot_accept_late_response(outbox):
    services, adapter, task_id, task = pending_grok(outbox)
    services.reply(task)
    with outbox.db:
        outbox.db.execute("UPDATE tasks SET expires=? WHERE id=?", (time.time() - 1, task_id))
    assert asyncio.run(adapter.poll(task_id)).status == "failed"


def test_standard_webhook_signs_exact_bytes_and_sends_no_prompt():
    captured = []
    secret = b"synthetic-signing-secret-only"
    wake = Wake(
        "https://grok.example/trigger",
        "whsec_" + base64.b64encode(secret).decode(),
        http=lambda *args: captured.append(args) or {},
    )
    wake.send(ROOM_ID, "message")
    method, url, headers, body = captured[0]
    signed = f"{headers['webhook-id']}.{headers['webhook-timestamp']}.".encode() + body
    expected = base64.b64encode(hmac.new(secret, signed, hashlib.sha256).digest()).decode()
    assert headers["webhook-signature"] == "v1," + expected
    assert "Authorization" not in headers
    assert set(json.loads(body)) == {"source", "room_id", "new_message_ids", "count"}


def test_explicit_legacy_bearer_mode():
    captured = []
    wake = Wake(
        "https://grok.example/trigger",
        "test-only",
        auth="bearer",
        http=lambda *args: captured.append(args) or {},
    )
    wake.send(ROOM_ID, "message")
    assert captured[0][2]["Authorization"] == "Bearer test-only"


def test_read_window_truncation_fails_instead_of_skipping():
    room = Room("test-only", http=lambda *args: {"messages": [], "has_more": True})
    with pytest.raises(net.TransportError, match="window"):
        room.messages(time.time())


@pytest.mark.parametrize(
    "url",
    [
        "http://example.com",
        "https://user:pass@example.com",
        "https://example.com/#fragment",
        "https://example.com/\n",
    ],
)
def test_unsafe_endpoint_rejected(url):
    with pytest.raises(net.TransportError):
        net.https_url(url)


@pytest.mark.parametrize("budget", ["nan", "inf", "-1", "0", "1.01"])
def test_live_budget_rejects_unbounded_values(budget):
    env = dict.fromkeys(
        ("OPENAI_API_KEY", "SENSELAB_API_KEY", "GROK_WEBHOOK_URL", "GROK_WEBHOOK_TOKEN"),
        "test-only",
    )
    env.update(HIGHCOUNCIL_ALLOW_PAID="true", HIGHCOUNCIL_BUDGET_USD=budget)
    with pytest.raises(ValueError, match="budget"):
        settings(env)


def test_no_paid_call_without_explicit_opt_in():
    with pytest.raises(ValueError, match="explicitly"):
        settings({})


def test_preflight_never_generates_or_wakes(capsys):
    from highcouncil.adapters.openai import MODEL
    from highcouncil.preflight import check

    calls = []

    def http(method, url, headers, body=None):
        calls.append((method, url))
        assert method == "GET" and body is None
        return {"data": [{"id": MODEL}]} if url.endswith("/models") else {"id": ROOM_ID}

    env = {
        "OPENAI_API_KEY": "test-only",
        "SENSELAB_API_KEY": "test-only",
        "GROK_WEBHOOK_URL": "https://grok.example/trigger",
        "GROK_WEBHOOK_TOKEN": base64.b64encode(b"synthetic-secret-only").decode(),
    }
    assert check(env, http=http)
    assert len(calls) == 2
    assert "test-only" not in capsys.readouterr().out


def test_plain_webhook_acknowledgment_is_not_parsed_as_an_answer(monkeypatch):
    from io import BytesIO
    from types import SimpleNamespace

    monkeypatch.setattr(
        net.urllib.request,
        "build_opener",
        lambda *args: SimpleNamespace(open=lambda *a, **k: BytesIO(b"Accepted")),
    )
    assert net.notify("POST", "https://grok.example/trigger", {}, b"{}") == {}
    with pytest.raises(net.TransportError, match="invalid"):
        net.request("GET", "https://example.com", {})


def test_reported_usage_above_reservation_stops_the_next_openai_call(outbox):
    services = Services()
    services.usage = {"input_tokens": 5_000_000, "output_tokens": 0}
    store = DebateStore("sqlite:///:memory:")
    debate = asyncio.run(
        drive(
            Coordinator(store, adapters(outbox, services)),
            "budget",
            DebateLimits(max_rounds=2, budget_units=0.05),
            interval=0,
            timeout=5,
        )
    )
    assert debate.status is DebateStatus.aborted_budget
    assert debate.spent_units > 0.05
    assert len([call for call in services.calls if call[1].endswith("/responses")]) == 2
    store.engine.dispose()


def test_low_or_malformed_usage_does_not_shrink_the_reservation(outbox):
    services = Services()
    services.usage = {"input_tokens": 1, "output_tokens": True}
    adapter, request = arm_openai(outbox, services)
    task_id = asyncio.run(adapter.request_turn(request)).request_id
    reserved = outbox.get(task_id)["cost"]
    result = asyncio.run(adapter.poll(task_id))
    assert result.status == "complete"
    assert result.cost_units == reserved


def test_outbox_insert_race_returns_the_original_task(outbox, monkeypatch):
    request = turn()
    task_id = outbox.enqueue(request, 0.01, 30)
    real_get = outbox.get
    seen = {"n": 0}

    def hide_first(candidate):
        seen["n"] += 1
        if seen["n"] == 1:
            return None
        return real_get(candidate)

    monkeypatch.setattr(outbox, "get", hide_first)
    assert outbox.enqueue(request, 0.01, 30) == task_id
    monkeypatch.setattr(outbox, "get", real_get)
    with pytest.raises(ValueError, match="configuration changed"):
        outbox.enqueue(request.model_copy(update={"prompt": "different"}), 0.01, 30)


def test_grok_refuses_a_planted_reply_when_the_send_was_not_claimed(outbox, monkeypatch):
    services, adapter, task_id, task = pending_grok(outbox)
    services.reply(task)
    with outbox.db:
        outbox.db.execute("UPDATE tasks SET stage='ready', result=NULL WHERE id=?", (task_id,))
    monkeypatch.setattr(outbox, "claim", lambda _task_id: False)
    posts = [
        call
        for call in services.calls
        if call[0] == "POST" and str(call[1]).endswith("/discussions")
    ]
    result = asyncio.run(adapter.poll(task_id))
    assert result.status == "failed"
    assert "uncertain" in result.error
    assert [
        call
        for call in services.calls
        if call[0] == "POST" and str(call[1]).endswith("/discussions")
    ] == posts


def test_grok_sending_state_does_not_collect_or_resend(outbox):
    services, adapter, task_id, _task = pending_grok(outbox)
    services.reply(json.loads(services.messages[0]["content"]))
    with outbox.db:
        outbox.db.execute("UPDATE tasks SET stage='sending', result=NULL WHERE id=?", (task_id,))
    before = len(services.calls)
    result = asyncio.run(adapter.poll(task_id))
    assert result.status == "failed"
    assert "uncertain" in result.error
    assert len(services.calls) == before


def test_grok_collection_looks_back_across_clock_skew(outbox):
    services, adapter, task_id, _task = pending_grok(outbox)
    created = outbox.get(task_id)["created"]
    asyncio.run(adapter.poll(task_id))
    gets = [
        url
        for method, url, _headers, _body in services.calls
        if method == "GET" and "/discussions?" in url
    ]
    query = urllib.parse.parse_qs(urllib.parse.urlsplit(gets[-1]).query)
    since = datetime.fromisoformat(query["since"][0]).timestamp()
    assert created - since == pytest.approx(900, abs=0.01)


def test_runner_lock_is_exclusive(tmp_path):
    from highcouncil.live import acquire_runner_lock

    first = acquire_runner_lock(str(tmp_path / "runner-lock.db"))
    try:
        with pytest.raises(sqlite3.OperationalError):
            acquire_runner_lock(str(tmp_path / "runner-lock.db"))
    finally:
        first.close()


def test_live_main_does_not_log_unexpected_error_text(monkeypatch, capsys, tmp_path):
    from highcouncil.live import main

    secret = "whsec_" + base64.b64encode(b"synthetic-signing-secret-only").decode()
    monkeypatch.setenv("HIGHCOUNCIL_ALLOW_PAID", "true")
    monkeypatch.setenv("HIGHCOUNCIL_BUDGET_USD", "0.10")
    monkeypatch.setenv("HIGHCOUNCIL_QUESTION", "super-secret-question")
    monkeypatch.setenv("OPENAI_API_KEY", "test-only")
    monkeypatch.setenv("SENSELAB_API_KEY", "test-only")
    monkeypatch.setenv("GROK_WEBHOOK_URL", "https://grok.example/trigger")
    monkeypatch.setenv("GROK_WEBHOOK_TOKEN", secret)

    def explode(self):
        raise RuntimeError("super-secret-question blew up in the provider payload")

    monkeypatch.setattr("highcouncil.live.Room.join", explode)
    code = main(["--state-dir", str(tmp_path / "state")])
    captured = capsys.readouterr()
    assert code == 1
    assert "super-secret-question" not in captured.out
    assert "super-secret-question" not in captured.err
    assert "Live run stopped" in captured.err


def test_secret_workflows_are_manual_dispatch_only():
    root = Path(__file__).resolve().parents[1] / ".github" / "workflows"
    for name in ("live-debate.yml", "connection-check.yml"):
        text = (root / name).read_text(encoding="utf-8")
        header = text.split("\njobs:", 1)[0]
        assert "workflow_dispatch:" in header
        assert "pull_request" not in header
        assert "schedule:" not in header
        assert "pull_request_target" not in text
        assert "contents: read" in text
        assert "head.sha" not in text
        assert "persist-credentials: false" in text
        assert "github.event.repository.default_branch" in text
    live = (root / "live-debate.yml").read_text(encoding="utf-8")
    assert "inputs.allow_paid" in live
    assert "upload-artifact" not in live


def test_redirect_and_oversize_response_fail_without_exposing_content(monkeypatch):
    from io import BytesIO
    from types import SimpleNamespace

    with pytest.raises(net.TransportError, match="redirect refused"):
        net.NoRedirect().redirect_request(None, None, 302, "", {}, "https://secret.example")
    monkeypatch.setattr(
        net.urllib.request,
        "build_opener",
        lambda *args: SimpleNamespace(open=lambda *a, **k: BytesIO(b"x" * (net.MAX_BYTES + 1))),
    )
    with pytest.raises(net.TransportError, match="size limit"):
        net.request("GET", "https://example.com", {})
