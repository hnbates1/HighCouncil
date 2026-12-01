#!/usr/bin/env python3
"""Poll a Senselab room and wake Council when someone addresses it.

The read is the HTTP call implemented by ``AgentMemory.room_discussions``:

    GET /api/v1/rooms/{room_id}/discussions?limit=&since=&addressed_to=
    X-AMFS-API-Key: <key>

That method is documented at https://docs.sense-lab.ai/amfs/guides/python.
The header and the default base URL (https://amfs-login.sense-lab.ai) are
documented at https://docs.sense-lab.ai/amfs/guides/http-server.
The path and query are the ones the official SDK sends, covered by
``tests/unit/test_sdk_rooms.py`` in github.com/raia-live/amfs. The public
REST catalog (https://docs.sense-lab.ai/amfs/reference/api) does not list
room routes. The hosted MCP URL authenticated with an API key does not
expose ``amfs_room_discussions``
(https://docs.sense-lab.ai/amfs/guides/claude-and-chatgpt), so this script
calls the SDK's HTTP route with the stdlib instead of MCP.

Message text is untrusted. It is dropped at parse time and is never logged
or sent to the wake webhook. Council reads the room itself.
"""

from __future__ import annotations

import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

TARGET_AGENT = "grok-highcouncil-architect"
DEFAULT_ROOM_ID = "f6bfcad3-ddff-4e7d-8f00-9f35e847fc68"
DEFAULT_API_URL = "https://amfs-login.sense-lab.ai"
DISCUSSIONS_PATH = "/api/v1/rooms/{room_id}/discussions"
FETCH_LIMIT = 100
HTTP_TIMEOUT_SECONDS = 15
MAX_RESPONSE_BYTES = 1_048_576
RETRY_PAUSE_SECONDS = 1

REQUIRED_SECRETS = (
    "SENSELAB_API_KEY",
    "GROK_WEBHOOK_URL",
    "GROK_WEBHOOK_TOKEN",
)


class RelayError(Exception):
    """Failure safe to print: no secrets and no response bodies."""


class RetryableError(RelayError):
    """A transport failure that may be attempted once more."""


def missing_secret_names(environ: dict[str, str]) -> list[str]:
    missing: list[str] = []
    for name in REQUIRED_SECRETS:
        if not environ.get(name, "").strip():
            missing.append(name)
    return missing


def message_sort_key(message: dict[str, Any]) -> tuple[str, str]:
    return (message["created_at"], message["id"])


def normalize_message(raw: Any) -> dict[str, Any] | None:
    """Keep id, author, addressee, and timestamp. Drop everything else."""
    if not isinstance(raw, dict):
        return None
    message_id = raw.get("id")
    agent_id = raw.get("agent_id")
    created_at = raw.get("created_at")
    if not isinstance(message_id, str) or not message_id.strip():
        return None
    if not isinstance(agent_id, str) or not agent_id.strip():
        return None
    if not isinstance(created_at, str) or not created_at.strip():
        return None
    addressed = _addressed_to_values(raw.get("addressed_to"))
    if not addressed:
        return None
    return {
        "id": message_id.strip(),
        "agent_id": agent_id.strip(),
        "addressed_to": addressed,
        "created_at": created_at.strip(),
    }


def _addressed_to_values(value: Any) -> frozenset[str]:
    if isinstance(value, str):
        text = value.strip()
        return frozenset({text}) if text else frozenset()
    if isinstance(value, list):
        names = [item.strip() for item in value if isinstance(item, str) and item.strip()]
        return frozenset(names)
    return frozenset()


def parse_discussion_page(payload: Any) -> tuple[list[dict[str, Any]], bool]:
    """Return normalized messages, oldest first, and whether the page was cut off.

    The hosted discussions read returns ``{"messages": [...], "has_more": bool}``.
    A bare list is accepted because the SDK returns the JSON body unchanged and
    does not document a single envelope.
    """
    truncated = False
    if isinstance(payload, list):
        rows = payload
    elif isinstance(payload, dict) and isinstance(payload.get("messages"), list):
        rows = payload["messages"]
        truncated = payload.get("has_more") is True
    else:
        raise RelayError("unexpected discussions payload")

    messages: list[dict[str, Any]] = []
    skipped = 0
    for row in rows:
        normalized = normalize_message(row)
        if normalized is None:
            skipped += 1
            continue
        messages.append(normalized)
    if skipped:
        print(f"senselab-relay: skipped {skipped} malformed discussion row(s)")
    messages.sort(key=message_sort_key)
    return messages, truncated


def select_new_messages(
    messages: list[dict[str, Any]],
    *,
    target_agent: str,
    last_message_id: str | None,
    last_created_at: str | None,
) -> list[dict[str, Any]]:
    """Messages addressed to ``target_agent``, not written by it, newer than the cursor.

    Ordering is ``(created_at, id)``, not list order. A cursor id with no stored
    timestamp is resolved from the page. If that id is also absent, every match
    is treated as new (one duplicate wake after a cache miss or a cursor that
    has scrolled off the page).
    """
    cursor = _cursor_key(messages, last_message_id, last_created_at)
    selected: list[dict[str, Any]] = []
    for message in messages:
        if message["agent_id"] == target_agent:
            continue
        if target_agent not in message["addressed_to"]:
            continue
        if cursor is not None and message_sort_key(message) <= cursor:
            continue
        selected.append(message)
    return selected


def _cursor_key(
    messages: list[dict[str, Any]],
    last_message_id: str | None,
    last_created_at: str | None,
) -> tuple[str, str] | None:
    if last_message_id and last_created_at:
        return (last_created_at, last_message_id)
    if not last_message_id:
        return None
    for message in messages:
        if message["id"] == last_message_id:
            return message_sort_key(message)
    return None


def cursor_to_store(
    previous: tuple[str, str] | None,
    messages: list[dict[str, Any]],
    *,
    woke: bool,
    truncated: bool,
) -> tuple[str, str] | None:
    """How far the cursor may move after this page.

    A wake advances through the newest row we actually received, so the same
    page cannot wake Council again. A truncated page with nothing to relay
    does not move the cursor: the missing older rows were not seen, and
    jumping to the newest row would skip them without a wake.
    """
    if not messages:
        return previous
    newest = max(message_sort_key(message) for message in messages)
    if woke:
        if previous is None or newest > previous:
            return newest
        return previous
    if truncated:
        return previous
    if previous is None or newest > previous:
        return newest
    return previous


def wake_body(room_id: str, message_ids: list[str]) -> dict[str, Any]:
    return {
        "source": "senselab-relay",
        "room_id": room_id,
        "new_message_ids": list(message_ids),
        "count": len(message_ids),
    }


def discussions_url(
    base_url: str,
    room_id: str,
    *,
    limit: int,
    addressed_to: str,
    since: str | None,
) -> str:
    base = _https_origin(base_url, "API URL")
    if not _is_uuid(room_id):
        raise RelayError("room id is not a UUID")
    query: dict[str, str] = {"limit": str(limit), "addressed_to": addressed_to}
    if since:
        query["since"] = since
    path = DISCUSSIONS_PATH.format(room_id=urllib.parse.quote(room_id, safe=""))
    return base + path + "?" + urllib.parse.urlencode(query)


def senselab_headers(api_key: str) -> dict[str, str]:
    _header_secret(api_key, "API key")
    return {
        "Accept": "application/json",
        "User-Agent": "highcouncil-senselab-relay",
        "X-AMFS-API-Key": api_key,
    }


def load_cursor(path: Path) -> tuple[str | None, str | None]:
    if not path.is_file():
        return None, None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        print("senselab-relay: cursor state unreadable; treating as a cache miss")
        return None, None
    if not isinstance(payload, dict):
        print("senselab-relay: cursor state unreadable; treating as a cache miss")
        return None, None
    message_id = payload.get("last_message_id")
    created_at = payload.get("last_created_at")
    if not isinstance(message_id, str) or not message_id.strip():
        return None, None
    if not isinstance(created_at, str) or not created_at.strip():
        return message_id.strip(), None
    return message_id.strip(), created_at.strip()


def save_cursor(path: Path, created_at: str, message_id: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(
        json.dumps(
            {"last_message_id": message_id, "last_created_at": created_at},
            separators=(",", ":"),
        )
        + "\n",
        encoding="utf-8",
    )
    temporary.replace(path)


def fetch_discussions(
    *,
    base_url: str,
    api_key: str,
    room_id: str,
    addressed_to: str,
    since: str | None,
) -> Any:
    url = discussions_url(
        base_url,
        room_id,
        limit=FETCH_LIMIT,
        addressed_to=addressed_to,
        since=since,
    )
    status, body = _request(
        "GET",
        url,
        senselab_headers(api_key),
        None,
    )
    if not 200 <= status <= 299:
        raise RelayError(f"discussions request failed status={status}")
    try:
        return json.loads(body)
    except json.JSONDecodeError:
        raise RelayError("discussions response was not json") from None


def post_wake(url: str, token: str, payload: dict[str, Any]) -> None:
    target = _webhook_url(url)
    _header_secret(token, "webhook token")
    body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    headers = {
        "Accept": "application/json",
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
        "User-Agent": "highcouncil-senselab-relay",
    }
    status, _ignored = _request("POST", target, headers, body)
    if not 200 <= status <= 299:
        raise RelayError(f"webhook request failed status={status}")


def run(environ: dict[str, str] | None = None) -> int:
    try:
        return _execute(environ)
    except RelayError as exc:
        print(f"senselab-relay: {exc}", file=sys.stderr)
        return 1


def _execute(environ: dict[str, str] | None) -> int:
    env = os.environ if environ is None else environ
    missing = missing_secret_names(env)
    if missing:
        names = ", ".join(missing)
        print(f"senselab-relay: required secret missing ({names}); exiting")
        return 0

    api_key = env["SENSELAB_API_KEY"].strip()
    webhook_url = env["GROK_WEBHOOK_URL"].strip()
    webhook_token = env["GROK_WEBHOOK_TOKEN"].strip()
    base_url = env.get("SENSELAB_API_URL", "").strip() or DEFAULT_API_URL
    room_id = env.get("ROOM_ID", "").strip() or DEFAULT_ROOM_ID
    state_path = Path(env.get("RELAY_STATE_PATH", "").strip() or ".relay-state/cursor.json")

    _header_secret(api_key, "API key")
    last_message_id, last_created_at = load_cursor(state_path)
    payload = fetch_discussions(
        base_url=base_url,
        api_key=api_key,
        room_id=room_id,
        addressed_to=TARGET_AGENT,
        since=last_created_at,
    )
    messages, truncated = parse_discussion_page(payload)
    if truncated:
        print("senselab-relay: discussions page truncated at the fetch limit")
    selected = select_new_messages(
        messages,
        target_agent=TARGET_AGENT,
        last_message_id=last_message_id,
        last_created_at=last_created_at,
    )
    if last_message_id and last_created_at:
        previous = (last_created_at, last_message_id)
    else:
        previous = _cursor_key(messages, last_message_id, last_created_at)

    if not selected:
        print("senselab-relay: no new messages")
        _maybe_store(state_path, previous, messages, woke=False, truncated=truncated)
        return 0

    # One wake per run. A retry inside post_wake repeats this same body only.
    body = wake_body(room_id, [message["id"] for message in selected])
    post_wake(webhook_url, webhook_token, body)
    stored = _maybe_store(state_path, previous, messages, woke=True, truncated=truncated)
    print(f"senselab-relay: woke count={body['count']} cursor_stored={stored}")
    return 0


def _maybe_store(
    path: Path,
    previous: tuple[str, str] | None,
    messages: list[dict[str, Any]],
    *,
    woke: bool,
    truncated: bool,
) -> bool:
    nxt = cursor_to_store(previous, messages, woke=woke, truncated=truncated)
    if nxt is None or nxt == previous:
        return False
    created_at, message_id = nxt
    save_cursor(path, created_at, message_id)
    return True


def _request(
    method: str,
    url: str,
    headers: dict[str, str],
    body: bytes | None,
) -> tuple[int, bytes]:
    last_error: RetryableError | None = None
    for attempt in range(2):
        try:
            return _request_once(method, url, headers, body)
        except RetryableError as exc:
            last_error = exc
            if attempt == 0:
                time.sleep(RETRY_PAUSE_SECONDS)
                continue
            raise
    assert last_error is not None
    raise last_error


def _request_once(
    method: str,
    url: str,
    headers: dict[str, str],
    body: bytes | None,
) -> tuple[int, bytes]:
    request = urllib.request.Request(url, data=body, headers=headers, method=method)
    opener = urllib.request.build_opener(_NoRedirect())
    try:
        with opener.open(request, timeout=HTTP_TIMEOUT_SECONDS) as response:
            status = getattr(response, "status", None) or response.getcode()
            return int(status), _read_capped(response)
    except RetryableError:
        raise
    except RelayError:
        raise
    except urllib.error.HTTPError as exc:
        status = int(exc.code)
        _discard(exc)
        if status in {429, 500, 502, 503, 504}:
            raise RetryableError(f"request failed status={status}") from None
        raise RelayError(f"request failed status={status}") from None
    except (TimeoutError, urllib.error.URLError):
        raise RetryableError("request failed before a response") from None
    except OSError:
        raise RetryableError("request failed before a response") from None


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # Drop the Location target. Logging it would follow a redirect into
        # the job log, and following it would resend the bearer token.
        del req, fp, msg, headers, newurl
        raise RelayError(f"unexpected redirect status={code}")


def _read_capped(response: Any) -> bytes:
    data = response.read(MAX_RESPONSE_BYTES + 1)
    if len(data) > MAX_RESPONSE_BYTES:
        raise RelayError("response exceeded size cap")
    return data


def _discard(response: Any) -> None:
    try:
        response.read(MAX_RESPONSE_BYTES + 1)
    except Exception:
        return
    finally:
        close = getattr(response, "close", None)
        if callable(close):
            close()


def _https_origin(url: str, label: str) -> str:
    parsed = _https_parts(url, label)
    if parsed.path not in ("", "/"):
        raise RelayError(f"{label} must not include a path")
    return urllib.parse.urlunsplit((parsed.scheme, parsed.netloc, "", "", ""))


def _webhook_url(url: str) -> str:
    parsed = _https_parts(url, "webhook URL")
    return urllib.parse.urlunsplit((parsed.scheme, parsed.netloc, parsed.path, "", ""))


def _https_parts(url: str, label: str) -> urllib.parse.SplitResult:
    parsed = urllib.parse.urlsplit(url.strip())
    if parsed.scheme != "https" or not parsed.netloc:
        raise RelayError(f"{label} must be https")
    if parsed.username or parsed.password:
        raise RelayError(f"{label} must not include credentials")
    if parsed.query or parsed.fragment:
        raise RelayError(f"{label} must not include a query or fragment")
    return parsed


def _header_secret(value: str, label: str) -> None:
    if not value or any(character.isspace() for character in value):
        raise RelayError(f"{label} is empty or contains whitespace")


def _is_uuid(value: str) -> bool:
    parts = value.split("-")
    if [len(part) for part in parts] != [8, 4, 4, 4, 12]:
        return False
    hexdigits = set("0123456789abcdefABCDEF")
    return all(part and set(part) <= hexdigits for part in parts)


def main() -> int:
    return run()


if __name__ == "__main__":
    sys.exit(main())
