"""Command line entry point. v0 can run a scripted demo and nothing that spends money."""

import argparse
import asyncio
import os
import sys
from pathlib import Path

from highcouncil.coordinator import Coordinator
from highcouncil.demo import dissenting_pair
from highcouncil.fake import FakeAdapter
from highcouncil.models import DebateLimits, DebateStatus, Participant
from highcouncil.store import DebateStore


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="highcouncil")
    sub = parser.add_subparsers(dest="command", required=True)
    debate = sub.add_parser("debate", help="run a debate with scripted participants")
    debate.add_argument("question", help="question to put to the council")
    debate.add_argument(
        "--fake",
        action="store_true",
        help="use two deterministic participants (no model API)",
    )
    debate.add_argument("--db", default=None, help="SQLite file path (env HIGHCOUNCIL_DB)")
    debate.add_argument("--max-rounds", type=int, default=None)
    debate.add_argument("--max-turns", type=int, default=None)
    debate.add_argument("--budget-units", type=float, default=None)
    args = parser.parse_args(argv)
    if args.command != "debate":
        return 1
    return _run_debate(args)


def _run_debate(args: argparse.Namespace) -> int:
    if not args.fake:
        print(
            "v0 has no paid provider. Re-run with --fake, or wait for a manual-transport "
            "adapter (see docs/adapter-interface.md).",
            file=sys.stderr,
        )
        return 1
    try:
        limits = DebateLimits(
            max_rounds=_setting(args.max_rounds, "HIGHCOUNCIL_MAX_ROUNDS", 3, int),
            max_turns=_setting(args.max_turns, "HIGHCOUNCIL_MAX_TURNS", 24, int),
            budget_units=_setting(args.budget_units, "HIGHCOUNCIL_BUDGET_UNITS", 100.0, float),
        )
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 1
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
    print(f"debate_id={debate.id}")
    print(f"status={debate.status.value}")
    print(f"spent_units={debate.spent_units}")
    if debate.synthesis is not None:
        print(debate.synthesis.model_dump_json(indent=2))
    if debate.status is DebateStatus.completed:
        return 0
    if debate.status is DebateStatus.awaiting_participant:
        return 3
    if debate.status in {DebateStatus.aborted_budget, DebateStatus.aborted_limits}:
        return 2
    return 1


def _setting(flag: object, env_name: str, default: object, cast):
    if flag is not None:
        return cast(flag)
    raw = os.environ.get(env_name)
    if raw is None or raw == "":
        return default
    return cast(raw)


def _sqlite_url(path: str) -> str:
    absolute = Path(path).expanduser().resolve()
    return f"sqlite:///{absolute}"
