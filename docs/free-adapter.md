# Free OpenAI-compatible adapter

`FreeAdapter` in `highcouncil/adapters/free.py` is one `ParticipantAdapter`. Gemini, Ollama, Groq, and OpenRouter are provider configuration, not separate classes. The runner is `python -m highcouncil.free`. It reuses the outbox task id, the budget guard, and the redaction rules from the live transport. A call is queued locally first. The HTTP request starts only after the coordinator has stored the pending turn.

Checked 2026-12-06. This tree does not contain provider keys, and these notes are from the public docs below, not from a live call.

## Endpoints

| Provider | Base URL | Auth | Chat path |
| --- | --- | --- | --- |
| Gemini | `https://generativelanguage.googleapis.com/v1beta/openai/` | `Authorization: Bearer $GEMINI_API_KEY` | `/chat/completions` |
| Ollama local | `http://localhost:11434/v1/` | none on the local server (the OpenAI SDK sends a placeholder the server ignores) | `/chat/completions` |
| Groq | `https://api.groq.com/openai/v1` | `Authorization: Bearer $GROQ_API_KEY` | `/chat/completions` |
| OpenRouter | `https://openrouter.ai/api/v1` | `Authorization: Bearer $OPENROUTER_API_KEY` | `/chat/completions` |

Cloud base URLs are pinned in code. An environment variable cannot point Gemini, Groq, or OpenRouter at another host. Ollama's base URL comes from `OLLAMA_BASE_URL` (default `http://localhost:11434/v1`) and must be `http` or `https` on `localhost`, `127.0.0.1`, or `::1`, with path `/v1`. `https://ollama.com/v1` is Ollama's cloud API and is refused.

The response text is `choices[0].message.content`, which each provider's OpenAI-compatible docs show. `finish_reason` `length` is rejected. The phase JSON is then validated by the coordinator. A fallback does not change `participant_id`.

Shared request fields this adapter sends:

- `model`, `messages` (system plus the coordinator prompt as the user message). All four docs show this chat-completions shape.
- `max_tokens` 2048. Ollama lists `max_tokens`. Groq's API reference lists it and says it is deprecated in favor of `max_completion_tokens`. Gemini's compatibility page shows `chat.completions.create` and does not print `max_tokens` in the sample; it is sent anyway so every provider has the same output cap.
- `temperature` 0. Ollama lists `temperature`. Groq documents that 0 is converted to `1e-8`.
- `response_format: {"type": "json_object"}`. Ollama lists `response_format`. Gemini documents structured output through the OpenAI SDK's `response_format`. The prompt already contains the phase schema.
- `reasoning_effort` at the lowest level that model's docs allow. Ollama and `gemini-2.5-flash-lite` send `"none"` (2.5 can turn thinking off). `gemini-3.8-flash` sends `"low"`: the thinking page says `minimal` is not supported on that id and the default is medium. `gemini-3.6-flash`, `gemini-3.5-flash-lite`, and `gemini-3.1-flash-lite` send `"minimal"`. Gemini 3 and 4 cannot turn thinking off. Ollama's page says `"none"` requests thinking off for boolean thinking models.

No `tools`, no `stream`, and no OpenRouter `models` array. OpenRouter documents that a `models` fallback list is billed at each model's own price, including a paid model after a `:free` one.

## Allowlist

`estimate_cost` returns `0` only after the model is on the allowlist. The coordinator's budget guard still runs. A model that is not listed raises, and no HTTP call is made. Reported token usage does not change the ledger: a free call stays at 0. The allowlist is the control that stops a paid model, not a price calculation. Re-check the pricing pages before relying on this later. If a listed model starts costing money, this ledger will not show it.

Gemini ids whose **standard** tier the pricing page lists as "Free of charge" for both input and output, checked 2026-12-06:

- `gemini-3.8-flash` (default, `GEMINI_MODEL`)
- `gemini-3.5-flash-lite` (default second Actions model, `GEMINI_FALLBACK_MODEL`)
- `gemini-3.6-flash`
- `gemini-3.1-flash-lite`
- `gemini-2.5-flash-lite` (not a default; see below)

`gemini-2.5-flash` and `gemini-2.5-pro` still show a free standard tier on the pricing page. The deprecations page lists a shutdown date of 2026-12-01 for both. From that date `gemini-2.5-flash` routes to `gemini-3.5-flash-lite` and `gemini-2.5-pro` routes to `gemini-3.8-flash`. Those two ids are refused before any HTTP call, so a turn is not stored under a model that did not answer and `reasoning_effort: "none"` is not sent to a Gemini 3 route. Configuring either id raises `ValueError` naming the id, the shutdown date, and the documented replacement. The runner prints the generic configuration line and does not echo the env value.

`gemini-2.5-flash-lite` has no shutdown date. The models page says it is not deprecated and limits it to projects that have used a Gemini 2.5 model. It stays on the allowlist because the standard tier is still free. A project without that access gets an HTTP error for that id; the runner does not retry it.

`gemini-4-hydrogen` appears in the OpenAI-compatibility examples. That page does not say it is free, and the pricing page's free-tier tables checked on this date did not list it. It is refused.

Ollama's built-in id is `qwen3.5:9b` (`OLLAMA_MODEL`). `HIGHCOUNCIL_OLLAMA_ALLOWLIST` may add more local ids. It cannot add a cloud model, and the host must still be loopback. A loopback server does not bill an API.

OpenRouter is allowed only for the exact id `openrouter/free` or an id of the form `author/model:free`. `openrouter/free` is the documented free-model router. Other $0 catalog rows that do not use `:free` are refused, because OpenRouter says some of those still require a funded account.

Groq's allowlist is empty. On this date the models page lists a non-zero price for every chat model shown there (for example `openai/gpt-oss-20b` at $0.17 / $0.36 per million tokens). The billing FAQ describes a Free tier you can downgrade to so usage-based charges stop, and the rate-limits page shows `Retry-After` on HTTP 429, but neither page names a chat model whose price is $0. A configured Groq model is refused and not called. The request builder is covered by tests with a stand-in id that is not in the production allowlist.

## Gemini unpaid tier and private material

Google's Gemini API Additional Terms, effective 2026-03-23, say that unpaid services include the unpaid quota on the Gemini API, and:

> When you use Unpaid Services, including, for example, Google AI Studio and the unpaid quota on Gemini API, Google uses the content you submit to the Services and any generated responses to provide, improve, and develop Google products and services and machine learning technologies, including Google's enterprise features, products, and services, consistent with our Privacy Policy.

Human reviewers may read, annotate, and process API input and output. The terms say not to submit sensitive, confidential, or personal information to unpaid services. The same terms say that in the European Economic Area, Switzerland, and the United Kingdom, the paid-service data-use rules apply to unpaid quota as well. The pricing page marks "Used to improve our products" as Yes on the free tier of the models above. The runner does not try to detect the caller's region. It treats every Gemini call as unpaid-tier data unless the private marker blocks the call.

The runner will not send a prompt to Gemini, Groq, or OpenRouter when either of these is set:

- environment variable `HIGHCOUNCIL_PRIVATE=true`
- the prompt contains the marker `<<<HIGHCOUNCIL_PRIVATE>>>`

Ollama on loopback may still answer, and the transcript records that cloud providers were skipped. If every configured provider is a cloud provider, the turn fails before any call. Do not put private material in a GitHub Actions question: the input is visible on the run, and the Actions roster sends it to Gemini.

## Fallback

`HIGHCOUNCIL_FREE_ORDER` defaults to `gemini,ollama,groq,openrouter`. Each seat's own model is first. The rest of that list, skipping providers with no key and skipping duplicates, is the fallback chain. The chain is at most four providers. A provider is not tried twice for the same turn.

A fallback switch is stored on the turn as `attribution`, for example `provider=ollama model=qwen3.5:9b fallback_from=gemini/gemini-3.8-flash`. A cloud provider skipped because the prompt is private is marked `fallback_from=gemini/gemini-3.8-flash(private)`. The participant id and label stay the same. Synthesis copies those lines into `uncertainty` and states that the model is not a new participant. The runner prints the attribution line and does not print the prompt or the answer.

## Limits

- Keys are read from the environment and passed as `Authorization` headers. They are not written to the outbox, the debate database, or the process output. Errors are passed through `net.redact`.
- `HIGHCOUNCIL_FREE_CALL_CAP` defaults to 24 HTTP attempts for the whole run (ceiling 64), shared by both seats. Hitting it fails the turn.
- Each provider waits at least 2 seconds between calls from this process. That floor is ours; it is not a quota copied from a provider page. On HTTP 429 the adapter sleeps `Retry-After` when that value is a non-negative number of seconds no greater than 30, then retries. A missing or unparsable `Retry-After` uses 2, then 4 seconds. At most three attempts are made for a 429. A larger `Retry-After` blocks that provider for the rest of the run instead of sleeping. Groq documents `retry-after` in seconds on 429.
- Timeouts, connection failures, and other HTTP statuses are not retried on the same provider. The outbox has already claimed the send; an interruption fails the task as uncertain rather than sending it again.
- Per-call timeout is 60 seconds. Output cap is 2048 tokens. Prompts over 100 KB are refused.
- The runner resumes at most 8 times and caps the debate at 12 turns. That covers three phases for two seats. It does not poll forever.
- Thinking tokens count toward `max_tokens`. The thinking page says that if the model hits that cap while reasoning, the response is truncated or empty. `gemini-3.8-flash` defaults to medium when `reasoning_effort` is omitted, so the request sends `low`, the lowest level that page lists for it. The other allowlisted Gemini 3 ids send `minimal`. `gemini-2.5-flash-lite` sends `none`. The deprecations page, checked 2026-12-06, shuts down `gemini-2.5-flash` and `gemini-2.5-pro` on 2026-12-01 by routing those ids. The allowlist rejects them before any HTTP call. `gemini-2.5-flash-lite` is not deprecated.

## Rosters

`HIGHCOUNCIL_FREE_ROSTER=local` (default) needs `GEMINI_API_KEY` and a loopback Ollama model. Seats are `gemini` and `ollama`.

`HIGHCOUNCIL_FREE_ROSTER=actions` needs `GEMINI_API_KEY` and two different allowlisted Gemini models. Seats are `gemini` and `gemini-lite`. Ollama is omitted because GitHub-hosted runners do not have it. Groq and OpenRouter are included only when that key is present and the model is allowlisted. The workflow below sets neither key.

```sh
export GEMINI_API_KEY=...   # from the environment, not the shell history if you can avoid it
export HIGHCOUNCIL_QUESTION='Which tradeoff should the record keep?'
python -m highcouncil.free --max-rounds 1
python -m highcouncil.free --resume DEBATE_ID --max-rounds 1
```

State is private SQLite under `.highcouncil-free`. One process holds that directory. The runner prints status, a zero spend line, and attribution. It does not print the question, prompts, or answers.

## GitHub Actions

`.github/workflows/free-debate.yml` matches the live workflow's guard: `workflow_dispatch` only, `contents: read`, the job runs only on the default branch, and the checkout and setup-python actions are pinned to the same commit SHAs as `live-debate.yml`. The Gemini key is `secrets.GEMINI_API_KEY`. There is no pull-request or schedule trigger. The workflow file has to be on the default branch before GitHub will offer dispatch. This draft does not merge itself.

Ollama is not started in Actions. Run it locally with the `local` roster.

## Sources

- https://ai.google.dev/gemini-api/docs/models
- https://ai.google.dev/gemini-api/docs/deprecations
- https://ai.google.dev/gemini-api/docs/pricing
- https://ai.google.dev/gemini-api/docs/openai
- https://ai.google.dev/gemini-api/docs/thinking
- https://ai.google.dev/gemini-api/terms
- https://docs.ollama.com/api/openai-compatibility
- https://docs.ollama.com/api/introduction
- https://console.groq.com/docs/openai
- https://console.groq.com/docs/api-reference
- https://console.groq.com/docs/models
- https://console.groq.com/docs/rate-limits
- https://console.groq.com/docs/billing-faqs
- https://openrouter.ai/docs/guides/features/compatibility
- https://openrouter.ai/docs/guides/routing/model-variants/free
