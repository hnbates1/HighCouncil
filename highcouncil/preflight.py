"""Credential/access diagnostics only: never creates a model response or wakes Grok."""

import os

from highcouncil import net
from highcouncil.adapters.openai import MODEL
from highcouncil.senselab import ROOM_ID, Room, Wake


def check(env, *, http=net.request):
    required = ("OPENAI_API_KEY", "SENSELAB_API_KEY", "GROK_WEBHOOK_URL", "GROK_WEBHOOK_TOKEN")
    missing = [name for name in required if not env.get(name)]
    if missing:
        raise net.TransportError("missing secrets: " + ", ".join(missing))
    credential = net.credential(env["OPENAI_API_KEY"])
    models = http(
        "GET", "https://api.openai.com/v1/models", {"Authorization": "Bearer " + credential}
    )
    ids = {model.get("id") for model in models.get("data", []) if isinstance(model, dict)}
    print("OpenAI credential accepted; model listing only, no inference.")
    if MODEL not in ids:
        raise net.TransportError("configured OpenAI model is not listed for this credential")
    print("Configured OpenAI model is available.")
    room = Room(env["SENSELAB_API_KEY"], env.get("SENSELAB_ROOM_ID", ROOM_ID), http=http)
    room.call("GET", "")
    print("Sense Lab room access accepted.")
    Wake(
        env["GROK_WEBHOOK_URL"],
        env["GROK_WEBHOOK_TOKEN"],
        auth=env.get("GROK_WEBHOOK_AUTH", "standard"),
        http=http,
    )
    print("Grok webhook configuration is syntactically valid; no wake sent.")
    return True


def main():
    try:
        check(os.environ)
        return 0
    except net.TransportError as exc:
        print(f"Connection check stopped: {exc}")
        return 1
    except (ValueError, TypeError, KeyError, AttributeError):
        print("Connection check stopped: unexpected provider response.")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
