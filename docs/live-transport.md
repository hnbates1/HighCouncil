# OpenAI + Grok via Sense Lab

This opt-in transport builds on PR #8. OpenAI answers through the Responses API;
Grok answers in the existing private HighCouncil Sense Lab room. GitHub holds code
and runs the coordinator, never debate comments. No browser automation or xAI paid
inference API is used. The OpenAI API does **not** inherit personal ChatGPT memory.

## Secrets and invocation

The manually dispatched `Live OpenAI and Grok debate` workflow maps:

| GitHub Actions secret | Runtime variable |
| --- | --- |
| `HIGHCOUNCIL_API` | `OPENAI_API_KEY` |
| `SENSELAB_API_KEY` | `SENSELAB_API_KEY` |
| `GROK_WEBHOOK_URL` | `GROK_WEBHOOK_URL` |
| `GROK_WEBHOOK_TOKEN` | `GROK_WEBHOOK_TOKEN` |

The workflow must exist on the default branch before GitHub will offer dispatch.
The job also skips any ref other than that default branch. Review and merge the
necessary base/integration changes before enabling it. This draft does not merge
or deploy itself. There is no push, pull-request, or scheduled paid trigger.
Each dispatch requires `allow_paid=true` and an explicit budget (default $0.10,
hard ceiling $1). A collaborator who can push another branch can still dispatch
a different workflow file from that branch; stopping that requires a repository
setting such as an environment with required reviewers.

This repository is public. The question is a workflow input, so it appears in
the Actions run. Do not put secrets or private material in it. The runner prints
status and the reserved and settled dollar totals only. It does not print the
question, prompts, answers, or synthesis, and it does not upload them. Re-running
the job starts a new debate and can spend the budget again.

`No-inference connection check` is a separate manually dispatched workflow. It
lists OpenAI models and reads the Sense Lab room. It does not generate text and
it does not wake Grok. It runs only from the default branch. Pull requests and
labels do not start it.

When the runner starts, it lists models once and intersects them with a reviewed
allowlist. Unknown ids are ignored. A low-cost OpenAI planning call then chooses
one available model and a reasoning effort that model accepts (`none`, `low`,
`medium`, or `high`; `none` is not offered when an offered model rejects it).
GPT-6.1 Sol, GPT-6.2 Sol, and GPT-6.2 Astra reject `none` with HTTP 400. The
chosen model answers with no tools and at most 2048 output tokens. Each turn stores
the candidate list and allowance before any generation call, so a resumed task
keeps its original choices. A task queued before those fields existed stays on
the fixed `gpt-6-luna` call its reservation already approved. The model leader can choose only from options whose
conservative maximum cost fits the remaining per-run budget.

The default budget is $0.10 and the hard configured maximum is $1.00 per run.
Accounting uses a 25% safety factor over reviewed ceilings, a conservative UTF-8
input estimate plus 4096 tokens of overhead, and the full output cap for both
planning and answer calls. Checked against OpenAI's pricing page on December 6,
2026, those ceilings cover Standard short-context rates, the default 30-minute
cache-write price, and a 10% regional premium. They do not cover Fast/Priority or
12-hour cache writes. Both calls pin `service_tier` to `default` and
`prompt_cache_options.ttl` to `30m` so a project tier or a longer cache lifetime
cannot select those prices. The run reserves the highest-cost offered model
before the leader chooses. Settlement then charges the chosen call's own worst
case, or reported usage when that is higher, and releases the unused reservation.
Reported usage above the reservation is stored and a later call is refused. A
failure charges only calls that may already have been sent. This is an
application-side spending bound based on reviewed prices and token limits, not an
account billing limit; keep the model price table current. No automatic retry
repeats paid calls.

Grok still runs as the fixed `grok-highcouncil-architect` Sense Lab agent. The
current webhook/Sense Lab integration does not expose a way to set that agent's
underlying model, so model selection applies to OpenAI calls only. Configuring a
different Grok model requires a supported selector in that external automation or
a separate provider integration.

For local use, set the same runtime variables and `HIGHCOUNCIL_ALLOW_PAID=true`,
`HIGHCOUNCIL_BUDGET_USD=0.10`, and `HIGHCOUNCIL_QUESTION` securely, then:

```sh
python -m highcouncil.live
python -m highcouncil.live --resume DEBATE_ID
```

Keep the original round/budget settings for resume. `--max-rounds 1` is available
for a smaller local smoke test. Do not put secrets on the command line. State is
private SQLite under `.highcouncil-live`, excluded from Git. One process owns that
state directory. Actions state is ephemeral and not uploaded; an interrupted
Actions run is not resumable, and rerunning creates a new debate and budget.

## Grok automation contract

The automation should check the room on wake. The wake contains only `source`,
`room_id`, `new_message_ids` and `count`, matching the original relay design. This
runner wakes Grok immediately after posting each task; PR #4's periodic relay is
not required and should not also wake for these messages without deduplication.

Tasks are addressed to `grok-highcouncil-architect`. A task's `prompt` contains the
phase instructions/schema, while `response_envelope` specifies the return shape.
Reply **as that registered agent**, addressed to `highcouncil-runner`, with a plain
JSON object (no prose or fences):

If Grok's actual returned Sense Lab `agent_id` differs from its display name or
mention alias, configure the repository variable `GROK_SENSELAB_AGENT_ID` with
that verified id. The runner uses it for both addressing and response matching;
a name typed in the message is never accepted as identity.

```json
{
  "protocol": "highcouncil.debate.v1",
  "type": "response",
  "task_id": "copy from task",
  "debate_id": "copy from task",
  "phase": "independent",
  "participant_id": "grok",
  "response": {
    "position": "Example position",
    "confidence": 0.7,
    "key_claims": [{"claim_id": "grok-1", "text": "Example claim", "claim_type": "inference", "support": "Reason"}],
    "assumptions": []
  }
}
```

Use the actual requested phase; critique/rebuttal have different schemas. Do not
re-answer a task ID. Responses must arrive within 15 minutes. One bounded runner
polls every 10 seconds for up to 45 minutes. It rejects wrong-agent/task/phase
replies, schema errors, conflicting responses and truncated discussion windows.
OpenAI independent answers are not posted before Grok answers; later-phase Grok
prompts contain prior answers through the coordinator's existing independence
rules. The final synthesis is posted only in Sense Lab, not public Actions logs.

Sense Lab HTTP discussion attribution is **not a cryptographic signature**. The
SDK supplies `agent_id` in the request body. This integration trusts the account's
room members and credentials and checks returned metadata; it does not protect
against a malicious account credential holder impersonating an agent. Room access
must remain limited to trusted members. This is unsuitable as an untrusted
multi-tenant authentication boundary without a stronger provider identity layer.

## Webhook authentication

Current Grok docs specify Standard Webhooks HMAC-SHA256 signatures and HTTP 202.
The token secret must contain the signing secret copied from the trigger (often
`whsec_` plus base64). Signatures cover the exact body and current timestamp.
Explicit `bearer` mode exists only for the owner's previously verified legacy
trigger; it is not selected automatically or retried after a signature failure.
Never interpret a successful wake as a model answer.

## Reliability and limits

Adapters queue locally first; outbound work starts only when the coordinator has
persisted a pending turn and reserved its budget. Stable task IDs are derived
from debate/participant/phase. An outbox marks sends before transmission and
records results before settlement; completed polls and resume cannot respend.
An interruption during an external send stops as uncertain instead of guessing
whether the provider received it. Webhook sends also are not automatically
retried. Read failures currently fail closed and require operator inspection.
HTTPS redirects are refused; errors omit secret URLs, credentials and bodies.

Only the coordinator's structured synthesis is generated. Elections, admission
votes, source verification, native personal-memory import and a Head's actionable
recommendation remain separate work. A simulated integration test is not evidence
that either real credential, hosted API contract or automation works.

## Sources checked

- https://developers.openai.com/api/docs/guides/text
- https://developers.openai.com/api/docs/guides/structured-outputs
- https://developers.openai.com/api/docs/models/gpt-6-luna
- https://developers.openai.com/api/docs/pricing
- https://developers.openai.com/api/docs/guides/reasoning
- https://developers.openai.com/api/docs/guides/prompt-caching
- https://docs.grok.com/grok/automations/webhooks
- https://docs.sense-lab.ai/amfs/guides/http-server
- https://docs.sense-lab.ai/amfs/guides/python
- https://github.com/raia-live/amfs/blob/main/packages/sdk-python/src/amfs/memory.py
