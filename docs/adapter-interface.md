# Participant adapter

The coordinator talks to participants only through `highcouncil.adapter.ParticipantAdapter`.

```text
estimate_cost(request) -> float          # worst case, abstract units, checked first
request_turn(request) -> TurnResult      # return promptly; pending is allowed
poll(request_id) -> TurnResult           # pending again, or the finished text
```

`TurnResult.status` is `complete`, `pending`, or `failed`.

- `pending` must include a stable `request_id`. The coordinator stores it on the turn row and later calls `poll`. It does not call `request_turn` again for that turn.
- `complete` must put the phase JSON in `raw_text`. The phase is `independent`, `critique`, or `rebuttal`. The models are `IndependentAnswer`, `Critique`, and `Rebuttal` in `highcouncil.models`. A single ```json fence is stripped. Any other shape fails the turn once. There is no retry loop.
- `cost_units` is the actual abstract cost. A negative number is ignored in favor of the estimate. `estimate_cost` must be greater than or equal to zero.
- `TurnRequest.tools_enabled` is always false. Debaters have no tools in v0.

Other participants' text is already wrapped in `<<<UNTRUSTED_PARTICIPANT_CONTENT ...>>>` inside `request.prompt`. The adapter should pass that prompt through unchanged.

## How draft PR #2 should plug in

PR [#2](https://github.com/hnbates1/HighCouncil/pull/2) adds `ManualTransport` in `highcouncil/manual_transport.py`. That class is a SQLite queue (`enqueue`, `pending`, `export_prompt`, `submit`, `result`). It is not this interface, and this branch does not import it. After both land, a thin wrapper (suggested path `highcouncil/adapters/manual.py`, not part of either PR yet) should implement `ParticipantAdapter` as follows.

1. `request_turn` calls `ManualTransport.enqueue(agent=request.participant_id, prompt=request.prompt)` and returns `status="pending"` with `request_id` set to the task id `enqueue` returns. Do not wait for the human.
2. The human keeps using `export_prompt` and `submit`. `submit` expects `{"task_id": "...", "response": "<phase JSON>"}`. The inner `response` string is the phase object, not a second envelope. `export_prompt` already tells the model that task content is untrusted; the coordinator has also delimited other participants' text.
3. `poll` calls `ManualTransport.result(request_id)`. `None` means still pending. A string means `status="complete"` and `raw_text` is that string. The coordinator validates it. Prose that is not the phase JSON fails the turn.
4. Keep the manual queue's SQLite file separate from the debate database (`HIGHCOUNCIL_DB`). The debate row stores `request_id`. The queue stores the prompt and the pasted answer.
5. `estimate_cost` should read a flat cost, suggested env `HIGHCOUNCIL_MANUAL_COST_UNITS`, default `0`. The budget guard still runs. A later paid adapter returns a worst-case token estimate instead of 0.
6. `result()` is coordinator-only in the queue's own comments. The wrapper must not call `result` for one participant while building another participant's independent prompt. The coordinator already avoids that: independent prompts are built with no peer text, and `result` is only needed inside `poll` for the turn being resumed.

`enqueue` always allocates a new task id. The coordinator will not call it twice for a turn it has already saved. A crash in the window between `enqueue` returning and the turn row committing can create a duplicate task on a later retry. A follow-up on PR #2 should accept a caller-supplied idempotency key (the coordinator's `turn_id`) so that retry reuses the same task.

`submit` raises `json.JSONDecodeError` for malformed envelopes, and `ValueError` for schema mistakes. The wrapper should treat both as a failed turn, not as a second enqueue.
