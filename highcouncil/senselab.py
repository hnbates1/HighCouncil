"""Sense Lab room transport, using the official Python SDK's HTTP routes."""

import base64
import hashlib
import hmac
import json
import time
from datetime import UTC, datetime
from urllib.parse import urlencode, urlsplit
from uuid import UUID, uuid4

from highcouncil import net

ROOM_ID = "f6bfcad3-ddff-4e7d-8f00-9f35e847fc68"
RUNNER_ID = "highcouncil-runner"
GROK_ID = "grok-highcouncil-architect"


class Room:
    def __init__(self, key: str, room_id=ROOM_ID, *, http=net.request):
        self.key = net.credential(key)
        self.room_id = str(UUID(room_id))
        self.base = f"https://amfs-login.sense-lab.ai/api/v1/rooms/{self.room_id}"
        self.http = http

    def call(self, method, path, payload=None):
        return self.http(
            method,
            self.base + path,
            {"X-AMFS-API-Key": self.key, "Content-Type": "application/json"},
            None if payload is None else net.encoded(payload),
        )

    def join(self):
        self.call("POST", "/agents", {"agent_id": RUNNER_ID})

    def post(self, content: dict, addressed_to: str | None = None) -> str:
        response = self.call(
            "POST",
            "/discussions",
            {
                "agent_id": RUNNER_ID,
                "message_type": "message",
                "content": json.dumps(content, ensure_ascii=False),
                "addressed_to": addressed_to,
            },
        )
        # Some hosted versions wrap the message, others return it directly.
        message = response.get("message", response)
        if not isinstance(message, dict) or not isinstance(message.get("id"), str):
            raise net.TransportError("Sense Lab did not return a message id")
        return message["id"]

    def messages(self, since: float) -> list[dict]:
        query = urlencode(
            {
                "limit": 100,
                "since": datetime.fromtimestamp(since, UTC).isoformat(),
                "addressed_to": RUNNER_ID,
            }
        )
        response = self.call("GET", "/discussions?" + query)
        # Do not silently skip a response in a busy room without a documented cursor.
        if response.get("has_more") or len(response.get("messages", [])) >= 100:
            raise net.TransportError("Sense Lab response window exceeded; operator review required")
        messages = response.get("messages")
        if not isinstance(messages, list):
            raise net.TransportError("invalid Sense Lab discussion envelope")
        return messages


def signing_key(secret: str) -> bytes:
    try:
        key = base64.b64decode(net.credential(secret).removeprefix("whsec_"), validate=True)
        if len(key) < 16:
            raise ValueError
        return key
    except ValueError:
        raise net.TransportError("Grok requires its base64 webhook signing secret") from None


class Wake:
    def __init__(self, url: str, secret: str, *, auth="standard", http=net.notify):
        self.url = net.https_url(url)
        if urlsplit(url).query:
            raise net.TransportError("webhook URL must not contain a query")
        if auth not in {"standard", "bearer"}:
            raise net.TransportError("unsupported webhook authentication mode")
        self.secret = net.credential(secret)
        self.auth = auth
        self.key = signing_key(secret) if auth == "standard" else None
        self.http = http

    def send(self, room_id: str, message_id: str):
        body = net.encoded(
            {
                "source": "senselab-relay",
                "room_id": room_id,
                "new_message_ids": [message_id],
                "count": 1,
            }
        )
        headers = {"Content-Type": "application/json"}
        if self.auth == "standard":
            delivery = "msg_" + uuid4().hex
            timestamp = str(int(time.time()))
            signature = base64.b64encode(
                hmac.new(
                    self.key,
                    f"{delivery}.{timestamp}.".encode() + body,
                    hashlib.sha256,
                ).digest()
            ).decode()
            headers.update(
                {
                    "webhook-id": delivery,
                    "webhook-timestamp": timestamp,
                    "webhook-signature": "v1," + signature,
                }
            )
        else:
            # Explicit compatibility mode for a pre-existing, owner-verified trigger.
            headers["Authorization"] = "Bearer " + self.secret
        self.http("POST", self.url, headers, body)
