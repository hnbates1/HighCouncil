"""Explicitly opted-in OpenAI + Grok debate runner. No automatic schedules."""

import argparse
import asyncio
import math
import os
import sqlite3
import sys
import time
from pathlib import Path

from highcouncil import net
from highcouncil.adapters.grok import GrokAdapter
from highcouncil.adapters.openai import OpenAIAdapter
from highcouncil.coordinator import Coordinator
from highcouncil.models import TERMINAL_STATUSES, DebateLimits, DebateStatus, Participant, Question
from highcouncil.outbox import Outbox
from highcouncil.senselab import GROK_ID, ROOM_ID, Room, Wake
from highcouncil.sqliteutil import prepare_sqlite_file, sqlite_url_for_path
from highcouncil.store import DebateStore


def settings(env):
    if env.get("HIGHCOUNCIL_ALLOW_PAID") != "true":
        raise ValueError("set HIGHCOUNCIL_ALLOW_PAID=true to explicitly enable API usage")
    required = ("OPENAI_API_KEY", "SENSELAB_API_KEY", "GROK_WEBHOOK_URL", "GROK_WEBHOOK_TOKEN")
    missing = [name for name in required if not env.get(name)]
    if missing:
        raise ValueError("missing secrets: " + ", ".join(missing))
    budget = float(env.get("HIGHCOUNCIL_BUDGET_USD", "0.10"))
    if not math.isfinite(budget) or not 0 < budget <= 1:
        raise ValueError("budget must be a finite USD amount greater than 0 and at most 1")
    return budget


def acquire_runner_lock(path: str) -> sqlite3.Connection:
    """Hold one exclusive lock for a state directory until the caller closes it."""

    prepare_sqlite_file(path)
    lock = sqlite3.connect(path, timeout=0)
    try:
        lock.execute("BEGIN EXCLUSIVE")
    except sqlite3.Error:
        lock.close()
        raise
    return lock


async def drive(coordinator, question, limits, *, resume=None, interval=10, timeout=2700):
    participants = [
        Participant(id="openai", label="OpenAI API", adapter_key="openai"),
        Participant(id="grok", label="Grok", adapter_key="grok"),
    ]
    if resume:
        debate = coordinator.store.load(resume)
        if debate.participants != participants or debate.limits != limits:
            raise ValueError("resume roster or limits mismatch; use the original settings")
        debate = await coordinator.resume(resume)
    else:
        Question(id="validate", text=question)
        debate = await coordinator.start(question, participants, limits)
    deadline = time.monotonic() + timeout
    while debate.status not in TERMINAL_STATUSES and time.monotonic() < deadline:
        await asyncio.sleep(interval)
        debate = await coordinator.resume(debate.id)
    return debate


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--resume")
    parser.add_argument("--state-dir", default=".highcouncil-live")
    parser.add_argument("--max-rounds", type=int, choices=(1, 2, 3), default=3)
    args = parser.parse_args(argv)
    outbox = None
    lock = None
    store = None
    try:
        budget = settings(os.environ)
        question = os.environ.get("HIGHCOUNCIL_QUESTION", "")
        if not args.resume:
            Question(id="validate", text=question)
        # Validate all credentials before creating a debate or making any API call.
        room = Room(os.environ["SENSELAB_API_KEY"], os.environ.get("SENSELAB_ROOM_ID", ROOM_ID))
        wake = Wake(
            os.environ["GROK_WEBHOOK_URL"],
            os.environ["GROK_WEBHOOK_TOKEN"],
            auth=os.environ.get("GROK_WEBHOOK_AUTH", "standard"),
        )
        net.credential(os.environ["OPENAI_API_KEY"])
        root = Path(args.state_dir)
        lock = acquire_runner_lock(str(root / "runner-lock.db"))
        outbox = Outbox(str(root / "outbox.db"))
        store = DebateStore(sqlite_url_for_path(root / "debates.db"))
        openai = OpenAIAdapter(outbox, os.environ["OPENAI_API_KEY"])
        openai.discover_models()
        adapters = {
            "openai": openai,
            "grok": GrokAdapter(
                outbox, room, wake, agent_id=os.environ.get("GROK_SENSELAB_AGENT_ID", GROK_ID)
            ),
        }
        room.join()
        coordinator = Coordinator(store, adapters)
        limits = DebateLimits(max_rounds=args.max_rounds, max_turns=6, budget_units=budget)
        debate = asyncio.run(drive(coordinator, question, limits, resume=args.resume))
        # Public Actions logs contain status only. Transcript remains in private state / room.
        print(
            f"debate_id={debate.id} status={debate.status.value} "
            f"reserved_usd={debate.reserved_units:.6f}"
        )
        print(f"conservative_spend_usd={debate.spent_units:.6f}")
        partial = debate.synthesis is not None and debate.synthesis.partial
        if partial:
            # Status only. Provider errors stay out of public Actions logs.
            print("partial=true")
        if debate.synthesis:
            room.post(
                {
                    "protocol": "highcouncil.debate.v1",
                    "type": "summary",
                    "debate_id": debate.id,
                    "status": debate.status.value,
                    "synthesis": debate.synthesis.model_dump(mode="json"),
                }
            )
        return 0 if debate.status is DebateStatus.completed and not partial else 3
    except net.TransportError as exc:
        # TransportError text is written to omit URLs, bodies, and credentials.
        print(f"Live run stopped: {exc}", file=sys.stderr)
        return 1
    except Exception:
        # Other errors can quote the prompt or a provider payload. Public Actions
        # logs must not receive that text.
        print(
            "Live run stopped: check secret presence, signing mode, room access and private state.",
            file=sys.stderr,
        )
        return 1
    finally:
        if outbox:
            outbox.close()
        if store:
            store.engine.dispose()
        if lock:
            lock.close()


if __name__ == "__main__":
    raise SystemExit(main())
