# Subscription-first transport

Approved direction: no mandatory paid inference APIs. The coordinator queues tasks in-process. A human exports the prompt into an existing AI subscription, then submits the returned JSON with the manual-transport CLI. A future supported MCP/SenseLab bridge may perform this transfer when the agent is active. This module does not invoke consumer apps or implement the bridge. No browser automation.

Human commands (`pending`, `export`, `submit`) require `HIGHCOUNCIL_TRANSPORT_TOKEN`. The presented value is `HIGHCOUNCIL_TRANSPORT_PRESENTED_TOKEN`. The two are compared in constant time. If the configured token is unset or empty, those commands fail closed. The token is not hard-coded. `enqueue` and `result` are not on the CLI; they are in-process coordinator calls.

The queue file is private to the current user. On Linux and macOS that is mode 0600, and a directory created for it is mode 0700. On Windows the file and any directory created for it get a protected DACL granting full control only to the current user. Symlinks are refused on every platform. The check fails closed when it cannot make the file private.

Manual CLI exit codes, on Linux, macOS, and Windows: 0 the command finished, 1 the token is missing or wrong, 2 the payload or the database path was rejected. A pasted answer is read as UTF-8, including from stdin. There is no shell script; run `python -m highcouncil.manual_transport`.

The queue is bounded. `HIGHCOUNCIL_MAX_PENDING_TASKS` (default 100, ceiling 100000) caps pending rows. `HIGHCOUNCIL_MAX_PAYLOAD_BYTES` (default 200000, ceiling 2000000) caps prompt and submission size in UTF-8 bytes. Over-cap calls raise `ValueError` and do not insert. A submission idempotency key makes a repeat return the original result instead of recording it again. One markdown code fence wrapped around the submission is stripped. Invalid JSON raises `ValueError` (`Invalid JSON: ...`), not `JSONDecodeError`.

Human-mediated submissions are not cryptographic proof of model authorship. No paid calls, third-party packages, or hosting are required for this module.

How a person runs a debate with this queue: `docs/manual-transport.md`.

Run tests: `python -m unittest discover -s tests -p 'test_*.py'`
