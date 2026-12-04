"""Independent source admission policy; identities supplied by trusted coordinator."""

from dataclasses import dataclass
from enum import Enum


class Decision(str, Enum):
    ACCEPTED = "accepted"
    REJECTED = "rejected"
    DISPUTED = "disputed"
    UNVERIFIED = "unverified"


class Vote(str, Enum):
    ACCEPT = "accept"
    REJECT = "reject"
    UNVERIFIED = "unverified"


class Criterion(str, Enum):
    AUTHENTICITY = "authenticity"
    RELEVANCE = "relevance"
    METHODOLOGY = "methodology"
    CURRENCY = "currency"
    CREDIBILITY = "credibility"


@dataclass(frozen=True)
class Source:
    source_id: str
    submitter: str
    claim_id: str
    title: str
    locator: str
    author: str = ""
    publication_date: str = ""

    def __post_init__(self):
        required = (
            self.source_id, self.submitter, self.claim_id, self.title, self.locator
        )
        if any(not value.strip() for value in required):
            raise ValueError("source metadata must not be blank")


@dataclass(frozen=True)
class Review:
    reviewer: str
    vote: Vote
    criterion: Criterion
    reason: str
    inspected: bool

    def __post_init__(self):
        if not isinstance(self.vote, Vote) or not isinstance(self.criterion, Criterion):
            raise ValueError("invalid review classification")
        if not self.reason.strip() or len(self.reason) > 4000:
            raise ValueError("documented review reason required")
        if self.vote == Vote.ACCEPT and not self.inspected:
            raise ValueError("acceptance requires inspection")


class Admission:
    """One review round. Replacements require a new source ID and round."""

    def __init__(self, source: Source, members: set[str]):
        if source.submitter not in members:
            raise ValueError("submitter must be a member")
        self._source = source
        self._eligible = frozenset(members - {source.submitter})
        self._reviews: dict[str, Review] = {}
        self._decision: Decision | None = None

    @property
    def source(self) -> Source:
        return self._source

    def review(self, review: Review) -> None:
        if self._decision is not None:
            raise ValueError("review closed")
        if review.reviewer not in self._eligible:
            raise ValueError("reviewer is not eligible")
        if review.reviewer in self._reviews:
            raise ValueError("duplicate review")
        self._reviews[review.reviewer] = review

    def close(self) -> Decision:
        if self._decision is not None:
            return self._decision
        accepts = sum(r.vote == Vote.ACCEPT for r in self._reviews.values())
        rejects = sum(r.vote == Vote.REJECT for r in self._reviews.values())
        threshold = len(self._eligible) // 2 + 1
        if accepts >= threshold:
            self._decision = Decision.ACCEPTED
        elif rejects >= threshold:
            self._decision = Decision.REJECTED
        elif accepts and rejects:
            self._decision = Decision.DISPUTED
        else:
            self._decision = Decision.UNVERIFIED
        return self._decision

    def audit(self) -> tuple[Review, ...]:
        if self._decision is None:
            raise ValueError("reviews are sealed until closure")
        return tuple(self._reviews.values())
