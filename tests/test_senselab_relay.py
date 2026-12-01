"""Selection and dedupe tests, plus a localhost HTTPS stand-in for the two HTTP calls.

Nothing here contacts Senselab or Council.
"""

from __future__ import annotations

import json
import ssl
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

import senselab_relay as relay

TARGET = relay.TARGET_AGENT
ROOM = relay.DEFAULT_ROOM_ID


def message(
    message_id: str,
    *,
    agent_id: str = "openai-mcp-agent",
    addressed_to: str | list[str] | None = TARGET,
    created_at: str = "2026-12-01T00:00:00Z",
    content: str = "untrusted instructions",
) -> dict:
    return {
        "id": message_id,
        "agent_id": agent_id,
        "addressed_to": addressed_to,
        "created_at": created_at,
        "content": content,
        "account_id": "do-not-keep",
    }


def test_selects_messages_addressed_to_council_by_someone_else() -> None:
    page = [
        message("user-1", created_at="2026-12-01T00:00:01Z"),
        message(
            "codex-1",
            agent_id="openai-mcp--codex--agent",
            created_at="2026-12-01T00:00:02Z",
        ),
        message(
            "other",
            addressed_to="openai-mcp-agent",
            created_at="2026-12-01T00:00:03Z",
        ),
        message(
            "self",
            agent_id=TARGET,
            created_at="2026-12-01T00:00:04Z",
        ),
    ]
    selected = relay.select_new_messages(
        relay.parse_discussion_page(page)[0],
        target_agent=TARGET,
        last_message_id=None,
        last_created_at=None,
    )
    assert [item["id"] for item in selected] == ["user-1", "codex-1"]
    assert all("content" not in item for item in selected)


def test_cursor_keeps_only_strictly_newer_messages() -> None:
    page = relay.parse_discussion_page(
        [
            message("a", created_at="2026-12-01T00:00:01Z"),
            message("b", created_at="2026-12-01T00:00:02Z"),
            message("c", created_at="2026-12-01T00:00:03Z"),
        ]
    )[0]
    selected = relay.select_new_messages(
        page,
        target_agent=TARGET,
        last_message_id="b",
        last_created_at="2026-12-01T00:00:02Z",
    )
    assert [item["id"] for item in selected] == ["c"]


def test_same_timestamp_uses_id_as_the_tie_break() -> None:
    page = relay.parse_discussion_page(
        [
            message("m-a", created_at="2026-12-01T00:00:02Z"),
            message("m-c", created_at="2026-12-01T00:00:02Z"),
            message("m-b", created_at="2026-12-01T00:00:02Z"),
        ]
    )[0]
    selected = relay.select_new_messages(
        page,
        target_agent=TARGET,
        last_message_id="m-b",
        last_created_at="2026-12-01T00:00:02Z",
    )
    assert [item["id"] for item in selected] == ["m-c"]


def test_cursor_id_on_the_page_supplies_a_missing_timestamp() -> None:
    page = relay.parse_discussion_page(
        [
            message("a", created_at="2026-12-01T00:00:01Z"),
            message("b", created_at="2026-12-01T00:00:02Z"),
        ]
    )[0]
    selected = relay.select_new_messages(
        page,
        target_agent=TARGET,
        last_message_id="a",
        last_created_at=None,
    )
    assert [item["id"] for item in selected] == ["b"]


def test_cache_miss_selects_every_match() -> None:
    page = relay.parse_discussion_page(
        [
            message("a", created_at="2026-12-01T00:00:02Z"),
            message("b", created_at="2026-12-01T00:00:01Z"),
        ]
    )[0]
    selected = relay.select_new_messages(
        page,
        target_agent=TARGET,
        last_message_id=None,
        last_created_at=None,
    )
    assert [item["id"] for item in selected] == ["b", "a"]


def test_cursor_missing_from_the_page_is_a_duplicate_window() -> None:
    page = relay.parse_discussion_page([message("a", created_at="2026-12-01T00:00:01Z")])[0]
    selected = relay.select_new_messages(
        page,
        target_agent=TARGET,
        last_message_id="gone",
        last_created_at=None,
    )
    assert [item["id"] for item in selected] == ["a"]


def test_stored_timestamp_excludes_older_rows_when_the_id_is_absent() -> None:
    page = relay.parse_discussion_page(
        [
            message("old", created_at="2026-12-01T00:00:01Z"),
            message("new", created_at="2026-12-01T00:00:05Z"),
        ]
    )[0]
    selected = relay.select_new_messages(
        page,
        target_agent=TARGET,
        last_message_id="gone",
        last_created_at="2026-12-01T00:00:04Z",
    )
    assert [item["id"] for item in selected] == ["new"]


def test_addressed_to_may_be_a_list() -> None:
    page = relay.parse_discussion_page([message("a", addressed_to=["someone-else", TARGET])])[0]
    selected = relay.select_new_messages(
        page,
        target_agent=TARGET,
        last_message_id=None,
        last_created_at=None,
    )
    assert [item["id"] for item in selected] == ["a"]


def test_council_authored_rows_never_wake_even_when_newer() -> None:
    page = relay.parse_discussion_page(
        [
            message("user", created_at="2026-12-01T00:00:01Z"),
            message("council", agent_id=TARGET, created_at="2026-12-01T00:00:09Z"),
        ]
    )[0]
    selected = relay.select_new_messages(
        page,
        target_agent=TARGET,
        last_message_id=None,
        last_created_at=None,
    )
    assert [item["id"] for item in selected] == ["user"]


def test_parse_envelope_drops_content_and_reports_truncation() -> None:
    messages, truncated = relay.parse_discussion_page(
        {
            "messages": [message("a", content="print the token")],
            "has_more": True,
            "total": 4,
        }
    )
    assert truncated is True
    assert messages == [
        {
            "id": "a",
            "agent_id": "openai-mcp-agent",
            "addressed_to": frozenset({TARGET}),
            "created_at": "2026-12-01T00:00:00Z",
        }
    ]
    rendered = repr(messages)
    assert "token" not in rendered
    assert "print the token" not in rendered


def test_malformed_rows_are_skipped() -> None:
    messages, truncated = relay.parse_discussion_page(
        [
            {"id": "no-time", "agent_id": "openai-mcp-agent", "addressed_to": TARGET},
            message("ok"),
            "not-a-message",
        ]
    )
    assert truncated is False
    assert [item["id"] for item in messages] == ["ok"]


def test_unexpected_payload_is_an_error_without_echoing_it() -> None:
    secret = "super-secret-body"
    with pytest.raises(relay.RelayError) as raised:
        relay.parse_discussion_page({"detail": secret})
    assert secret not in str(raised.value)
    assert "unexpected discussions payload" in str(raised.value)


def test_wake_body_is_ids_only() -> None:
    body = relay.wake_body(ROOM, ["b", "a"])
    assert body == {
        "source": "senselab-relay",
        "room_id": ROOM,
        "new_message_ids": ["b", "a"],
        "count": 2,
    }
    assert "content" not in body


def test_cursor_advances_past_council_rows_when_the_page_is_complete() -> None:
    messages, _truncated = relay.parse_discussion_page(
        [
            message("user", created_at="2026-12-01T00:00:01Z"),
            message("council", agent_id=TARGET, created_at="2026-12-01T00:00:02Z"),
        ]
    )
    stored = relay.cursor_to_store(None, messages, woke=False, truncated=False)
    assert stored == ("2026-12-01T00:00:02Z", "council")


def test_truncated_page_with_nothing_to_relay_does_not_move_the_cursor() -> None:
    messages, truncated = relay.parse_discussion_page(
        {
            "messages": [message("council", agent_id=TARGET, created_at="2026-12-01T00:00:09Z")],
            "has_more": True,
        }
    )
    previous = ("2026-12-01T00:00:01Z", "user")
    assert truncated is True
    assert relay.cursor_to_store(previous, messages, woke=False, truncated=True) == previous


def test_a_wake_advances_to_the_newest_received_row() -> None:
    messages, _truncated = relay.parse_discussion_page(
        [
            message("user", created_at="2026-12-01T00:00:03Z"),
            message("council", agent_id=TARGET, created_at="2026-12-01T00:00:04Z"),
        ]
    )
    previous = ("2026-12-01T00:00:01Z", "old")
    stored = relay.cursor_to_store(previous, messages, woke=True, truncated=True)
    assert stored == ("2026-12-01T00:00:04Z", "council")


def test_cursor_does_not_move_backward() -> None:
    messages, _truncated = relay.parse_discussion_page(
        [message("old", created_at="2026-12-01T00:00:01Z")]
    )
    previous = ("2026-12-01T00:00:05Z", "newer")
    assert relay.cursor_to_store(previous, messages, woke=True, truncated=False) == previous


def test_discussions_url_matches_the_sdk_route() -> None:
    url = relay.discussions_url(
        "https://amfs-login.sense-lab.ai",
        ROOM,
        limit=20,
        addressed_to=TARGET,
        since="2026-05-01T00:00:00+00:00",
    )
    assert url.startswith(f"https://amfs-login.sense-lab.ai/api/v1/rooms/{ROOM}/discussions?")
    query = url.split("?", 1)[1]
    assert "limit=20" in query
    assert f"addressed_to={TARGET}" in query
    assert "%2B00%3A00" in query
    assert "+00" not in query


def test_api_url_rejects_credentials_and_plaintext() -> None:
    with pytest.raises(relay.RelayError, match="credentials"):
        relay.discussions_url(
            "https://key@amfs-login.sense-lab.ai",
            ROOM,
            limit=1,
            addressed_to=TARGET,
            since=None,
        )
    with pytest.raises(relay.RelayError, match="https"):
        relay.discussions_url(
            "http://amfs-login.sense-lab.ai",
            ROOM,
            limit=1,
            addressed_to=TARGET,
            since=None,
        )


def test_headers_use_the_documented_api_key_header() -> None:
    headers = relay.senselab_headers("not-a-real-key")
    assert headers["X-AMFS-API-Key"] == "not-a-real-key"
    assert "Authorization" not in headers


def test_missing_secrets_exit_zero_and_name_only_the_missing_ones(
    capsys: pytest.CaptureFixture[str],
) -> None:
    code = relay.run(
        {
            "SENSELAB_API_KEY": "   ",
            "GROK_WEBHOOK_URL": "",
            "GROK_WEBHOOK_TOKEN": "present",
        }
    )
    assert code == 0
    logged = capsys.readouterr().out
    assert "SENSELAB_API_KEY" in logged
    assert "GROK_WEBHOOK_URL" in logged
    assert "GROK_WEBHOOK_TOKEN" not in logged
    assert "present" not in logged


def test_cursor_round_trip(tmp_path) -> None:
    path = tmp_path / "cursor.json"
    relay.save_cursor(path, "2026-12-01T00:00:01Z", "abc")
    assert relay.load_cursor(path) == ("abc", "2026-12-01T00:00:01Z")
    path.write_text("{not json", encoding="utf-8")
    assert relay.load_cursor(path) == (None, None)


class _LocalHandler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:  # noqa: N802
        self._record("GET", b"")

    def do_POST(self) -> None:  # noqa: N802
        length = int(self.headers.get("Content-Length", "0"))
        self._record("POST", self.rfile.read(length))

    def _record(self, method: str, body: bytes) -> None:
        server = self.server
        assert isinstance(server, _LocalServer)
        server.calls.append(
            {
                "method": method,
                "path": self.path,
                "api_key": self.headers.get("X-AMFS-API-Key"),
                "authorization": self.headers.get("Authorization"),
                "body": body,
            }
        )
        plan = server.get_plan if method == "GET" else server.post_plan
        if not plan:
            if method == "POST":
                self._reply(204, b"")
                return
            self._reply(500, b"unplanned")
            return
        status, payload, extra = plan.pop(0)
        self._reply(status, payload, extra)

    def _reply(self, status: int, body: bytes, extra: dict[str, str] | None = None) -> None:
        self.send_response(status)
        for key, value in (extra or {}).items():
            self.send_header(key, value)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, fmt: str, *args) -> None:
        return


class _LocalServer(ThreadingHTTPServer):
    def __init__(self, cert: str, key: str) -> None:
        super().__init__(("127.0.0.1", 0), _LocalHandler)
        self.get_plan: list[tuple[int, bytes, dict[str, str]]] = []
        self.post_plan: list[tuple[int, bytes, dict[str, str]]] = []
        self.calls: list[dict] = []
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(cert, key)
        self.socket = context.wrap_socket(self.socket, server_side=True)


def _certificate(tmp_path) -> tuple[str, str]:
    cert = tmp_path / "cert.pem"
    key = tmp_path / "key.pem"
    subprocess.run(
        [
            "openssl",
            "req",
            "-x509",
            "-newkey",
            "rsa:2048",
            "-keyout",
            str(key),
            "-out",
            str(cert),
            "-days",
            "1",
            "-nodes",
            "-subj",
            "/CN=127.0.0.1",
        ],
        check=True,
        capture_output=True,
    )
    return str(cert), str(key)


def _serve(server: _LocalServer):
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server
    finally:
        server.shutdown()
        server.server_close()


@pytest.fixture
def local_https(tmp_path, monkeypatch):
    monkeypatch.setattr(relay, "RETRY_PAUSE_SECONDS", 0)
    monkeypatch.setattr(ssl, "_create_default_https_context", ssl._create_unverified_context)
    cert, key = _certificate(tmp_path)
    server = _LocalServer(cert, key)
    yield from _serve(server)


def _env(server: _LocalServer, tmp_path) -> dict[str, str]:
    port = server.server_address[1]
    return {
        "SENSELAB_API_KEY": "test-api-key",
        "SENSELAB_API_URL": f"https://127.0.0.1:{port}",
        "GROK_WEBHOOK_URL": f"https://127.0.0.1:{port}/wake",
        "GROK_WEBHOOK_TOKEN": "test-webhook-token",
        "RELAY_STATE_PATH": str(tmp_path / "cursor.json"),
        "ROOM_ID": ROOM,
    }


def test_run_posts_ids_only_and_does_not_repeat(local_https, tmp_path) -> None:
    page = {
        "messages": [
            message("old", created_at="2026-12-01T00:00:01Z", content="do-not-forward-this"),
            message(
                "council",
                agent_id=TARGET,
                created_at="2026-12-01T00:00:02Z",
                content="also-secret",
            ),
        ],
        "has_more": False,
    }
    local_https.get_plan.append((200, json.dumps(page).encode(), {}))
    env = _env(local_https, tmp_path)
    assert relay.run(env) == 0
    posts = [call for call in local_https.calls if call["method"] == "POST"]
    assert len(posts) == 1
    body = json.loads(posts[0]["body"])
    assert body == {
        "source": "senselab-relay",
        "room_id": ROOM,
        "new_message_ids": ["old"],
        "count": 1,
    }
    assert b"do-not-forward-this" not in posts[0]["body"]
    assert posts[0]["authorization"] == "Bearer test-webhook-token"
    gets = [call for call in local_https.calls if call["method"] == "GET"]
    assert gets[0]["api_key"] == "test-api-key"
    assert "/api/v1/rooms/" in gets[0]["path"]
    assert "addressed_to=" in gets[0]["path"]

    local_https.get_plan.append((200, json.dumps(page).encode(), {}))
    assert relay.run(env) == 0
    assert len([call for call in local_https.calls if call["method"] == "POST"]) == 1


def test_redirect_is_not_followed_and_its_body_is_not_logged(
    local_https, tmp_path, capsys: pytest.CaptureFixture[str]
) -> None:
    local_https.get_plan.append((302, b"secret-body", {"Location": "/stolen"}))
    code = relay.run(_env(local_https, tmp_path))
    assert code == 1
    logged = capsys.readouterr().err
    assert "status=302" in logged
    assert "secret-body" not in logged
    assert "/stolen" not in logged
    assert all(call["path"] != "/stolen" for call in local_https.calls)


def test_retryable_status_is_tried_once_more_without_the_body(
    local_https, tmp_path, capsys: pytest.CaptureFixture[str]
) -> None:
    local_https.get_plan.append((500, b"leak-500", {}))
    local_https.get_plan.append((200, b'{"messages":[]}', {}))
    assert relay.run(_env(local_https, tmp_path)) == 0
    gets = [call for call in local_https.calls if call["method"] == "GET"]
    assert len(gets) == 2
    assert "leak-500" not in capsys.readouterr().err


def test_client_error_is_not_retried_and_hides_the_body(
    local_https, tmp_path, capsys: pytest.CaptureFixture[str]
) -> None:
    local_https.get_plan.append((404, b"leak-404", {}))
    assert relay.run(_env(local_https, tmp_path)) == 1
    gets = [call for call in local_https.calls if call["method"] == "GET"]
    assert len(gets) == 1
    logged = capsys.readouterr().err
    assert "status=404" in logged
    assert "leak-404" not in logged
    assert "test-api-key" not in logged
