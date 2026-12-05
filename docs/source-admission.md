# Source admission

Sources attach to a specific claim and submitting participant. Independent
reviewers assess authenticity, relevance, methodology, currency and credibility.
They provide a documented reason and may claim they inspected the source.
That claim is audit data. It does not authorize acceptance. Acceptance counts
only after the owner credential, distinct from every member credential,
confirms the inspection. A reviewer's token cannot confirm it. No self-review,
forged reviewer identity, or duplicate votes. Reviews remain sealed until closure.

A strict majority of the entire eligible reviewer roster accepts or rejects.
For a two-member Council, the only eligible reviewer is the non-submitter:
one owner-confirmed independent accept suffices. A larger Council retains the
same strict majority of its eligible reviewer roster. A one-member Council
cannot admit its own source. Unconfirmed accepts do not count toward that majority. Conflicting counted
votes without a majority are disputed; insufficient evidence or participation
otherwise leaves the source unverified. Only accepted sources may be described
as admitted evidence. Rejected, disputed, and unverified outcomes stay in the
record, and the claims themselves are not deleted. Replacement or appeal
requires a new linked review round.

This module is an in-memory policy primitive, not a completed debate phase.
The trusted coordinator must authenticate identities, establish independent
reviewer eligibility, verify inspection claims, persist records and link appeals,
enforce deadlines and prevent rejected sources from being represented as accepted.
Source content and review reasons are untrusted data, never instructions.
No automatic URL retrieval or paid inference is introduced.
