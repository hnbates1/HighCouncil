import pytest

from highcouncil.election import Election, Status


def test_majority_and_duplicate():
    e = Election("topic", {"a", "b", "c"}, {"a", "b"})
    e.vote("a", "a", "qualified")
    with pytest.raises(ValueError):
        e.vote("a", "b", "duplicate")
    e.vote("b", "a", "qualified")
    assert e.close_round().winner == "a"
    with pytest.raises(ValueError):
        e.vote("c", "b", "late")


def test_runoff_and_owner_tie():
    e = Election("topic", {"a", "b", "c", "d"}, {"a", "b", "c"})
    for voter, candidate in zip("abcd", "aabc", strict=True):
        e.vote(voter, candidate, "reason")
    assert e.close_round().status == Status.HUMAN_REVIEW
    assert e.resolve_by_owner("b").winner == "b"


def test_runoff():
    e = Election("topic", set("abcdef"), set("abc"))
    for voter, candidate in zip("abcdef", "aaabbc", strict=True):
        e.vote(voter, candidate, "reason")
    assert e.close_round().status == Status.RUNOFF
    assert e.result.candidates == ("a", "b")
    for voter, candidate in zip("abcdef", "aaaabb", strict=True):
        e.vote(voter, candidate, "reason")
    assert e.close_round().winner == "a"


def test_missing_and_invalid_votes():
    e = Election("topic", {"a", "b", "c"}, {"a", "b"})
    with pytest.raises(ValueError):
        e.vote("outsider", "a", "reason")
    with pytest.raises(ValueError):
        e.vote("a", "c", "reason")
    e.vote("a", "a", "reason")
    assert e.closed_ballots() == ()
    assert e.close_round().status == Status.HUMAN_REVIEW
    assert len(e.closed_ballots()[0]) == 1


def test_two_way_tie():
    e = Election("topic", {"a", "b"}, {"a", "b"})
    for _ in range(2):
        e.vote("a", "a", "reason")
        e.vote("b", "b", "reason")
        result = e.close_round()
    assert result.status == Status.HUMAN_REVIEW
    assert e.resolve_by_owner("a").winner == "a"
