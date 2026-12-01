"""Participant adapter interface.

A transport implements this protocol. The coordinator does not know whether
the answer comes from a script, a local model, or a human who pastes a reply
hours later.

Draft PR #2 (``highcouncil/manual_transport.py``) is a queue, not this
interface. A later adapter should wrap it. See ``docs/adapter-interface.md``.
This package does not import that module.
"""

from typing import Protocol

from highcouncil.models import TurnRequest, TurnResult


class ParticipantAdapter(Protocol):
    """Async, pull-friendly participant.

    ``request_turn`` must return promptly. If the answer is not ready, return
    ``status="pending"`` and a stable ``request_id``. The coordinator persists
    that id and later calls ``poll``. It does not call ``request_turn`` again
    for a turn that already has a request id, so a slow transport must not
    be asked to enqueue the same turn twice.

    ``estimate_cost`` is a worst-case cost in abstract units, checked before
    the call. A future paid adapter returns a real worst-case estimate here.
    A manual transport can return 0, or a configured flat cost.
    """

    participant_id: str

    def estimate_cost(self, request: TurnRequest) -> float:
        """Worst-case abstract cost of issuing this turn. Must be >= 0."""

    async def request_turn(self, request: TurnRequest) -> TurnResult:
        """Start the turn. Do not block waiting hours for a human."""

    async def poll(self, request_id: str) -> TurnResult:
        """Read a previously pending turn. Return pending again if it is still open."""


class ParticipationGate(Protocol):
    """Optional allow/deny check invoked before a new turn is issued.

    The default gate allows everyone. A future integration can wrap
    ``CouncilSecurity.can_operate`` from draft PR #1. A denial skips that
    participant. It does not decide the synthesis.
    """

    def allow(self, participant_id: str) -> bool:
        """Return true when this participant may be prompted."""


class AllowAllGate:
    def allow(self, participant_id: str) -> bool:
        return True
