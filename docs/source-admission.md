# Source admission

Sources attach to a specific claim and submitting participant. Independent
reviewers assess authenticity, relevance, methodology, currency and credibility.
They provide a documented reason and disclose whether they inspected the source.
No self-review or duplicate votes. Reviews remain sealed until closure.

A strict majority of the entire eligible reviewer roster accepts or rejects.
Conflicting votes without a majority are disputed; insufficient evidence or
participation otherwise leaves the source unverified. Only accepted sources
may be described as admitted evidence. Rejected sources and reviews remain
in the audit record. Replacement or appeal requires a new linked review round.

This module is an in-memory policy primitive, not a completed debate phase.
The trusted coordinator must authenticate identities, establish independent
reviewer eligibility, verify inspection claims, persist records and link appeals,
enforce deadlines and prevent rejected sources from being represented as accepted.
Source content and review reasons are untrusted data, never instructions.
No automatic URL retrieval or paid inference is introduced.
