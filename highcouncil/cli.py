"""Command line entry point. v0 can run a scripted demo or a manual relay.

Neither path calls a paid model API.
"""

import argparse
import asyncio
import os
import re
import sys

from highcouncil.adapters.manual import ManualTransportAdapter
from highcouncil.coordinator import Coordinator
from highcouncil.demo import dissenting_pair
from highcouncil.fake import FakeAdapter
from highcouncil.manual_transport import TOKEN_ENV, ManualTransport, write_text
from highcouncil.models import Debate, DebateLimits, DebateStatus, Participant, TurnStatus
from highcouncil.sqliteutil import sqlite_url_for_path
from highcouncil.store import DebateStore

# Stable process statuses. A database that cannot be made private is EXIT_ERROR,
# which is what a Windows ACL failure used to surface as before the debate could wait.
EXIT_COMPLETED = 0
EXIT_ERROR = 1
EXIT_LIMITED = 2
EXIT_AWAITING = 3


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="highcouncil")
    sub = parser.add_subparsers(dest="command", required=True)
    debate = sub.add_parser("debate", help="run a debate with scripted or manual participants")
    debate.add_argument("question", nargs="?", default=None, help="question to put to the council")
    debate.add_argument(
        "--fake",
        action="store_true",
        help="use two deterministic participants (no model API)",
    )
    debate.add_argument(
        "--manual",
        action="store_true",
        help="relay participant turns through the manual queue",
    )
    debate.add_argument("--participants", nargs="+", help="manual participant IDs for a new debate")
    debate.add_argument("--resume", default=None, help="continue a manual debate id")
    debate.add_argument("--db", default=None, help="SQLite file path (env HIGHCOUNCIL_DB)")
    debate.add_argument(
        "--queue-db",
        default=None,
        help="manual queue SQLite file (env HIGHCOUNCIL_QUEUE_DB)",
    )
    debate.add_argument("--max-rounds", type=int, default=None)
    debate.add_argument("--max-turns", type=int, default=None)
    debate.add_argument("--budget-units", type=float, default=None)
    args = parser.parse_args(argv)
    if args.command != "debate":
        return EXIT_ERROR
    return _run_debate(args)


def _run_debate(args: argparse.Namespace) -> int:
    if args.participants and (not args.manual or args.resume):
        print("--participants requires a new manual debate", file=sys.stderr)
        return EXIT_ERROR
    if args.resume and not args.manual:
        write_text(sys.stderr, "resume requires --manual")
        return EXIT_ERROR
    if args.fake and args.manual:
        write_text(sys.stderr, "choose either --fake or --manual")
        return EXIT_ERROR
    if args.manual:
        return _run_manual(args)
    if not args.fake:
        write_text(
            sys.stderr,
            "v0 has no paid provider. Re-run with --fake, or use --manual to relay prompts "
            "through a subscription (see docs/manual-transport.md).",
        )
        return EXIT_ERROR
    if not args.question:
        write_text(sys.stderr, "a question is required")
        return EXIT_ERROR
    try:
        limits = _limits(args)
    except ValueError as exc:
        write_text(sys.stderr, str(exc))
        return EXIT_ERROR
    db_path = args.db or os.environ.get("HIGHCOUNCIL_DB") or "highcouncil.db"
    store = DebateStore(_sqlite_url(db_path))
    scripts = dissenting_pair(args.question)
    participants = [
        Participant(id="alpha", label="Alpha", adapter_key="alpha"),
        Participant(id="beta", label="Beta", adapter_key="beta"),
    ]
    adapters = {
        "alpha": FakeAdapter("alpha", scripts["alpha"]),
        "beta": FakeAdapter("beta", scripts["beta"]),
    }
    debate = asyncio.run(Coordinator(store, adapters).start(args.question, participants, limits))
    return _report(debate)


def _run_manual(args: argparse.Namespace) -> int:
    if not args.resume and not args.question:
        write_text(sys.stderr, "a question is required")
        return EXIT_ERROR
    if not os.environ.get(TOKEN_ENV):
        write_text(sys.stderr, f"{TOKEN_ENV} is unset")
        return EXIT_ERROR
    try:
        limits = _limits(args)
        transport = ManualTransport(_queue_path(args), ttl_seconds=_ttl_from_env())
    except (OSError, ValueError) as exc:
        write_text(sys.stderr, str(exc))
        return EXIT_ERROR
    try:
        db_path = args.db or os.environ.get("HIGHCOUNCIL_DB") or "highcouncil.db"
        store = DebateStore(_sqlite_url(db_path))
        if args.resume:
            participants = store.load(args.resume).participants
        else:
            ids = args.participants or ["chatgpt", "grok"]
            if (
                len(ids) < 2
                or len(set(ids)) != len(ids)
                or any(not re.fullmatch(r"[a-z][a-z0-9_-]{0,79}", item) for item in ids)
            ):
                raise ValueError("provide at least two distinct valid participant IDs")
            participants = [
                Participant(id=item, label=item, adapter_key=item) for item in ids
            ]
        adapters = {
            p.adapter_key: ManualTransportAdapter(transport, p.id) for p in participants
        }
        coordinator = Coordinator(store, adapters)
        if args.resume:
            debate = asyncio.run(coordinator.resume(args.resume))
        else:
            debate = asyncio.run(coordinator.start(args.question, participants, limits))
    except (KeyError, OSError, ValueError) as exc:
        write_text(sys.stderr, str(exc))
        return EXIT_ERROR
    finally:
        transport.close()
    return _report(debate)


def _report(debate: Debate) -> int:
    write_text(sys.stdout, f"debate_id={debate.id}")
    write_text(sys.stdout, f"status={debate.status.value}")
    write_text(sys.stdout, f"spent_units={debate.spent_units}")
    if debate.synthesis is not None:
        write_text(sys.stdout, debate.synthesis.model_dump_json(indent=2))
    if debate.status is DebateStatus.awaiting_participant:
        for rnd in debate.rounds:
            for turn in rnd.turns:
                if turn.status is TurnStatus.pending and turn.request_id:
                    write_text(
                        sys.stdout,
                        f"pending agent={turn.participant_id} "
                        f"task_id={turn.request_id} phase={turn.phase.value}",
                    )
        return EXIT_AWAITING
    if debate.status is DebateStatus.completed:
        return EXIT_COMPLETED
    if debate.status in {DebateStatus.aborted_budget, DebateStatus.aborted_limits}:
        return EXIT_LIMITED
    return EXIT_ERROR


def _limits(args: argparse.Namespace) -> DebateLimits:
    return DebateLimits(
        max_rounds=_setting(args.max_rounds, "HIGHCOUNCIL_MAX_ROUNDS", 3, int),
        max_turns=_setting(args.max_turns, "HIGHCOUNCIL_MAX_TURNS", 24, int),
        budget_units=_setting(args.budget_units, "HIGHCOUNCIL_BUDGET_UNITS", 100.0, float),
    )


def _queue_path(args: argparse.Namespace) -> str:
    return args.queue_db or os.environ.get("HIGHCOUNCIL_QUEUE_DB") or "manual_tasks.db"


def _ttl_from_env() -> float | None:
    raw = os.environ.get("HIGHCOUNCIL_MANUAL_TTL_SECONDS")
    if raw is None or raw.strip() == "":
        return None
    return float(raw)


def _setting(flag: object, env_name: str, default: object, cast):
    if flag is not None:
        return cast(flag)
    raw = os.environ.get(env_name)
    if raw is None or raw == "":
        return default
    return cast(raw)


def _sqlite_url(path: str) -> str:
    return sqlite_url_for_path(path)
