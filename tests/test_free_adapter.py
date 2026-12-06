"""Mocked HTTP coverage for the free OpenAI-compatible adapter."""

import asyncio
import json
import sqlite3
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from highcouncil import net
from highcouncil.adapters.free import (
    GEMINI_BASE,
    GEMINI_MODELS,
    GROQ_BASE,
    GROQ_MODELS,
    OLLAMA_DEFAULT,
    OPENROUTER_BASE,
    PRIVATE_MARK,
    PRODUCTION_ALLOWLIST,
    Allowlist,
    CallBudget,
    FreeAdapter,
    ProviderConfig,
    RateGate,
    normalize_ollama_base,
    roster_from_env,
)
from highcouncil.coordinator import Coordinator
from highcouncil.free import diagnostic_lines, failure_code, run
from highcouncil.models import (
    Debate,
    DebateLimits,
    DebateStatus,
    Participant,
    Phase,
    Question,
    Round,
    Turn,
    TurnRequest,
    TurnStatus,
)
from highcouncil.outbox import Outbox
from highcouncil.sqliteutil import sqlite_url_for_path
from highcouncil.store import DebateStore

GEMINI_KEY = "gemini-test-key"
GROQ_KEY = "groq-test-key"
ROUTER_KEY = "openrouter-test-key"
GEMINI_URL = GEMINI_BASE + "/chat/completions"
OLLAMA_URL = OLLAMA_DEFAULT + "/chat/completions"
GROQ_URL = GROQ_BASE + "/chat/completions"
ROUTER_URL = OPENROUTER_BASE + "/chat/completions"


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


def phase_of(prompt):
    if "Phase: rebuttal" in prompt:
        return "rebuttal"
    if "Phase: critique" in prompt:
        return "critique"
    return "independent"


def chat(who, phase="independent", *, status=200, retry_after=None, body=None):
    if body is None and status == 200:
        body = {
            "object": "chat.completion",
            "choices": [
                {
                    "index": 0,
                    "message": {"role": "assistant", "content": json.dumps(answer(who, phase))},
                    "finish_reason": "stop",
                }
            ],
        }
    return net.HttpResponse(status, body or {}, retry_after)


def request(
    who="gemini", phase=Phase.independent, prompt="Return the phase JSON.", debate_id="debate"
):
    return TurnRequest(
        debate_id=debate_id,
        turn_id="turn-" + phase.value,
        participant_id=who,
        phase=phase,
        prompt=prompt,
        response_model=phase.value,
    )


def gemini(model="gemini-2.5-flash", key=GEMINI_KEY):
    return ProviderConfig("gemini", model, GEMINI_BASE, key)


def ollama(model="qwen3.5:9b", base=OLLAMA_DEFAULT):
    return ProviderConfig("ollama", model, base, None)


class Scripted:
    def __init__(self, handler):
        self.handler = handler
        self.calls = []

    def __call__(self, method, url, headers, body, *, timeout, allow_loopback_http):
        payload = json.loads(body)
        self.calls.append(
            {
                "method": method,
                "url": url,
                "headers": headers,
                "body": payload,
                "timeout": timeout,
                "loopback": allow_loopback_http,
            }
        )
        return self.handler(url, headers, payload)


def noop_gate():
    return RateGate(sleep=lambda _seconds: None, clock=lambda: 0.0)


def adapter(box, providers, http, **kwargs):
    return FreeAdapter(
        box,
        kwargs.pop("participant_id", "gemini"),
        providers,
        http=http,
        gate=kwargs.pop("gate", None) or noop_gate(),
        budget=kwargs.pop("budget", None),
        **kwargs,
    )


def settle(box, providers, http, turn=None, **kwargs):
    client = adapter(box, providers, http, **kwargs)
    pending = asyncio.run(client.request_turn(turn or request()))
    return client, asyncio.run(client.poll(pending.request_id))


@pytest.fixture
def outbox(tmp_path):
    box = Outbox(str(tmp_path / "outbox.db"))
    yield box
    box.close()


def test_production_allowlist_refuses_unverified_and_priced_models():
    assert "gemini-4-hydrogen" not in GEMINI_MODELS
    assert GROQ_MODELS == frozenset()
    assert not PRODUCTION_ALLOWLIST.permits("groq", "openai/gpt-oss-20b")
    assert not PRODUCTION_ALLOWLIST.permits("gemini", "gemini-4-hydrogen")
    assert not PRODUCTION_ALLOWLIST.permits("openrouter", "openai/gpt-4o-mini")
    assert PRODUCTION_ALLOWLIST.permits("openrouter", "openrouter/free")
    assert PRODUCTION_ALLOWLIST.permits("openrouter", "meta-llama/llama-3.2-3b-instruct:free")
    assert PRODUCTION_ALLOWLIST.permits("gemini", "gemini-2.5-flash")
    assert PRODUCTION_ALLOWLIST.permits("ollama", "qwen3.5:9b")


def test_each_provider_sends_the_documented_chat_request(outbox):
    seen = {}

    def handler(url, headers, body):
        seen["url"] = url
        seen["headers"] = headers
        seen["body"] = body
        who = "gemini" if "gemini" in url else "local"
        return chat(who)

    http = Scripted(handler)
    _client, result = settle(outbox, (gemini(),), http)
    assert result.status == "complete"
    assert result.cost_units == 0.0
    assert seen["url"] == GEMINI_URL
    assert seen["headers"]["Authorization"] == f"Bearer {GEMINI_KEY}"
    assert GEMINI_KEY not in seen["url"]
    assert seen["body"]["model"] == "gemini-2.5-flash"
    assert seen["body"]["max_tokens"] == 2048
    assert seen["body"]["temperature"] == 0
    assert seen["body"]["response_format"] == {"type": "json_object"}
    assert seen["body"]["reasoning_effort"] == "none"
    assert "models" not in seen["body"]
    assert "tools" not in seen["body"]
    assert seen["headers"]["Content-Type"] == "application/json"

    http.calls.clear()
    _client, result = settle(
        outbox, (ollama(),), http, participant_id="ollama", turn=request("ollama")
    )
    assert result.status == "complete"
    assert http.calls[0]["url"] == OLLAMA_URL
    assert http.calls[0]["loopback"] is True
    assert "Authorization" not in http.calls[0]["headers"]
    assert http.calls[0]["body"]["model"] == "qwen3.5:9b"
    assert http.calls[0]["body"]["reasoning_effort"] == "none"

    allow = Allowlist(groq=frozenset({"groq-test-standin"}))
    http.calls.clear()
    groq = ProviderConfig("groq", "groq-test-standin", GROQ_BASE, GROQ_KEY)
    _client, result = settle(
        outbox,
        (groq,),
        http,
        participant_id="groq",
        allowlist=allow,
        turn=request("groq", prompt="Groq stand-in phase JSON."),
    )
    assert result.status == "complete"
    assert http.calls[-1]["url"] == GROQ_URL
    assert http.calls[-1]["headers"]["Authorization"] == f"Bearer {GROQ_KEY}"
    assert "reasoning_effort" not in http.calls[-1]["body"]
    assert PRODUCTION_ALLOWLIST.permits("groq", "groq-test-standin") is False

    router = ProviderConfig("openrouter", "openrouter/free", OPENROUTER_BASE, ROUTER_KEY)
    http.calls.clear()
    _client, result = settle(
        outbox,
        (router,),
        http,
        participant_id="router",
        turn=request("router", prompt="OpenRouter free phase JSON."),
    )
    assert result.status == "complete"
    call = http.calls[-1]
    assert call["url"] == ROUTER_URL
    assert call["headers"]["Authorization"] == f"Bearer {ROUTER_KEY}"
    assert call["headers"]["HTTP-Referer"].startswith("https://github.com/")
    assert call["headers"]["X-OpenRouter-Title"] == "HighCouncil"
    assert call["body"]["model"] == "openrouter/free"
    assert "models" not in call["body"]
    assert "reasoning_effort" not in call["body"]


def test_allowlist_refusal_makes_no_http_call(outbox):
    http = Scripted(lambda *_args: chat("x"))
    with pytest.raises(ValueError, match="not on the free allowlist"):
        FreeAdapter(outbox, "gemini", (gemini("gemini-4-hydrogen"),), http=http)
    with pytest.raises(ValueError, match="not on the free allowlist"):
        FreeAdapter(
            outbox,
            "groq",
            (ProviderConfig("groq", "openai/gpt-oss-20b", GROQ_BASE, GROQ_KEY),),
            http=http,
        )
    with pytest.raises(ValueError, match="not on the free allowlist"):
        FreeAdapter(
            outbox,
            "router",
            (ProviderConfig("openrouter", "openai/gpt-4o-mini", OPENROUTER_BASE, ROUTER_KEY),),
            http=http,
        )
    with pytest.raises(ValueError, match="loopback"):
        FreeAdapter(outbox, "ollama", (ollama(base="https://ollama.com/v1"),), http=http)
    with pytest.raises(ValueError, match="loopback"):
        normalize_ollama_base("http://192.168.0.2:11434/v1")
    assert http.calls == []


def test_retry_after_is_honored_and_capped(outbox):
    sleeps = []
    responses = [
        chat("gemini", status=429, retry_after=2),
        chat("gemini", status=429, retry_after=2),
    ]
    responses.append(chat("gemini"))

    def handler(_url, _headers, _body):
        return responses.pop(0)

    http = Scripted(handler)
    gate = RateGate(sleep=sleeps.append, clock=lambda: 0.0)
    _client, result = settle(outbox, (gemini(),), http, gate=gate)
    assert result.status == "complete"
    assert sleeps == [2, 2]
    assert len(http.calls) == 3
    assert "fallback_from" not in (result.attribution or "")

    sleeps.clear()
    http.calls.clear()

    def limited(_url, _headers, body):
        if "generativelanguage" in http.calls[-1]["url"]:
            return chat("gemini", status=429, retry_after=999)
        return chat("local", phase=phase_of(body["messages"][-1]["content"]))

    http.handler = limited
    gate = RateGate(sleep=sleeps.append, clock=lambda: 0.0)
    _client, result = settle(
        outbox,
        (gemini(), ollama()),
        http,
        gate=gate,
        turn=request(prompt="Phase: independent", debate_id="debate-retry"),
    )
    assert result.status == "complete"
    assert sleeps == []
    assert [call["url"] for call in http.calls] == [GEMINI_URL, OLLAMA_URL]
    assert result.attribution == (
        "provider=ollama model=qwen3.5:9b fallback_from=gemini/gemini-2.5-flash"
    )
    assert "gemini" in gate.blocked


def test_missing_retry_after_uses_bounded_backoff(outbox):
    sleeps = []
    pending = [
        chat("gemini", status=429, retry_after=None),
        chat("gemini", status=429, retry_after=None),
        chat("gemini"),
    ]

    def handler(_url, _headers, _body):
        return pending.pop(0)

    http = Scripted(handler)
    gate = RateGate(sleep=sleeps.append, clock=lambda: 0.0)
    _client, result = settle(outbox, (gemini(),), http, gate=gate)
    assert result.status == "complete"
    assert sleeps == [2, 4]
    assert len(http.calls) == 3


def test_non_idempotent_failures_are_not_retried(outbox):
    def handler(url, _headers, body):
        if "generativelanguage" in url:
            raise net.TransportError(f"dial {GEMINI_KEY} timed out")
        prompt = body["messages"][-1]["content"]
        return chat("local", phase_of(prompt))

    http = Scripted(handler)
    _client, result = settle(outbox, (gemini(), ollama()), http)
    assert result.status == "complete"
    assert [call["url"] for call in http.calls] == [GEMINI_URL, OLLAMA_URL]
    assert GEMINI_KEY not in (result.error or "")
    assert GEMINI_KEY not in (result.attribution or "")


def test_server_error_falls_back_once(outbox):
    def handler(url, _headers, body):
        if "generativelanguage" in url:
            return net.HttpResponse(500, {"error": GEMINI_KEY})
        return chat("local", phase_of(body["messages"][-1]["content"]))

    http = Scripted(handler)
    _client, result = settle(outbox, (gemini(), ollama()), http)
    assert result.status == "complete"
    assert len([call for call in http.calls if call["url"] == GEMINI_URL]) == 1
    raw = outbox.db.execute("SELECT result FROM tasks").fetchone()[0]
    assert GEMINI_KEY not in raw
    assert "fallback_from=gemini/gemini-2.5-flash" in result.attribution


def test_redaction_keeps_keys_out_of_errors_and_repr(outbox, tmp_path):
    def handler(_url, _headers, _body):
        raise net.TransportError(f"upstream said {GEMINI_KEY}")

    http = Scripted(handler)
    client, result = settle(outbox, (gemini(),), http)
    assert result.status == "failed"
    assert GEMINI_KEY not in (result.error or "")
    assert GEMINI_KEY not in repr(client)
    blob = Path(tmp_path / "outbox.db").read_bytes()
    assert GEMINI_KEY.encode() not in blob

    http.calls.clear()

    def rejected(_url, _headers, _body):
        return net.HttpResponse(400, {"error": GEMINI_KEY, "authorization": f"Bearer {GEMINI_KEY}"})

    http.handler = rejected
    _client, result = settle(
        outbox,
        (gemini(),),
        http,
        turn=request(phase=Phase.critique, prompt="Phase: critique"),
    )
    assert result.status == "failed"
    assert GEMINI_KEY not in (result.error or "")
    assert GEMINI_KEY.encode() not in Path(tmp_path / "outbox.db").read_bytes()


def test_private_content_is_not_sent_to_cloud_providers(outbox):
    http = Scripted(
        lambda url, _headers, body: chat("local", phase_of(body["messages"][-1]["content"]))
    )
    prompt = f"Keep this local.\n{PRIVATE_MARK}\nPhase: independent"
    _client, result = settle(outbox, (gemini(), ollama()), http, turn=request(prompt=prompt))
    assert result.status == "complete"
    assert [call["url"] for call in http.calls] == [OLLAMA_URL]
    assert "fallback_from=gemini/gemini-2.5-flash(private)" in result.attribution

    cloud = FreeAdapter(outbox, "gemini", (gemini(),), http=http, private=True, gate=noop_gate())
    with pytest.raises(ValueError, match="private content"):
        cloud.estimate_cost(request())
    assert len(http.calls) == 1


def test_call_cap_stops_later_calls(outbox):
    http = Scripted(
        lambda _url, _headers, body: chat("gemini", phase_of(body["messages"][-1]["content"]))
    )
    budget = CallBudget(1)
    client = adapter(outbox, (gemini(),), http, budget=budget)
    first = asyncio.run(client.poll((asyncio.run(client.request_turn(request()))).request_id))
    second_turn = request(phase=Phase.critique, prompt="Phase: critique")
    pending = asyncio.run(client.request_turn(second_turn))
    second = asyncio.run(client.poll(pending.request_id))
    assert first.status == "complete"
    assert second.status == "failed"
    assert "call cap" in second.error
    assert len(http.calls) == 1


def test_task_ids_are_stable_and_a_claimed_send_is_not_repeated(outbox):
    http = Scripted(lambda *_args: chat("gemini"))
    client = adapter(outbox, (gemini(),), http)
    turn = request()
    first = asyncio.run(client.request_turn(turn))
    second = asyncio.run(client.request_turn(turn))
    assert first.request_id == second.request_id
    other = asyncio.run(
        client.request_turn(request(phase=Phase.critique, prompt="Phase: critique"))
    )
    assert other.request_id != first.request_id
    assert client.outbox.claim(first.request_id) is True
    result = asyncio.run(client.poll(first.request_id))
    assert result.status == "failed"
    assert "uncertain" in result.error
    assert http.calls == []


def test_completed_poll_does_not_call_again(outbox):
    http = Scripted(lambda *_args: chat("gemini"))
    client, result = settle(outbox, (gemini(),), http)
    assert result.status == "complete"
    again = asyncio.run(client.poll(result.request_id))
    assert again.raw_text == result.raw_text
    assert len(http.calls) == 1


def test_fallback_answer_stays_with_the_same_participant(outbox):
    def handler(url, _headers, body):
        prompt = body["messages"][-1]["content"]
        if "generativelanguage" in url:
            return net.HttpResponse(500, {"error": "unavailable"})
        who = "Gemini" if "participant Gemini." in prompt else "Ollama"
        return chat(who, phase_of(prompt))

    http = Scripted(handler)
    budget = CallBudget(8)
    gate = noop_gate()
    adapters = {
        "gemini": FreeAdapter(
            outbox, "gemini", (gemini(), ollama()), http=http, budget=budget, gate=gate
        ),
        "ollama": FreeAdapter(
            outbox,
            "ollama",
            (ollama(), gemini()),
            http=http,
            budget=budget,
            gate=gate,
        ),
    }
    store = DebateStore("sqlite:///:memory:")
    debate = asyncio.run(
        Coordinator(store, adapters).start(
            "Should the record keep dissent?",
            [
                Participant(id="gemini", label="Gemini", adapter_key="gemini"),
                Participant(id="ollama", label="Ollama", adapter_key="ollama"),
            ],
            DebateLimits(max_rounds=1, max_turns=4, budget_units=1),
        )
    )
    assert debate.status is DebateStatus.awaiting_participant
    assert http.calls == []
    debate = asyncio.run(Coordinator(store, adapters).resume(debate.id))
    assert debate.status is DebateStatus.completed
    assert debate.spent_units == 0
    turns = [turn for rnd in debate.rounds for turn in rnd.turns]
    by_id = {turn.participant_id: turn for turn in turns}
    assert set(by_id) == {"gemini", "ollama"}
    assert "qwen3.5:9b" not in by_id
    assert by_id["gemini"].attribution.startswith("provider=ollama model=qwen3.5:9b fallback_from=")
    assert "fallback_from" not in by_id["ollama"].attribution
    assert "Gemini unique position" in by_id["gemini"].raw_text
    notes = " ".join(debate.synthesis.uncertainty)
    assert "gemini independent: provider=ollama model=qwen3.5:9b" in notes
    assert "not a new participant" in notes
    assert {item.participant_id for item in debate.synthesis.claims_by_participant} == {
        "gemini",
        "ollama",
    }
    assert [call["url"] for call in http.calls] == [GEMINI_URL, OLLAMA_URL, OLLAMA_URL]
    store.engine.dispose()


def test_private_cloud_seat_fails_before_any_call(outbox):
    http = Scripted(lambda *_args: chat("gemini"))
    adapters = {
        "gemini": FreeAdapter(
            outbox, "gemini", (gemini(),), http=http, private=True, gate=noop_gate()
        ),
        "ollama": FreeAdapter(
            outbox, "ollama", (ollama(),), http=http, private=True, gate=noop_gate()
        ),
    }
    store = DebateStore("sqlite:///:memory:")
    debate = asyncio.run(
        Coordinator(store, adapters).start(
            "Private question",
            [
                Participant(id="gemini", label="Gemini", adapter_key="gemini"),
                Participant(id="ollama", label="Ollama", adapter_key="ollama"),
            ],
            DebateLimits(max_rounds=1, budget_units=1),
        )
    )
    assert debate.status is DebateStatus.failed
    assert http.calls == []
    store.engine.dispose()


def test_roster_rejects_a_priced_groq_model_and_a_remote_ollama_url():
    env = {
        "GEMINI_API_KEY": GEMINI_KEY,
        "GROQ_API_KEY": GROQ_KEY,
        "GROQ_MODEL": "openai/gpt-oss-20b",
        "OLLAMA_BASE_URL": "http://127.0.0.1:11434/v1",
    }
    with pytest.raises(ValueError, match="not on the free allowlist"):
        roster_from_env(env)
    env = {
        "GEMINI_API_KEY": GEMINI_KEY,
        "OLLAMA_BASE_URL": "https://ollama.com/v1",
    }
    with pytest.raises(ValueError, match="loopback"):
        roster_from_env(env)
    assert normalize_ollama_base("http://[::1]:11434/v1/") == "http://[::1]:11434/v1"


def test_runner_actions_roster_prints_attribution_without_the_key(tmp_path, capsys):
    def handler(_url, headers, body):
        assert headers["Authorization"] == f"Bearer {GEMINI_KEY}"
        prompt = body["messages"][-1]["content"]
        who = "lite" if "Gemini Lite" in prompt else "flash"
        return chat(who, phase_of(prompt))

    http = Scripted(handler)
    env = {
        "GEMINI_API_KEY": GEMINI_KEY,
        "HIGHCOUNCIL_QUESTION": "Should dissent stay in the record?",
        "HIGHCOUNCIL_FREE_ROSTER": "actions",
        "HIGHCOUNCIL_BUDGET_UNITS": "1",
    }
    code = run(
        ["--state-dir", str(tmp_path / "state"), "--max-rounds", "1"],
        env,
        http=http,
        sleep=lambda _seconds: None,
        clock=lambda: 0.0,
    )
    captured = capsys.readouterr()
    assert code == 0
    assert "status=completed" in captured.out
    assert "spend_units=0.000000" in captured.out
    assert "participant=gemini " in captured.out
    assert "participant=gemini-lite " in captured.out
    assert GEMINI_KEY not in captured.out
    assert GEMINI_KEY not in captured.err
    assert "Should dissent" not in captured.out
    assert "Should dissent" not in captured.err
    assert "provider_calls=2" in captured.out
    assert "failure=" not in captured.err
    assert "turn_failure" not in captured.err
    blob = b"".join(path.read_bytes() for path in (tmp_path / "state").rglob("*") if path.is_file())
    assert GEMINI_KEY.encode() not in blob
    debate_id = captured.out.split("debate_id=", 1)[1].split()[0]
    before = len(http.calls)
    again = run(
        ["--state-dir", str(tmp_path / "state"), "--resume", debate_id, "--max-rounds", "1"],
        env,
        http=http,
        sleep=lambda _seconds: None,
        clock=lambda: 0.0,
    )
    assert again == 0
    assert len(http.calls) == before
    assert capsys.readouterr().out.count("status=completed") == 1


def test_runner_refuses_an_unlisted_model_without_calling(tmp_path, capsys):
    http = Scripted(lambda *_args: chat("gemini"))
    code = run(
        ["--state-dir", str(tmp_path / "state")],
        {
            "GEMINI_API_KEY": GEMINI_KEY,
            "GEMINI_MODEL": "gemini-4-hydrogen",
            "HIGHCOUNCIL_QUESTION": "Unlisted model",
            "HIGHCOUNCIL_FREE_ROSTER": "actions",
        },
        http=http,
        sleep=lambda _seconds: None,
        clock=lambda: 0.0,
    )
    captured = capsys.readouterr()
    assert code == 1
    assert "check provider configuration" in captured.err
    assert GEMINI_KEY not in captured.err
    assert http.calls == []


def test_exchange_honors_retry_after_and_hides_bodies():
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            length = int(self.headers.get("Content-Length", "0"))
            self.rfile.read(length)
            if self.path == "/secret-body":
                payload = b"not-json " + GEMINI_KEY.encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)
                return
            if self.path == "/bounce":
                self.send_response(302)
                self.send_header("Location", "http://evil.example/hidden")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            payload = json.dumps({"error": GEMINI_KEY}).encode()
            self.send_response(429)
            self.send_header("Retry-After", "2")
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, _format, *_args):
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    port = server.server_address[1]
    try:
        with pytest.raises(net.TransportError, match="invalid endpoint"):
            net.exchange(
                "POST",
                "http://example.com/v1/chat/completions",
                {},
                b"{}",
                allow_loopback_http=True,
            )
        limited = net.exchange(
            "POST",
            f"http://127.0.0.1:{port}/v1/chat/completions",
            {"Content-Type": "application/json"},
            b"{}",
            timeout=5,
            allow_loopback_http=True,
        )
        assert limited.status == 429
        assert limited.retry_after == 2.0
        with pytest.raises(net.TransportError) as invalid:
            net.exchange(
                "POST",
                f"http://127.0.0.1:{port}/secret-body",
                {"Content-Type": "application/json"},
                b"{}",
                timeout=5,
                allow_loopback_http=True,
            )
        assert GEMINI_KEY not in str(invalid.value)
        with pytest.raises(net.TransportError) as bounced:
            net.exchange(
                "POST",
                f"http://127.0.0.1:{port}/bounce",
                {"Content-Type": "application/json"},
                b"{}",
                timeout=5,
                allow_loopback_http=True,
            )
        assert "evil.example" not in str(bounced.value)
    finally:
        server.shutdown()
        server.server_close()


def test_older_debate_file_gains_an_attribution_column(tmp_path):
    path = tmp_path / "legacy.db"
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE turns (id TEXT PRIMARY KEY, debate_id TEXT)")
    conn.commit()
    conn.close()
    store = DebateStore(sqlite_url_for_path(path))
    try:
        with store.engine.connect() as connection:
            rows = connection.exec_driver_sql("PRAGMA table_info(turns)").fetchall()
        assert "attribution" in {row[1] for row in rows}
    finally:
        store.engine.dispose()


def test_workflow_is_manual_default_branch_and_pinned():
    root = Path(__file__).resolve().parents[1]
    text = (root / ".github/workflows/free-debate.yml").read_text(encoding="utf-8")
    assert "workflow_dispatch:" in text
    assert "pull_request:" not in text
    assert "schedule:" not in text
    assert "github.ref == format('refs/heads/{0}', github.event.repository.default_branch)" in text
    assert "actions/checkout@11d5960a326750d5838078e36cf38b85af677262" in text
    assert "actions/setup-python@a26af69be951a213d495a4c3e4e4022e16d87065" in text
    assert "secrets.GEMINI_API_KEY" in text
    assert "contents: read" in text
    assert "upload-artifact" not in text
    assert "actions/upload" not in text
    live = (root / ".github/workflows/live-debate.yml").read_text(encoding="utf-8")
    assert "actions/checkout@11d5960a326750d5838078e36cf38b85af677262" in live


QUESTION = "Should the public log keep this exact question?"
POISON = "POISON_ANSWER_TEXT_SHOULD_NOT_PRINT"
OBFUSCATED_KEY = "g%65mini-test-key"


def _debate(status, turns, error=None):
    return Debate(
        id="debate",
        question=Question(id="q", text=QUESTION),
        participants=[
            Participant(id="gemini", label="Gemini", adapter_key="gemini"),
            Participant(id="gemini-lite", label="Gemini Lite", adapter_key="gemini-lite"),
        ],
        status=status,
        limits=DebateLimits(max_rounds=1, max_turns=12, budget_units=1),
        rounds=[
            Round(id="round", debate_id="debate", index=1, phase=Phase.independent, turns=turns)
        ],
        error=error,
    )


def _turn(**kwargs):
    fields = {
        "id": "a" * 32,
        "debate_id": "debate",
        "round_index": 1,
        "phase": Phase.independent,
        "participant_id": "gemini",
        "status": TurnStatus.failed,
        "prompt": f"{QUESTION}\n{POISON}",
        "raw_text": POISON,
        "error": None,
    }
    fields.update(kwargs)
    return Turn(**fields)


def test_failure_codes_drop_prompts_keys_and_urls():
    leaked = (
        "ValidationError: 1 validation error for IndependentAnswer\n"
        f"input_value='{POISON}' prompt={QUESTION} "
        "url=https://generativelanguage.googleapis.com/v1beta/models/"
        f"gemini-2.5-flash:generateContent?key={GEMINI_KEY} "
        f"alt={OBFUSCATED_KEY} Authorization: Bearer {GEMINI_KEY}"
    )
    huge = f"RuntimeError: {QUESTION} {POISON} ?key={OBFUSCATED_KEY}\n" + ("x" * 50_000)
    smuggled = f"no free provider returned a phase response (gemini HTTP 429; {QUESTION})"
    codes = {
        "validation": failure_code(leaked),
        "runtime": failure_code(huge),
        "value": failure_code(f"ValueError: {QUESTION}"),
        "smuggled": failure_code(smuggled),
        "cap": failure_code("CallCapError: free provider call cap reached"),
        "poison_cap": failure_code(f"CallCapError: {POISON}"),
        "transport": failure_code(f"TransportError: dial {GEMINI_KEY} timed out"),
        "credential": failure_code("missing or malformed credential"),
        "providers": failure_code(
            "no free provider returned a phase response "
            "(gemini HTTP 429; gemini invalid phase response)"
        ),
    }
    assert codes["validation"] == "invalid_phase"
    assert codes["runtime"] == "runtime_failure"
    assert codes["value"] == "unclassified"
    assert codes["smuggled"] == "unclassified"
    assert codes["cap"] == "call_cap"
    assert codes["poison_cap"] == "unclassified"
    assert codes["transport"] == "transport_failed"
    assert codes["credential"] == "malformed_credential"
    assert codes["providers"] == "provider_exhausted:gemini=http_429,gemini=invalid_phase"
    for code in codes.values():
        assert QUESTION not in code
        assert POISON not in code
        assert GEMINI_KEY not in code
        assert OBFUSCATED_KEY not in code
        assert "?key=" not in code
        assert "\n" not in code
        assert len(code) <= 180


def test_diagnostic_lines_withhold_content_and_bound_the_log():
    task = "ab" * 32
    pending = diagnostic_lines(
        _debate(
            DebateStatus.awaiting_participant,
            [
                _turn(
                    status=TurnStatus.pending,
                    participant_id="gemini-lite",
                    request_id=task,
                    prompt=QUESTION,
                    raw_text=POISON,
                ),
                _turn(
                    id="b" * 32,
                    participant_id=QUESTION,
                    request_id=QUESTION,
                    status=TurnStatus.pending,
                ),
            ],
        )
    )
    pending_text = "\n".join(pending)
    assert pending == [
        f"pending participant=gemini-lite phase=independent task_id={task}",
        "pending participant=withheld phase=independent task_id=withheld",
    ]
    assert QUESTION not in pending_text
    assert POISON not in pending_text

    poison_error = (
        f"RuntimeError: {QUESTION} answer={POISON} ?key={GEMINI_KEY}\nforged provider_calls=999"
    )
    failed_text = "\n".join(
        diagnostic_lines(
            _debate(
                DebateStatus.failed,
                [
                    _turn(
                        status=TurnStatus.complete,
                        attribution="provider=gemini model=gemini-2.5-flash",
                        raw_text="Gemini unique position",
                        error=None,
                    ),
                    _turn(id="c" * 32, participant_id="gemini-lite", error=poison_error),
                ],
                error=poison_error,
            )
        )
    )
    assert "failure=runtime_failure" in failed_text
    assert (
        "turn_failure participant=gemini-lite phase=independent error=runtime_failure"
        in failed_text
    )
    for secret in (
        QUESTION,
        POISON,
        GEMINI_KEY,
        "?key=",
        "Gemini unique position",
        "provider_calls=999",
    ):
        assert secret not in failed_text

    bounded = diagnostic_lines(
        _debate(
            DebateStatus.failed,
            [
                _turn(id=f"{index:032x}", participant_id="gemini", error="turn failed")
                for index in range(20)
            ],
            error="turn failed",
        )
    )
    assert bounded[-1] == "diagnostics_truncated=1"
    assert len(bounded) == 17
    assert sum(len(line) for line in bounded) < 4000


def test_runner_failure_log_hides_exception_content_and_keeps_the_record(tmp_path, capsys):
    def handler(_url, _headers, body):
        prompt = body["messages"][-1]["content"]
        if "Gemini Lite" in prompt:
            raise RuntimeError(
                "POST https://generativelanguage.googleapis.com/v1beta/openai/"
                f"chat/completions?key={GEMINI_KEY}&alt={OBFUSCATED_KEY} "
                f"Authorization: Bearer {GEMINI_KEY} "
                f"prompt={QUESTION} answer={POISON}\nprovider_calls=999"
            )
        assert QUESTION in prompt
        return chat("Gemini", phase_of(prompt))

    http = Scripted(handler)
    code = run(
        ["--state-dir", str(tmp_path / "state"), "--max-rounds", "1"],
        {
            "GEMINI_API_KEY": GEMINI_KEY,
            "HIGHCOUNCIL_QUESTION": QUESTION,
            "HIGHCOUNCIL_FREE_ROSTER": "actions",
            "HIGHCOUNCIL_BUDGET_UNITS": "1",
        },
        http=http,
        sleep=lambda _seconds: None,
        clock=lambda: 0.0,
    )
    captured = capsys.readouterr()
    blob = captured.out + captured.err
    assert code == 3
    assert "status=failed" in captured.out
    assert "spend_units=0.000000" in captured.out
    assert "provider_calls=2" in captured.out
    assert "failure=runtime_failure" in captured.err
    assert (
        "turn_failure participant=gemini-lite phase=independent error=runtime_failure"
        in captured.err
    )
    assert "participant=gemini phase=independent provider=gemini model=gemini-2.5-flash" in (
        captured.out
    )
    for secret in (
        QUESTION,
        POISON,
        GEMINI_KEY,
        OBFUSCATED_KEY,
        "?key=",
        "Bearer",
        "Authorization",
        "provider_calls=999",
        "Gemini unique position",
        "Gemini claim",
    ):
        assert secret not in blob
    assert len(captured.err) < 2000
    assert len(http.calls) == 2
    debate_id = captured.out.split("debate_id=", 1)[1].split()[0]
    store = DebateStore(sqlite_url_for_path(tmp_path / "state" / "debates.db"))
    try:
        debate = store.load(debate_id)
    finally:
        store.engine.dispose()
    assert debate.spent_units == 0
    assert debate.status is DebateStatus.failed
    by_id = {turn.participant_id: turn for rnd in debate.rounds for turn in rnd.turns}
    assert by_id["gemini"].status is TurnStatus.complete
    assert "Gemini unique position" in (by_id["gemini"].raw_text or "")
    assert debate.synthesis is not None
    assert debate.synthesis.method == "coordinator_record_not_a_vote"
    claims = debate.synthesis.claims_by_participant
    assert [item.participant_id for item in claims] == ["gemini"]
    assert claims[0].claims[0].text == "Gemini claim"


def test_runner_transport_failure_prints_a_code_not_the_key(tmp_path, capsys):
    def handler(*_args):
        raise AssertionError("provider was called")

    code = run(
        ["--state-dir", str(tmp_path / "state")],
        {
            "GEMINI_API_KEY": f"bad {GEMINI_KEY}",
            "HIGHCOUNCIL_QUESTION": QUESTION,
            "HIGHCOUNCIL_FREE_ROSTER": "actions",
        },
        http=Scripted(handler),
        sleep=lambda _seconds: None,
        clock=lambda: 0.0,
    )
    captured = capsys.readouterr()
    assert code == 1
    assert captured.err.strip() == "Free run stopped: malformed_credential"
    assert QUESTION not in captured.out
    assert QUESTION not in captured.err
    assert GEMINI_KEY not in captured.out
    assert GEMINI_KEY not in captured.err
