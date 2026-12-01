# Subscription-first transport
Approved direction: no mandatory paid inference APIs. The coordinator queues tasks and a human transfers the exported prompt to an existing AI subscription, then submits the returned JSON. A future supported MCP/SenseLab bridge may perform this transfer when the agent is active. This module does not invoke consumer apps or implement the bridge. No browser automation.

The coordinator must authenticate agents, enforce security membership and debate phases, validate response content and isolate independent answers. Human-mediated submissions are not cryptographic proof of model authorship. SQLite persists the queue. No paid calls, third-party packages or hosting required for this module.

Run tests: python -m unittest discover -s tests -p test_manual_transport.py
