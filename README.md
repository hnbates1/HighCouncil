# HighCouncil

HighCouncil runs a structured debate between independent participants. Each one answers before seeing the others, then critiques, then rebuts or revises. The synthesis keeps unresolved disagreements, minority positions, uncertainty, and the claims each participant made. It does not pick a winner by vote.

v0 is a local Python package. The default demo uses scripted participants. A human can also relay ChatGPT and Grok subscriptions through the manual queue (`docs/manual-transport.md`). SQLite is the source of truth. The separately opted-in [live transport](docs/live-transport.md) connects the OpenAI Responses API to a Grok automation through Sense Lab, with a bounded API budget. The [free adapter](docs/free-adapter.md) is a separate opt-in runner for allowlisted no-cost providers (Gemini's OpenAI-compatible endpoint, loopback Ollama, and optional Groq or OpenRouter entries). Fake and manual modes still make no model calls.

Supported platforms are Linux, macOS, and Windows. Tested Python versions are 3.12 and 3.14 (`requires-python` is `>=3.12`). There is no shell script. The entry point is `python -m highcouncil`, which works in Git Bash, PowerShell, and a Unix shell. Database files are private to the current user: mode 0600 on Linux and macOS, and a protected DACL for that user on Windows. SQLite does the file locking. The process does not use `fcntl`, `msvcrt`, or POSIX signals.

The repository license is not decided. This tree does not add one.

## Run the demo

```bash
python -m pip install -e ".[dev]"
python -m highcouncil debate "Which civilization would prevail?" --fake
```

Useful environment variables (see `.env.example`):

- `HIGHCOUNCIL_DB` — SQLite file. Default `highcouncil.db`.
- `HIGHCOUNCIL_MAX_ROUNDS` — 1 to 3. Default 3.
- `HIGHCOUNCIL_MAX_TURNS` — 1 to 64. Default 24.
- `HIGHCOUNCIL_BUDGET_UNITS` — abstract cost ceiling. Default 100.

Flags `--max-rounds`, `--max-turns`, `--budget-units`, and `--db` override those variables. Fake and manual modes do not read provider API keys. The separate live runner uses the credentials and dollar budget described in `docs/live-transport.md`. The free runner is `python -m highcouncil.free`; its environment variables are in `docs/free-adapter.md`.

## Manual debate

`python -m highcouncil debate "Which civilization would prevail?" --manual` queues prompts for participants labelled `chatgpt` and `grok`. You paste each prompt into that subscription and submit the JSON back. The steps, the token check, and the limits are in `docs/manual-transport.md`. `HIGHCOUNCIL_TRANSPORT_TOKEN` must be set or the manual command fails closed. Do not commit that token.

`python -m highcouncil debate` exit codes, on every OS:

- `0` — the debate completed
- `1` — usage, authentication, or a runtime error, including a database that could not be made private
- `2` — the turn cap or the cost budget stopped the debate
- `3` — waiting for a person to submit an answer

## Tests

```bash
python -m pytest -q
python -m ruff check .
python -m ruff format --check .
python scripts/scan_secrets.py
```

## Layout

- `highcouncil/coordinator.py` — protocol, limits, budget, resume
- `highcouncil/models.py` — questions, participants, turns, rounds, synthesis
- `highcouncil/adapter.py` — transport interface
- `highcouncil/adapters/manual.py` — subscription queue adapter
- `highcouncil/adapters/free.py` — allowlisted free OpenAI-compatible adapter
- `highcouncil/free.py` — opt-in runner for that adapter
- `highcouncil/fake.py` — deterministic adapter
- `highcouncil/store.py` — SQLAlchemy / SQLite
- `highcouncil/knowledge.py` — `KnowledgeSink` and the null default
- `docs/adr/0001-transport-agnostic-coordinator.md` — the v0 decision
