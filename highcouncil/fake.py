"""Deterministic, scriptable adapter for tests and the demo CLI."""

from collections.abc import Callable

from highcouncil.models import TurnRequest, TurnResult

Script = str | Callable[[TurnRequest], str]


class FakeAdapter:
    """Returns scripted JSON. Optionally reports pending before completing.

    ``pending_before_complete`` is how many times this adapter answers
    ``pending`` (across ``request_turn`` and ``poll``) before it returns the
    scripted body. The coordinator must keep the same adapter instance, or an
    equivalent transport with its own store, to poll a pending turn.
    """

    def __init__(
        self,
        participant_id: str,
        scripts: dict[str, Script],
        *,
        cost_units: float = 1.0,
        pending_before_complete: int = 0,
        log: list[tuple[str, str, str, str]] | None = None,
    ) -> None:
        if cost_units < 0:
            raise ValueError("cost_units must be >= 0")
        self.participant_id = participant_id
        self.scripts = scripts
        self.cost_units = cost_units
        self._pending_left = pending_before_complete
        self.calls: list[tuple[str, str, str, str]] = []
        self._log = log
        self._requests: dict[str, TurnRequest] = {}

    def estimate_cost(self, request: TurnRequest) -> float:
        return self.cost_units

    def _record(self, kind: str, request: TurnRequest) -> None:
        entry = (kind, request.participant_id, request.phase.value, request.prompt)
        self.calls.append(entry)
        if self._log is not None:
            self._log.append(entry)

    async def request_turn(self, request: TurnRequest) -> TurnResult:
        self._record("request", request)
        self._requests[request.turn_id] = request
        if self._pending_left > 0:
            self._pending_left -= 1
            return TurnResult(status="pending", request_id=request.turn_id, cost_units=0.0)
        return self._complete(request)

    async def poll(self, request_id: str) -> TurnResult:
        request = self._requests[request_id]
        self._record("poll", request)
        if self._pending_left > 0:
            self._pending_left -= 1
            return TurnResult(status="pending", request_id=request_id, cost_units=0.0)
        return self._complete(request)

    def _complete(self, request: TurnRequest) -> TurnResult:
        script = self.scripts[request.phase.value]
        raw = script(request) if callable(script) else script
        return TurnResult(
            status="complete",
            request_id=request.turn_id,
            raw_text=raw,
            cost_units=self.cost_units,
        )
