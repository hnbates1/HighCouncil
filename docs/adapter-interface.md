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

PR [#2](https://github.com/hnbates1/HighCouncil/pull/2) adds `ManualTransport` in `highcouncil/manual_transport.py`. That class is a SQLite queue (`enqueue`, `pending`, `export_prompt`, `submit`, `result`). It is not this interface. `highcouncil.adapters.manual.ManualTransportAdapter` is the wrapper. The coordinator does not import the queue; only the adapter and the manual CLI do. The wrapper implements `ParticipantAdapter` as follows.

1. `request_turn` calls `ManualTransport.enqueue(agent=request.participant_id, prompt=request.prompt)` and returns `status="pending"` with `request_id` set to the task id `enqueue` returns. Do not wait for the human.
2. The human keeps using `export_prompt` and `submit`. `submit` expects `{"task_id": "...", "response": "<phase JSON>"}`. The inner `response` string is the phase object, not a second envelope. `export_prompt` already tells the model that task content is untrusted; the coordinator has also delimited other participants' text.
3. `poll` reads `task_status` for that participant, then `result` once the task is complete. Pending stays pending. An expired task is `failed`. A completed string becomes `raw_text`. The coordinator validates it. Prose that is not the phase JSON fails the turn once.
4. Keep the manual queue's SQLite file separate from the debate database (`HIGHCOUNCIL_DB`). The debate row stores `request_id`. The queue stores the prompt and the pasted answer.
5. `estimate_cost` should read a flat cost, suggested env `HIGHCOUNCIL_MANUAL_COST_UNITS`, default `0`. The budget guard still runs. A later paid adapter returns a worst-case token estimate instead of 0.
6. `result()` is coordinator-only in the queue's own comments. The wrapper must not call `result` for one participant while building another participant's independent prompt. The coordinator already avoids that: independent prompts are built with no peer text, and `result` is only needed inside `poll` for the turn being resumed.

`enqueue` accepts `idempotency_key`. The adapter passes the coordinator's `turn_id`, so a retry of the same turn returns the original task id and does not insert another row. The coordinator still allocates that id in memory and saves the turn only after `request_turn` returns. A crash in that window resumes with a new turn id, so this key does not close that particular gap.

`submit` raises `ValueError` for a bad envelope, including invalid JSON and a markdown fence that does not contain JSON. The task stays pending so the human can paste again. A repeated idempotency key returns the original response and does not write a second row. The coordinator still fails a turn once when the stored response string is not the phase model.
