"""Coordinator-owned, in-memory topic election policy.

Call only from trusted coordinator code after authenticating identities.
Never expose this object or its methods directly to participant adapters.
"""

from collections import Counter
from dataclasses import dataclass
from enum import StrEnum


class Status(StrEnum):
    VOTING = "voting"
    RUNOFF = "runoff"
    HUMAN_REVIEW = "human_review"
    ELECTED = "elected"


@dataclass(frozen=True)
class Result:
    status: Status
    candidates: tuple[str, ...]
    winner: str | None = None
    tally: tuple[tuple[str, int], ...] = ()
    reason: str = ""


class Election:
    def __init__(self, topic_id: str, voters: set[str], nominees: set[str]):
        if not topic_id or len(voters) < 2 or not nominees or not nominees <= voters:
            raise ValueError("invalid election roster")
        self.topic_id = topic_id
        self._voters = frozenset(voters)
        self._candidates = tuple(sorted(nominees))
        self._ballots: dict[str, tuple[str, str]] = {}
        self._history: list[tuple[tuple[str, str, str], ...]] = []
        self._result = Result(Status.VOTING, self._candidates)

    @property
    def result(self) -> Result:
        return self._result

    def vote(self, voter: str, candidate: str, rationale: str) -> None:
        if self._result.status not in (Status.VOTING, Status.RUNOFF):
            raise ValueError("election closed")
        if voter not in self._voters or candidate not in self._candidates:
            raise ValueError("ineligible voter or candidate")
        if voter in self._ballots:
            raise ValueError("duplicate ballot")
        if not rationale.strip() or len(rationale) > 2000:
            raise ValueError("invalid rationale")
        self._ballots[voter] = (candidate, rationale)

    def close_round(self) -> Result:
        if self._result.status not in (Status.VOTING, Status.RUNOFF):
            raise ValueError("round closed")
        runoff = self._result.status == Status.RUNOFF
        counts = Counter(candidate for candidate, _ in self._ballots.values())
        tally = tuple(sorted((c, counts[c]) for c in self._candidates))
        self._history.append(tuple((v, c, r) for v, (c, r) in sorted(self._ballots.items())))
        ranked = sorted(self._candidates, key=lambda c: (-counts[c], c))
        leader = ranked[0]
        if counts[leader] * 2 > len(self._voters):
            self._result = Result(Status.ELECTED, self._candidates, leader, tally)
        elif len(self._ballots) != len(self._voters) or runoff or len(ranked) < 2:
            self._result = Result(
                Status.HUMAN_REVIEW,
                self._candidates,
                tally=tally,
                reason="no majority or incomplete participation",
            )
        elif len(ranked) > 2 and counts[ranked[1]] == counts[ranked[2]]:
            self._result = Result(
                Status.HUMAN_REVIEW,
                self._candidates,
                tally=tally,
                reason="runoff cutoff tie",
            )
        else:
            self._candidates = tuple(sorted(ranked[:2]))
            self._ballots.clear()
            self._result = Result(Status.RUNOFF, self._candidates, tally=tally)
        return self._result

    def resolve_by_owner(self, candidate: str) -> Result:
        """Trusted coordinator must verify owner authority before calling."""
        if self._result.status != Status.HUMAN_REVIEW:
            raise ValueError("not awaiting owner")
        if candidate not in self._candidates:
            raise ValueError("ineligible candidate")
        self._result = Result(
            Status.ELECTED,
            self._candidates,
            candidate,
            self._result.tally,
            "owner resolution",
        )
        return self._result

    def closed_ballots(self) -> tuple[tuple[tuple[str, str, str], ...], ...]:
        """Coordinator-only audit; do not send to active participants."""
        return tuple(self._history)
