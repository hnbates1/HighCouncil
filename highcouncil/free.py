"""Opt-in debate runner for allowlisted free providers. No schedule and no paid model."""

import argparse
import asyncio
import math
import os
import re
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
    TurnStatus,
)
from highcouncil.outbox import Outbox
from highcouncil.sqliteutil import sqlite_url_for_path
from highcouncil.store import DebateStore

# One resume can finish a phase and queue the next. Three phases need a few
# passes; anything beyond this is a loop and stops.
MAX_DRIVE_PASSES = 8
# A two-seat, three-phase debate has at most 12 turns. Leave room for the
# debate-level line, then stop so a tampered resume cannot flood the log.
_MAX_DIAGNOSTIC_LINES = 16
_MAX_ERROR_SCAN = 2000
_CODE = re.compile(r"^[a-z0-9_:=,]{1,180}$")
_PARTICIPANT = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,79}$")
_TASK_ID = re.compile(r"^(?:[0-9a-f]{32}|[0-9a-f]{64})$")
_PHASES = frozenset({"independent", "critique", "rebuttal"})
_EXCEPTION_HEAD = re.compile(r"^([A-Za-z][A-Za-z0-9]*): ")
# These exception messages are dropped whole. Validation and transport errors
# routinely embed the prompt, the answer, or a URL.
_DROP_MESSAGE = {
    "ValidationError": "invalid_phase",
    "JSONDecodeError": "invalid_phase",
    "TransportError": "transport_failed",
    "URLError": "transport_failed",
    "HTTPError": "transport_failed",
    "TimeoutError": "transport_failed",
    "OSError": "transport_failed",
    "KeyError": "request_failed",
    "TypeError": "request_failed",
    "RuntimeError": "runtime_failure",
    "AttributeError": "runtime_failure",
}
_MESSAGE_TYPES = frozenset({"ValueError", "CallCapError"})
_EXACT = {
    "no participant is allowed to speak": "no_participant",
    "per-debate budget exhausted before the next turn": "budget_exhausted",
    "turn limit reached before the next turn": "turn_limit",
    "turn failed": "turn_failed",
    "empty or failed response": "empty_response",
    "unknown free-provider task": "unknown_task",
    "participant mismatch": "participant_mismatch",
    "free provider task expired": "task_expired",
    (
        "free provider delivery uncertain after interruption; automatic retry refused"
    ): "delivery_uncertain",
    "free provider request failed": "request_failed",
    "free provider attempt cap reached": "attempt_cap",
    "free provider call cap reached": "call_cap",
    "private content cannot be sent to a cloud free provider": "private_refused",
    "negative cost estimate": "negative_cost",
    "free provider prompt exceeds 100 KB bound": "prompt_too_large",
    "response exceeds 200000 characters": "response_too_large",
    "invalid HTTPS endpoint": "invalid_endpoint",
    "missing or malformed credential": "malformed_credential",
    "invalid endpoint": "invalid_endpoint",
    "response was invalid": "invalid_response",
    "expected JSON object": "invalid_response",
    "invalid timeout": "invalid_timeout",
    "invalid header": "invalid_header",
    "request exceeds size limit": "request_too_large",
    "response exceeds size limit": "response_too_large",
    "redirect refused": "redirect_refused",
    ("request failed or response was invalid; delivery may be uncertain"): "delivery_uncertain",
}
_HTTP_REJECTED = re.compile(r"^HTTP request rejected \(([1-5][0-9]{2})\)$")
_NOT_LISTED = re.compile(
    r"^(?:gemini|ollama|groq|openrouter)/[A-Za-z0-9._:/-]{1,80} is not on the free allowlist$"
)
_PROVIDER_DETAIL = re.compile(
    r"^(gemini|ollama|groq|openrouter) "
    r"(skipped private|blocked|request failed|failed|rate limit|invalid phase response"
    r"|HTTP ([1-5][0-9]{2}))$"
)
_EXHAUSTED = re.compile(r"^no free provider returned a phase response \((.{1,500})\)$")
_DETAIL_LABELS = {
    "skipped private": "private_skip",
    "blocked": "blocked",
    "request failed": "request_failed",
    "failed": "failed",
    "rate limit": "rate_limit",
    "invalid phase response": "invalid_phase",
}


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


def _code(value: str) -> str:
    if _CODE.fullmatch(value):
        return value
    return "unclassified"


def _detail(text: str) -> str | None:
    if text == "no provider was called":
        return "none_called"
    match = _PROVIDER_DETAIL.fullmatch(text)
    if not match:
        return None
    name, kind, status = match.group(1), match.group(2), match.group(3)
    if status is not None:
        return f"{name}=http_{status}"
    return f"{name}={_DETAIL_LABELS[kind]}"


def _classify_message(text: str) -> str:
    exact = _EXACT.get(text)
    if exact:
        return exact
    rejected = _HTTP_REJECTED.fullmatch(text)
    if rejected:
        return f"http_{rejected.group(1)}"
    if _NOT_LISTED.fullmatch(text):
        return "not_allowlisted"
    detail = _detail(text)
    if detail:
        return detail
    exhausted = _EXHAUSTED.fullmatch(text)
    if not exhausted:
        return "unclassified"
    parts = exhausted.group(1).split("; ")
    if not 1 <= len(parts) <= 4:
        return "unclassified"
    codes: list[str] = []
    for part in parts:
        item = _detail(part)
        if item is None:
            return "unclassified"
        codes.append(item)
    return "provider_exhausted:" + ",".join(codes)


def failure_code(error: str) -> str:
    """Map a stored error to an allowlisted code.

    The stored text is untrusted. Provider exceptions and validation errors can
    embed prompts, answers, header values, and URLs such as ``?key=``. No slice
    of ``error`` is copied into the result.
    """

    if not isinstance(error, str):
        return "unclassified"
    text = error.strip()
    if not text:
        return "unclassified"
    scanned = text if len(text) <= _MAX_ERROR_SCAN else text[:80]
    typed = _EXCEPTION_HEAD.match(scanned)
    if typed:
        name = typed.group(1)
        if name in _DROP_MESSAGE:
            return _code(_DROP_MESSAGE[name])
        if name in _MESSAGE_TYPES and len(text) <= _MAX_ERROR_SCAN:
            scanned = text[typed.end() :].strip()
        else:
            return "unclassified"
    if len(scanned) > _MAX_ERROR_SCAN:
        return "unclassified"
    return _code(_classify_message(scanned))


def _participant(value: str) -> str:
    if isinstance(value, str) and _PARTICIPANT.fullmatch(value):
        return value
    return "withheld"


def _task(value: str | None) -> str:
    if isinstance(value, str) and _TASK_ID.fullmatch(value):
        return value
    return "withheld"


def diagnostic_lines(debate) -> list[str]:
    """Public failure lines. Prompts, answers, and raw errors are not copied."""

    lines: list[str] = []
    if debate.error:
        lines.append(f"failure={failure_code(debate.error)}")
    for rnd in debate.rounds:
        for turn in rnd.turns:
            if not turn.error and turn.status is not TurnStatus.pending:
                continue
            if len(lines) >= _MAX_DIAGNOSTIC_LINES:
                return [*lines, "diagnostics_truncated=1"]
            phase = turn.phase.value if turn.phase.value in _PHASES else "withheld"
            participant = _participant(turn.participant_id)
            if turn.error:
                lines.append(
                    f"turn_failure participant={participant} phase={phase} "
                    f"error={failure_code(turn.error)}"
                )
            else:
                lines.append(
                    f"pending participant={participant} phase={phase} "
                    f"task_id={_task(turn.request_id or turn.id)}"
                )
    return lines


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
        if debate.status is not DebateStatus.completed:
            for line in diagnostic_lines(debate):
                print(line, file=sys.stderr)
        print(f"provider_calls={call_budget.used}")
        for rnd in debate.rounds:
            for turn in rnd.turns:
                if not turn.attribution:
                    continue
                line = (
                    f"participant={turn.participant_id} phase={turn.phase.value} {turn.attribution}"
                )
                print(net.redact(line, secrets))
        return 0 if debate.status is DebateStatus.completed else 3
    except net.TransportError as exc:
        code = failure_code(str(exc))
        if code == "unclassified":
            code = "transport_failed"
        print(f"Free run stopped: {code}", file=sys.stderr)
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
