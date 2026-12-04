import pytest

from highcouncil.election import Status
from highcouncil.election_service import ElectionService


def test_auth_deadline_restart_and_replacement(tmp_path):
    now = [100]
    credentials = {"a": "token-a", "b": "token-b"}
    path = tmp_path / "elections.db"
    service = ElectionService(path, credentials, "owner", clock=lambda: now[0])
    service.start("topic", {"a", "b"}, {"a", "b"}, "owner", duration=10)
    with pytest.raises(PermissionError):
        service.vote("topic", "a", "a", "reason", "token-b", generation=1, round_number=1)
    for voter in credentials:
        service.vote(
            "topic", voter, "a", "reason", credentials[voter], generation=1, round_number=1
        )
    with pytest.raises(ValueError):
        service.close("topic", "owner")
    now[0] = 110
    service = ElectionService(path, credentials, "owner", clock=lambda: now[0])
    assert service.close("topic", "owner").winner == "a"
    assert service.status("topic")["status"] == Status.ELECTED
    with pytest.raises(PermissionError):
        service.audit("topic", "token-a")
    service.start("topic", {"a", "b"}, {"b"}, "owner", replace=True)
    with pytest.raises(ValueError):
        service.vote("topic", "a", "b", "reason", "token-a", generation=1, round_number=1)
    assert service.status("topic")["generation"] == 2
    assert len(service.audit("topic", "owner")) == 5


def test_bad_token_and_bool_generation_fail_closed(tmp_path):
    now = [50]
    service = ElectionService(
        tmp_path / "elections.db",
        {"a": "token-a", "b": "token-b"},
        "owner",
        clock=lambda: now[0],
    )
    service.start("topic", {"a", "b"}, {"a", "b"}, "owner", duration=10)
    with pytest.raises(PermissionError):
        service.vote("topic", "a", "a", "reason", 1, generation=1, round_number=1)
    with pytest.raises(PermissionError):
        service.close("topic", None)
    with pytest.raises(ValueError):
        service.vote("topic", "a", "a", "reason", "token-a", generation=True, round_number=True)
    assert len(service.audit("topic", "owner")) == 1
    now[0] = 60
    with pytest.raises(ValueError):
        service.vote("topic", "b", "b", "reason", "token-b", generation=1, round_number=1)
    assert service.close("topic", "owner").status == Status.HUMAN_REVIEW
    with pytest.raises(PermissionError):
        service.resolve("topic", "a", "token-a")
