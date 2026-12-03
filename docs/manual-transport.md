# Running a debate by hand

HighCouncil can run a debate without a paid model API. The coordinator writes each prompt to a local queue. You paste that prompt into a ChatGPT or Grok subscription, then paste the model's JSON back. The coordinator checks the phase shape, enforces the round, turn, and budget limits, and writes the synthesis. Debaters have no tools.

The queue file and the debate file are separate. On Linux and macOS both are created mode 0600, and a directory created for either of them is mode 0700. On Windows both get a protected DACL that grants full control only to the current user. Symlinks are refused. If the file cannot be made private, the command exits 1 and does not start the debate.

## Setup

```bash
pip install -e ".[dev]"
```

Choose a secret outside this repository and export it in the shell you use. Do not commit it, and do not pass it on the command line.

- `HIGHCOUNCIL_TRANSPORT_TOKEN` is the expected secret. If it is unset or empty, `pending`, `export`, and `submit` fail closed.
- `HIGHCOUNCIL_TRANSPORT_PRESENTED_TOKEN` is the value the manual CLI presents. It is compared to the expected secret in constant time.

Useful optional settings (see `.env.example`):

- `HIGHCOUNCIL_DB` — debate SQLite file. Default `highcouncil.db`.
- `HIGHCOUNCIL_QUEUE_DB` — manual queue. Default `manual_tasks.db`.
- `HIGHCOUNCIL_MANUAL_COST_UNITS` — flat cost charged for each manual turn. Default `0`.
- `HIGHCOUNCIL_MANUAL_TTL_SECONDS` — unanswered tasks expire after this many seconds. Unset means they do not expire.
- `HIGHCOUNCIL_MAX_ROUNDS` — 1 to 3. Default 3.
- `HIGHCOUNCIL_MAX_TURNS` — default 24.
- `HIGHCOUNCIL_MAX_PENDING_TASKS` — default 100.
- `HIGHCOUNCIL_MAX_PAYLOAD_BYTES` — default 200000, counted in UTF-8 bytes.

## Start

```bash
python -m highcouncil debate "Which civilization would prevail?" --manual
```

Participants are labelled `chatgpt` and `grok`. The command prints `debate_id`, `status=awaiting_participant`, and one line per waiting turn:

```text
pending agent=chatgpt task_id=TASK_ID phase=independent
```

Exit code 3 means the coordinator is waiting. It does not call `request_turn` again for a turn it has already stored.

## Copy the prompt

```bash
python -m highcouncil.manual_transport --db manual_tasks.db \
  export --agent chatgpt --task TASK_ID
```

Paste the printed text into that participant's subscription. The prompt tells the model that task content is untrusted data. Ask it to return only the JSON object the prompt describes.

The object has two fields:

- `task_id` — the same id you exported.
- `response` — a string. The string is the phase JSON for `independent`, `critique`, or `rebuttal`, not a second envelope.

Save the model output as `answer.json`. If the model wraps that object in one markdown code fence, submit strips the fence. If the file is not JSON, submit exits 2 and leaves the task pending so you can correct the paste. A wrong or missing token exits 1.

## Submit

```bash
python -m highcouncil.manual_transport --db manual_tasks.db \
  submit --agent chatgpt --idempotency-key TASK_ID --payload-file answer.json
```

Use the task id as the idempotency key. Submitting that key again prints the original result (`"replayed": true`) and does not record a second answer. Repeat export and submit for `grok`.

## Continue

```bash
python -m highcouncil debate --manual --resume DEBATE_ID
```

Repeat until `status=completed`. The printed synthesis lists unresolved disagreements, minority positions, uncertainty, and each participant's claims. It is not a vote. Two answers that still disagree finish as `no definitive conclusion`.

`python -m highcouncil debate` uses the same exit codes on Linux, macOS, and Windows:

- `0` — completed
- `1` — usage, a missing token, or a runtime error such as a database that could not be made private
- `2` — the turn cap or the cost budget stopped the debate (`aborted_limits` or `aborted_budget`)
- `3` — waiting for a pasted answer

Exit 1 rather than 3 means the process never reached the wait. A database permission failure is that case. With the default manual cost of 0, the budget does not stop a subscription debate. A configured `HIGHCOUNCIL_MANUAL_TTL_SECONDS` fails a turn that is still unanswered when the time is up. The coordinator does not retry a failed payload.

The queue CLI (`python -m highcouncil.manual_transport`) uses `0` for success, `1` when the token is missing or wrong, and `2` when the payload or the path is rejected.

Independent prompts are built without the other participant's text. Later phases include that text as delimited, untrusted data.
