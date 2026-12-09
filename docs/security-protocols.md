# Sentinel and expulsion

In-memory reference core for security-only proceedings. It is not an authentication boundary, not durable storage, and not a production control. Agent-supplied findings, evidence, defenses, and ballot text are untrusted data: they are size-bounded and are never treated as instructions or as authorization.

Deployment and merge are outside this module. Nothing here authorizes either one.

## Rules this module enforces

- Grounds are only breach, unauthorized access, vote manipulation, impersonation, and security bypass. There is no disruption ground. Evidence that is only ordinary disagreement or dissent is rejected even when it is labeled with a security ground. Evidence that mentions dissent plus a distinct fact is left to the verifier.
- `Finding.verified`, `Finding.applicable`, and `Finding.critical` are untrusted claims. They are removed before the verifier is called. A missing verifier, a verifier that raises, or any result other than `True` or `Verification(applicable=True)` fails closed and does not open a motion.
- `True` means the finding is applicable and not critical. Quarantine happens only on the sentinel path when the verifier returns `Verification(applicable=True, critical=True)`. Peer `propose` uses the same verifier and cannot quarantine.
- The origin `sentinel` is reserved. It cannot be a member id and it cannot be used as a peer origin. The accused is not in the electorate and cannot vote. Each eligible active voter casts one reasoned ballot.
- Ballots stay private until closure. `record` then includes both sides, missing voters, the tally, and whether the outcome is uncertain. A strict majority of the eligible electorate is `yes * 2 > n` or `no * 2 > n`. A tie, an incomplete ballot, an inactive elector, or fewer than two eligible voters goes to human review. Both sides stay in the packet.
- Critical sentinel quarantine and expulsion make `can_operate` false. `membership` returns a copy. Retention restores council membership only. Credential and tool blocks stay outside this module.
- Motion handles do not expose ballots, and assigning `status` does not change the proceeding. Audit reads are copies. A ballot event records that a voter cast a ballot, not how they voted, until closure.
- Bounds, reset when the process restarts: each evidence item and each free-text field is at most 4,000 characters, with at most 8 evidence items; each peer origin may file at most 8 motions; each origin may file at most 4 motions against the same target. Sentinel has its own per-target count, so a peer cannot use up Sentinel's attempts. Further filings fail instead of looping. These caps are not a durable rate limit.

`can_operate` is the hook a later participation gate can wrap. A denial skips that participant. It does not decide a debate synthesis.

## Not in this module

Authentication of proposers, the sentinel caller, and the administrator. Owner reinstatement. Human-review deadlines. Transactional persistence. Concurrency. Credential and tool revocation. News ingestion. A sentinel schedule. Paid inference. Secrets.

The coordinator still has to derive identity from credentials rather than from request fields, keep administrator decisions owner-only, enforce `can_operate` on every dispatch and callback, and block unsafe credentials after membership is restored. Quarantine remains until the proceeding resolves. An expelled member has no reinstatement method here.

## Check

```bash
python3 -m unittest discover -s tests -p 'test_security.py'
```

No production-readiness claim is made here.
