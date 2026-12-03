# Security policy and integration acceptance gates

Draft reference core, not a production security boundary. Peer proposals cannot quarantine, and the reserved Sentinel identity cannot be used as a peer origin. Sentinel requires a coordinator-injected independent verifier; absent verifier fails closed. The generic disruption ground is removed to protect dissent. Retention restores council membership; separate hard security controls must still block unsafe credentials or tools. No live news ingestion.

## Required before live operation

- Authenticate every actor at the coordinator; derive identity from credentials, never request fields. Sentinel and administrator endpoints are service/owner only. Do not expose internal methods, mutable motions, or private ballots.
- Independently verify evidence and applicability before opening any binding security vote; reject ordinary disagreement even if mislabeled. Test forged evidence, identity spoofing, duplicate ballots and compromised voters.
- Enforce quarantine/expulsion at every dispatch, callback and outstanding credential boundary. Retention restores eligible membership; credential remediation remains independent. Provide owner-controlled reinstatement and deadlines for human review.
- Persist state and audit transactionally; test restart, concurrent ballots, duplicate motions, missing voters, ties, majority retention and expulsion. No agent can bypass hard controls.
- Manual transport: authenticated scoped tasks, phase and turn IDs, idempotent enqueue and submit, bounded payloads, queue and retries; reject stale or wrong-agent callbacks.
- End-to-end: two independent answers, critique, rebuttal and synthesis preserving dissent; restart mid-turn; no paid inference; enforce round/turn limits; verify webhook delivery and response correlation without exposing secrets.
- Independent reviewer must run regression and integration tests; owner approves merge and deployment. No production readiness claim until all gates pass.

Run: python -m unittest discover -s tests -p 'test_security.py'
