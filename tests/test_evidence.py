import pytest
from support import run_debate

from highcouncil.demo import ALPHA_CLAIM, BETA_CLAIM, dissenting_pair
from highcouncil.evidence import Admission, Criterion, Decision, Review, Source, Vote

OWNER = "owner-token"


def admission(members: set[str] | None = None) -> Admission:
    roster = members or {"a", "b", "c"}
    credentials = {member: f"token-{member}" for member in roster}
    return Admission(
        Source("s", "a", "c", "Title", "doi:example"),
        roster,
        credentials,
        OWNER,
    )


def review(member, vote=Vote.ACCEPT, inspected=True):
    return Review(member, vote, Criterion.RELEVANCE, f"Specific reason from {member}", inspected)


def test_confirmed_majority_and_audit():
    item = admission()
    item.review(review("b"), "token-b")
    item.review(review("c"), "token-c")
    assert item.close() == Decision.UNVERIFIED
    sealed = admission()
    sealed.review(review("b"), "token-b")
    sealed.review(review("c", inspected=False), "token-c")
    sealed.confirm_inspection("b", OWNER)
    sealed.confirm_inspection("c", OWNER)
    assert sealed.close() == Decision.ACCEPTED
    assert len(sealed.audit()) == 2
    assert sealed.inspection_confirmed("b")
    assert any(not entry.inspected for entry in sealed.audit())
    with pytest.raises(ValueError):
        sealed.review(review("b"), "token-b")


def test_self_review_forge_and_duplicates():
    item = admission()
    with pytest.raises(PermissionError):
        item.review(review("a"), "token-a")
    with pytest.raises(PermissionError):
        item.review(review("c"), "token-b")
    with pytest.raises(PermissionError):
        item.review(review("b"), 1)
    item.review(review("b"), "token-b")
    with pytest.raises(PermissionError):
        item.confirm_inspection("b", "token-b")
    with pytest.raises(ValueError):
        item.review(review("b"), "token-b")


def test_tie_disputed_keeps_both_reviews():
    item = admission()
    item.review(review("b"), "token-b")
    item.review(review("c", Vote.REJECT), "token-c")
    item.confirm_inspection("b", OWNER)
    assert item.close() == Decision.DISPUTED
    reasons = {entry.reviewer: entry.reason for entry in item.audit()}
    assert reasons["c"].startswith("Specific reason")
    assert item.close() == Decision.DISPUTED


def test_one_confirmed_accept_is_not_a_majority():
    item = admission({"a", "b", "c", "d"})
    item.review(review("b"), "token-b")
    item.confirm_inspection("b", OWNER)
    assert item.close() == Decision.UNVERIFIED


def test_rejection_without_inspection_is_preserved():
    item = admission()
    item.review(review("b", Vote.REJECT, inspected=False), "token-b")
    item.review(review("c", Vote.REJECT, inspected=False), "token-c")
    assert item.close() == Decision.REJECTED
    assert {entry.vote for entry in item.audit()} == {Vote.REJECT}
    with pytest.raises(ValueError):
        item.confirm_inspection("b", OWNER)


def test_self_reported_inspection_does_not_accept():
    item = admission()
    item.review(review("b", inspected=True), "token-b")
    item.review(review("c", inspected=True), "token-c")
    assert item.close() == Decision.UNVERIFIED
    assert all(entry.inspected for entry in item.audit())


def test_rejected_claim_stays_in_synthesis(tmp_path):
    question = "Should a source be admitted?"
    debate, _adapters, _store = run_debate(
        f"sqlite:///{tmp_path / 'debate.db'}",
        question,
        dissenting_pair(question),
        source_decisions={ALPHA_CLAIM: Decision.REJECTED},
    )
    synthesis = debate.synthesis
    assert synthesis is not None
    claim_ids = {
        claim.claim_id for group in synthesis.claims_by_participant for claim in group.claims
    }
    assert ALPHA_CLAIM in claim_ids
    assert BETA_CLAIM in claim_ids
    assert synthesis.unresolved_disagreements
    assert any("not admitted evidence (rejected)" in note for note in synthesis.uncertainty)
    assert any("not admitted evidence (unverified)" in note for note in synthesis.uncertainty)


def test_submitter_only_roster_cannot_self_approve():
    item = admission({"a"})
    assert item.close() == Decision.UNVERIFIED


def test_two_member_council_accepts_one_owner_confirmed_independent_review():
    item = admission({"a", "b"})
    item.review(review("b", inspected=False), "token-b")
    item.confirm_inspection("b", OWNER)
    assert item.close() == Decision.ACCEPTED
    assert len(item.audit()) == 1
    assert item.inspection_confirmed("b")


def test_two_member_council_cannot_accept_unconfirmed_review():
    item = admission({"a", "b"})
    item.review(review("b"), "token-b")
    with pytest.raises(PermissionError):
        item.confirm_inspection("b", "token-b")
    assert item.close() == Decision.UNVERIFIED


def test_two_member_council_preserves_independent_rejection():
    item = admission({"a", "b"})
    item.review(review("b", Vote.REJECT, inspected=False), "token-b")
    assert item.close() == Decision.REJECTED
