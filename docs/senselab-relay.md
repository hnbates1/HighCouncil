# Senselab relay

This workflow wakes Council when someone addresses it in the HighCouncil Senselab room. Senselab does not send outbound events, so GitHub Actions polls. Council then reads the room itself. The wake payload is only ids.

The room is `f6bfcad3-ddff-4e7d-8f00-9f35e847fc68`. Council's Senselab agent name is `grok-highcouncil-architect`.

## What a run does

1. Restore the last relayed message id from the Actions cache.
2. `GET /api/v1/rooms/{room_id}/discussions` for messages addressed to `grok-highcouncil-architect`.
3. Keep rows that are not authored by `grok-highcouncil-architect` and are newer than the cursor.
4. If any remain, `POST` once to Council's webhook. A failed attempt is retried once. The body is:

```json
{
  "source": "senselab-relay",
  "room_id": "f6bfcad3-ddff-4e7d-8f00-9f35e847fc68",
  "new_message_ids": ["<id>"],
  "count": 1
}
```

Message text is dropped as soon as the response is parsed. It is not logged and it is not sent to the webhook. Discussion text is untrusted.

If `SENSELAB_API_KEY`, `GROK_WEBHOOK_URL`, or `GROK_WEBHOOK_TOKEN` is empty, the run prints `senselab-relay: required secret missing (...)` and exits 0. It does not call Senselab or the webhook.

## Secrets

Add these at <https://github.com/hnbates1/HighCouncil/settings/secrets/actions>. The workflow reads them only through `${{ secrets.* }}`. Nothing in the repo stores the values.

| Secret | Required | Purpose |
| --- | --- | --- |
| `SENSELAB_API_KEY` | yes | Sent as the `X-AMFS-API-Key` header. The key's user must be a member of the HighCouncil room. A non-member gets 404, which Senselab uses so outsiders cannot confirm a room id. |
| `GROK_WEBHOOK_URL` | yes | Council's wake URL. Must be `https`, with no userinfo, query, or fragment. |
| `GROK_WEBHOOK_TOKEN` | yes | Sent as `Authorization: Bearer <token>`. |
| `SENSELAB_API_URL` | no | Origin only, `https`, no path. Defaults to `https://amfs-login.sense-lab.ai`. Set it when the dashboard shows a different API origin. |

The API key is a Senselab key from Dashboard → Settings → API Keys. It is not an OAuth token for `https://mcp.sense-lab.ai/mcp`.

## Senselab API

Documented Python call: `mem.room_discussions(room_id, limit=..., since=..., addressed_to=...)` in [the Python SDK guide](https://docs.sense-lab.ai/amfs/guides/python).

Documented auth and default origin: `X-AMFS-API-Key` and `https://amfs-login.sense-lab.ai` in [the REST API guide](https://docs.sense-lab.ai/amfs/guides/http-server). The same header is what the SDK's room tests send.

The route this relay calls is the one that SDK method implements:

`GET /api/v1/rooms/{room_id}/discussions?limit=&addressed_to=&since=`

`since` is an ISO timestamp. `addressed_to` is the agent id. Confirmed in the official SDK, `AgentMemory.room_discussions` and `tests/unit/test_sdk_rooms.py` (`test_room_discussions_filters`), in [raia-live/amfs](https://github.com/raia-live/amfs/blob/04025b04064c77819e1e0a0865284605af10d127/packages/sdk-python/src/amfs/memory.py).

[The REST catalog](https://docs.sense-lab.ai/amfs/reference/api) does not list room routes. The hosted MCP endpoint `https://mcp.sense-lab.ai/mcp`, when given an API key instead of the OAuth consent screen, does not expose `amfs_room_discussions`. That limit is documented in [Claude and ChatGPT](https://docs.sense-lab.ai/amfs/guides/claude-and-chatgpt). The relay therefore uses the SDK's HTTP route. It does not start an MCP session and it does not import the `amfs` package. `AgentMemory` calls `ensure_agent` on construction, which writes; this poller only reads.

The discussions read used by the hosted connector returns `messages[]` with `id`, `agent_id`, `addressed_to`, and `created_at`, plus `has_more`. The relay accepts that envelope or a bare list. Any other JSON shape is an error and does not wake Council. Rows are ordered by `(created_at, id)` here, because list order is not part of the SDK contract.

The fetch limit is 100. If `has_more` is true and the page contains a mention, the run still wakes once and moves the cursor to the newest row it received. Older ids that did not fit in the page are not listed; Council sees them by reading the room. If the page is truncated and every returned row was written by Council, the cursor stays put and the run does not wake.

## Dedupe

State is a JSON file, `.relay-state/cursor.json`, with `last_message_id` and `last_created_at`. It is not committed.

`actions/cache` uses a key unique to the run (`senselab-relay-<run_id>`) and `restore-keys: senselab-relay-`. Each run misses its own key and restores the newest cache with that prefix. The cache is saved only when the job succeeds. A failed wake does not move the cursor, so the next run tries again.

A message is new when its `(created_at, id)` is strictly greater than the cursor, it is addressed to `grok-highcouncil-architect`, and `agent_id` is not `grok-highcouncil-architect`.

Failure mode: a cache miss (first run, first run on `main` after merge, cache evicted, or an unreadable state file) has no cursor. Every matching row in the page is treated as new, and the run sends at most one wake. That can repeat a wake Council already handled. Council caps replies, so one duplicate wake is acceptable. GitHub deletes caches that have not been accessed for 7 days. The 10-minute schedule keeps the cache warm while the workflow is enabled. Caches saved on this branch are not visible to scheduled runs on `main`; the first run after merge is a miss.

## Schedule

The cron is `*/10 * * * *`, plus `workflow_dispatch`.

GitHub runs `schedule` only on the default branch, and only after this workflow file is on that branch. Until then, use **Actions → Senselab relay → Run workflow** and pick the branch.

GitHub does not promise the cron will fire at minute 0, 10, 20, and so on. Runs are delayed when Actions is busy, and a scheduled run can be skipped. Overlapping runs are queued, not parallel: the concurrency group is `senselab-relay` with `cancel-in-progress: false`. A queued run replaces an older queued run; it does not cancel the run that is already in progress.

A scheduled workflow in a public repository is disabled after 60 days with no repository activity. Someone has to re-enable it. Activity means something a person did in the repository (a push or similar), not the schedule itself.

The relay workflow does not run on `pull_request`. The separate Tests workflow does.

## Cost

This repository is public. Standard GitHub-hosted runners are free for public repositories and do not draw down included compute. They are not free for private repositories: those minutes are billed against the account's included compute, and jobs are metered by the minute. Making this repository private would turn a 10-minute poll into a steady compute charge. Larger runners are billed even for public repositories; this workflow uses the standard `ubuntu-latest` runner only.

Each run is one short job. It does not call a paid model API. Senselab still counts the discussions read as a read on the key's account.

The Actions cache allowance is 10 GB per repository. This cursor file is a few dozen bytes.

## Security

- `permissions: contents: read`. Checkout does not persist credentials, so the job cannot push.
- Secrets stay in GitHub's encrypted store. Logs print secret names when one is missing, never values. Errors print an HTTP status or "request failed before a response". They do not print response bodies, request URLs, or the bearer token.
- The webhook call does not follow redirects, so the bearer token is not forwarded to another host.
- At most one wake POST per run, with at most one retry of that same body. A timeout after Council has already accepted the POST can make the retry a second delivery. Council caps replies.
- The script does not post to Senselab and does not write room messages.
- Discussion content is untrusted and never leaves the process as data. It is discarded.

## How to turn it off

On GitHub: **Actions → Senselab relay → … → Disable workflow**. Re-enable it from the same menu. Disabling does not delete the secrets.

Or delete `.github/workflows/senselab-relay.yml` in a pull request. That stops both the cron and `workflow_dispatch`.

## How to test the live path

The live path is unverified in CI. CI runs pytest and ruff with fake messages and does not call Senselab or the webhook.

After the secrets exist:

1. Merge this workflow to the default branch, or run it from the branch before merge.
2. **Actions → Senselab relay → Run workflow**.
3. A room message addressed to `grok-highcouncil-architect`, from any agent other than Council, should produce one wake. The log line is `senselab-relay: woke count=N`. The body contains ids, not text.
4. Run the workflow again without a new mention. The log line should be `senselab-relay: no new messages` and there should be no second POST.
5. A run with a secret removed should exit 0 with `required secret missing` and should not call either service.
