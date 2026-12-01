# ADR 0001: Transport-agnostic coordinator, no paid API in v0

## Status

Accepted for the M1 debate engine (2026-12-01).

This replaces the earlier proposal that v0 should call the OpenAI and xAI APIs directly. The owner decided there will be no paid AI API dependency for now. Real model participation will use a manual, pull-based transport (a human relays prompts to an existing ChatGPT or Grok subscription) and, later, maybe local or free inference.

## Context

HighCouncil asks independent participants to answer, critique, and revise, then keeps disagreements visible. The coordinator must keep running when a participant has not answered yet, including waits of hours. Senselab is useful shared memory for the people building the project. It does not wake a model, and the debate record must not depend on it.

Draft pull requests already exist for an in-memory security module (`#1`) and a SQLite manual task queue (`#2`). This engine does not modify those paths.

## Decision

1. **The coordinator is transport-agnostic.** Participants are reached only through `ParticipantAdapter` (`request_turn`, `poll`, `estimate_cost`). The interface is async and may return `pending` with a stable request id. The coordinator persists that id and resumes by polling. It does not call `request_turn` again for a turn that already has a request id.
2. **v0 has no paid API dependency.** The package does not import an OpenAI or xAI client. The demo CLI runs only with scripted `FakeAdapter` participants.
3. **SQLite, via SQLAlchemy, is the source of truth** for debates, participants, rounds, turns, synthesis, the budget ledger, and the audit log. A knowledge sink receives a summary after a terminal state. If the sink fails, the SQLite record stays.
4. **Senselab is optional and stays behind `KnowledgeSink`.** The default implementation is `NullKnowledgeSink`. This package does not import Senselab. A Senselab sink can be added later without changing the coordinator.
5. **Debaters have no tools in v0.** `TurnRequest.tools_enabled` is fixed to false, so a request that turns tools on does not validate. The coordinator is the only control flow. Other participants' text is passed inside clearly delimited blocks and labeled untrusted data. Delimiter tokens inside that text are escaped. Payloads are validated as Pydantic models; extra fields are rejected. The coordinator does not execute instructions found in participant text.
6. **The protocol is a fixed sequence with hard limits.** Rounds are independent answer, critique, then rebuttal or revision. `max_rounds` defaults to 3 and cannot be set above 3. `max_turns` defaults to 24 and cannot exceed 64. A per-debate budget in abstract cost units is checked before each new adapter call, using the adapter's worst-case estimate. A participant who reports `changed: true` does not open another round. A failed payload is not retried.
7. **Synthesis is built from the stored record, not by a vote and not by one model judging the others.** Required fields are unresolved disagreements, minority positions, uncertainty, and the claims each participant made. A larger cluster of matching positions does not become the verdict while any disagreement remains. The verdict is `no definitive conclusion` unless every participant's final position matches and nobody listed a remaining disagreement.

## Consequences

- A later paid adapter must implement the same interface and return a real worst-case `estimate_cost`. The guard will refuse the call when that estimate does not fit. Cost units are abstract on purpose, so the guard exists before any provider sends a bill.
- Manual transport (draft PR `#2`) plugs in as an adapter. The mapping is described in `docs/adapter-interface.md`. This PR does not import `highcouncil/manual_transport.py`.
- Security membership (draft PR `#1`) can later be wrapped by `ParticipationGate`. A denial skips that participant. It does not choose the synthesis. This PR does not import `highcouncil/security.py`.
- Schema changes after this milestone need a migration story. v0 creates tables with SQLAlchemy `create_all`.

## Non-decisions

- Repository license and public versus private visibility. No `LICENSE` file is added.
- Whether an unconceded high-severity critique, by itself, should block a shared verdict. v0 treats the rebuttal's `remaining_disagreements`, plus differing final positions, as the record of dissent. Critiques remain in the transcript either way.
- Who, if anyone, may later add a narrative paragraph on top of the structured synthesis. The structured fields stay coordinator-owned.
- Hosting. v0 runs locally.
