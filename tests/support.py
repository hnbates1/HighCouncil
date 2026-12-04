"""Shared debate setup for tests. Not a fixture module."""

import asyncio

from highcouncil.coordinator import Coordinator
from highcouncil.fake import FakeAdapter
from highcouncil.models import Debate, DebateLimits, Participant
from highcouncil.store import DebateStore


def participants(*ids: str) -> list[Participant]:
    return [Participant(id=item, label=item.title(), adapter_key=item) for item in ids]


def adapters_for(
    scripts: dict[str, dict[str, str]],
    **options: dict,
) -> dict[str, FakeAdapter]:
    built: dict[str, FakeAdapter] = {}
    for key, phases in scripts.items():
        extra = options.get(key, {})
        built[key] = FakeAdapter(key, phases, **extra)
    return built


def run_debate(
    url: str,
    question: str,
    scripts: dict[str, dict[str, str]],
    *,
    limits: DebateLimits | None = None,
    ids: list[str] | None = None,
    adapter_options: dict | None = None,
    sink=None,
    gate=None,
    source_decisions=None,
) -> tuple[Debate, dict[str, FakeAdapter], DebateStore]:
    chosen = ids or list(scripts)
    adapters = adapters_for(scripts, **(adapter_options or {}))
    store = DebateStore(url)
    coordinator = Coordinator(
        store, adapters, sink=sink, gate=gate, source_decisions=source_decisions
    )
    debate = asyncio.run(
        coordinator.start(question, participants(*chosen), limits or DebateLimits())
    )
    return debate, adapters, store
