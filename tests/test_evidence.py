import pytest

from highcouncil.evidence import Admission, Criterion, Decision, Review, Source, Vote


def admission():
    return Admission(Source("s", "a", "c", "Title", "doi:example"), {"a", "b", "c"})


def review(member, vote=Vote.ACCEPT, inspected=True):
    return Review(member, vote, Criterion.RELEVANCE, "Specific reason", inspected)


def test_majority_and_audit():
    a = admission()
    a.review(review("b"))
    a.review(review("c"))
    assert a.close() == Decision.ACCEPTED
    assert len(a.audit()) == 2
    with pytest.raises(ValueError):
        a.review(review("b"))


def test_self_review_and_duplicates():
    a = admission()
    with pytest.raises(ValueError):
        a.review(review("a"))
    a.review(review("b"))
    with pytest.raises(ValueError):
        a.review(review("b"))


def test_tie_disputed():
    a = admission()
    a.review(review("b"))
    a.review(review("c", Vote.REJECT))
    assert a.close() == Decision.DISPUTED


def test_missing_votes_unverified():
    a = admission()
    a.review(review("b"))
    assert a.close() == Decision.UNVERIFIED


def test_rejection():
    a = admission()
    a.review(review("b", Vote.REJECT))
    a.review(review("c", Vote.REJECT))
    assert a.close() == Decision.REJECTED


def test_uninspected_acceptance_forbidden():
    with pytest.raises(ValueError):
        review("b", inspected=False)
