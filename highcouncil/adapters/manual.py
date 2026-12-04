"""Manual subscription adapter.

``request_turn`` enqueues a task and returns immediately. A human exports the
prompt and submits the pasted answer. ``poll`` reads that answer. Cost is zero
unless ``HIGHCOUNCIL_MANUAL_COST_UNITS`` says otherwise. The coordinator stays
unaware of the queue.
"""

import os

from highcouncil.manual_transport import ManualTransport
from highcouncil.models import TurnRequest, TurnResult

_COST_ENV = "HIGHCOUNCIL_MANUAL_COST_UNITS"


class ManualTransportAdapter:
    def __init__(
        self,
        transport: ManualTransport,
        participant_id: str,
        *,
        cost_units: float | None = None,
    ) -> None:
        if not isinstance(participant_id, str) or not participant_id.strip():
            raise ValueError("participant_id required")
        self.transport = transport
        self.participant_id = participant_id
        self.cost_units = resolve_cost_units(cost_units)

    def estimate_cost(self, request: TurnRequest) -> float:
        return self.cost_units

    async def request_turn(self, request: TurnRequest) -> TurnResult:
        if request.participant_id != self.participant_id:
            return TurnResult(status="failed", error="participant mismatch", cost_units=0.0)
        try:
            task_id = self.transport.enqueue(
                request.participant_id,
                request.prompt,
                idempotency_key=request.turn_id,
            )
        except ValueError as exc:
            return TurnResult(status="failed", error=str(exc), cost_units=0.0)
        return TurnResult(status="pending", request_id=task_id, cost_units=0.0)

    async def poll(self, request_id: str) -> TurnResult:
        try:
            status = self.transport.task_status(request_id, agent=self.participant_id)
        except KeyError:
            return _failed(request_id, "unknown manual task")
        if status == "expired":
            return _failed(request_id, "manual task expired before a response was submitted")
        if status != "complete":
            return TurnResult(status="pending", request_id=request_id, cost_units=0.0)
        try:
            raw = self.transport.result(request_id, agent=self.participant_id)
        except KeyError:
            return _failed(request_id, "unknown manual task")
        if not raw:
            return TurnResult(status="pending", request_id=request_id, cost_units=0.0)
        return TurnResult(
            status="complete",
            request_id=request_id,
            raw_text=raw,
            cost_units=self.cost_units,
        )


def resolve_cost_units(override: float | None = None) -> float:
    """Flat subscription cost. Default 0. A negative or non-finite value is rejected."""

    if override is None:
        raw = os.environ.get(_COST_ENV)
        if raw is None or raw.strip() == "":
            return 0.0
        try:
            value = float(raw)
        except ValueError as exc:
            raise ValueError(f"{_COST_ENV} must be a finite number >= 0") from exc
        return _finite_cost(value, _COST_ENV)
    if isinstance(override, bool) or not isinstance(override, (int, float)):
        raise ValueError("cost_units must be a finite number >= 0")
    return _finite_cost(float(override), "cost_units")


def _finite_cost(value: float, name: str) -> float:
    if value < 0 or value != value or value == float("inf"):
        raise ValueError(f"{name} must be a finite number >= 0")
    return value


def _failed(request_id: str, error: str) -> TurnResult:
    return TurnResult(status="failed", request_id=request_id, error=error, cost_units=0.0)
