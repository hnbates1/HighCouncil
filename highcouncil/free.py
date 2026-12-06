"""Opt-in debate runner for allowlisted free providers. No schedule and no paid model."""

import argparse
import asyncio
import math
import os
import sys
import time
from pathlib import Path

from highcouncil import net
from highcouncil.adapters.free import (
    DEFAULT_CALL_CAP,
    CallBudget,
    FreeAdapter,
    RateGate,
    roster_from_env,
)
from highcouncil.coordinator import Coordinator
from highcouncil.live import acquire_runner_lock
from highcouncil.models import (
    MAX_BUDGET_UNITS,
    TERMINAL_STATUSES,
    DebateLimits,
    DebateStatus,
    Participant,
    Question,
)
from highcouncil.outbox import Outbox
from highcouncil.sqliteutil import sqlite_url_for_path
from highcouncil.store import DebateStore

# One resume can finish a phase and queue the next. Three phases need a few
# passes; anything beyond this is a loop and stops.
MAX_DRIVE_PASSES = 8


def _budget(env) -> float:
    raw = env.get("HIGHCOUNCIL_BUDGET_UNITS", "1")
    try:
        value = float(raw)
    except ValueError:
        raise ValueError("budget must be a finite number greater than 0") from None
    if not math.isfinite(value) or value <= 0 or value > MAX_BUDGET_UNITS:
        raise ValueError("budget must be a finite number greater than 0 and at most 10000")
    return value


def _call_cap(env) -> int:
    raw = env.get("HIGHCOUNCIL_FREE_CALL_CAP", str(DEFAULT_CALL_CAP))
    try:
        value = int(raw)
    except ValueError:
        raise ValueError("call cap must be an integer from 1 to 64") from None
    if value < 1 or value > 64:
        raise ValueError("call cap must be an integer from 1 to 64")
    return value


def _private(env) -> bool:
    return env.get("HIGHCOUNCIL_PRIVATE", "").strip().lower() == "true"


async def drive(coordinator, question, participants, limits, *, resume=None):
    if resume:
        debate = coordinator.store.load(resume)
        if debate.participants != participants or debate.limits != limits:
            raise ValueError("resume roster or limits mismatch; use the original settings")
        debate = await coordinator.resume(resume)
    else:
        Question(id="validate", text=question)
        debate = await coordinator.start(question, participants, limits)
    for _ in range(MAX_DRIVE_PASSES):
        if debate.status in TERMINAL_STATUSES:
            break
        debate = await coordinator.resume(debate.id)
    return debate


def run(argv=None, env=None, *, http=net.exchange, sleep=time.sleep, clock=time.monotonic) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--resume")
    parser.add_argument("--state-dir", default=".highcouncil-free")
    parser.add_argument("--max-rounds", type=int, choices=(1, 2, 3), default=1)
    args = parser.parse_args(argv)
    source = os.environ if env is None else env
    outbox = None
    lock = None
    store = None
    secrets: list[str] = []
    try:
        seats = roster_from_env(source)
        secrets = [
            provider.api_key for seat in seats for provider in seat.providers if provider.api_key
        ]
        question = source.get("HIGHCOUNCIL_QUESTION", "")
        if not args.resume:
            Question(id="validate", text=question)
        budget_units = _budget(source)
        root = Path(args.state_dir)
        lock = acquire_runner_lock(str(root / "runner-lock.db"))
        outbox = Outbox(str(root / "outbox.db"))
        store = DebateStore(sqlite_url_for_path(root / "debates.db"))
        call_budget = CallBudget(_call_cap(source))
        gate = RateGate(sleep=sleep, clock=clock)
        private = _private(source)
        adapters = {
            seat.participant_id: FreeAdapter(
                outbox,
                seat.participant_id,
                seat.providers,
                http=http,
                budget=call_budget,
                gate=gate,
                private=private,
            )
            for seat in seats
        }
        participants = [
            Participant(id=seat.participant_id, label=seat.label, adapter_key=seat.participant_id)
            for seat in seats
        ]
        coordinator = Coordinator(store, adapters)
        limits = DebateLimits(max_rounds=args.max_rounds, max_turns=12, budget_units=budget_units)
        debate = asyncio.run(drive(coordinator, question, participants, limits, resume=args.resume))
        print(
            f"debate_id={debate.id} status={debate.status.value} "
            f"reserved_units={debate.reserved_units:.6f}"
        )
        print(f"spend_units={debate.spent_units:.6f}")
        partial = debate.synthesis is not None and debate.synthesis.partial
        if debate.status is not DebateStatus.completed or partial:
            # Emit only redacted, bounded operational errors. Never print prompts,
            # question text, provider response bodies, or credentials in Actions logs.
            if debate.error:
                print(f"failure={net.redact(debate.error, secrets)[:500]}", file=sys.stderr)
            for rnd in debate.rounds:
                for turn in rnd.turns:
                    if turn.error:
                        print(
                            f"turn_failure participant={turn.participant_id} "
                            f"phase={turn.phase.value} "
                            f"error={net.redact(turn.error, secrets)[:300]}",
                            file=sys.stderr,
                        )
                    elif turn.status.value == "pending":
                        print(
                            f"pending participant={turn.participant_id} "
                            f"phase={turn.phase.value} task_id={turn.request_id or turn.id}",
                            file=sys.stderr,
                        )
        if partial:
            print("partial=true")
        print(f"provider_calls={call_budget.used}")
        for rnd in debate.rounds:
            for turn in rnd.turns:
                if not turn.attribution:
                    continue
                line = (
                    f"participant={turn.participant_id} phase={turn.phase.value} {turn.attribution}"
                )
                print(net.redact(line, secrets))
        return 0 if debate.status is DebateStatus.completed and not partial else 3
    except net.TransportError as exc:
        print(f"Free run stopped: {net.redact(str(exc), secrets)}", file=sys.stderr)
        return 1
    except Exception:
        print(
            "Free run stopped: check provider configuration, allowlist, and private state.",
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


def main(argv=None) -> int:
    return run(argv)


if __name__ == "__main__":
    raise SystemExit(main())
