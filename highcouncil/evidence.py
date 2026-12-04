"""Independent source admission.

Reviewer identity is a provisioned credential. A self-reported inspection flag
is recorded and is not what makes an acceptance count. The owner token, which
cannot equal a member token, confirms inspection after the coordinator has
verified it. Unconfirmed accepts do not meet quorum.
"""

import hmac
from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum

from highcouncil.models import Synthesis


class Decision(StrEnum):
    ACCEPTED = "accepted"
    REJECTED = "rejected"
    DISPUTED = "disputed"
    UNVERIFIED = "unverified"


class Vote(StrEnum):
    ACCEPT = "accept"
    REJECT = "reject"
    UNVERIFIED = "unverified"


class Criterion(StrEnum):
    AUTHENTICITY = "authenticity"
    RELEVANCE = "relevance"
    METHODOLOGY = "methodology"
    CURRENCY = "currency"
    CREDIBILITY = "credibility"


def _secret(value: object) -> str:
    if not isinstance(value, str) or not value:
        raise ValueError("missing credentials")
    return value


def _token_ok(expected: object, presented: object) -> bool:
    if (
        not isinstance(expected, str)
        or not isinstance(presented, str)
        or not expected
        or not presented
    ):
        return False
    try:
        return hmac.compare_digest(expected, presented)
    except (TypeError, ValueError):
        return False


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
        required = (self.source_id, self.submitter, self.claim_id, self.title, self.locator)
        if any(not isinstance(value, str) or not value.strip() for value in required):
            raise ValueError("source metadata must not be blank")


@dataclass(frozen=True)
class Review:
    reviewer: str
    vote: Vote
    criterion: Criterion
    reason: str
    inspected: bool = False

    def __post_init__(self):
        if not isinstance(self.vote, Vote) or not isinstance(self.criterion, Criterion):
            raise ValueError("invalid review classification")
        if not isinstance(self.inspected, bool):
            raise ValueError("inspection claim must be boolean")
        if not isinstance(self.reason, str) or not self.reason.strip() or len(self.reason) > 4000:
            raise ValueError("documented review reason required")


class Admission:
    """One review round. Replacements require a new source ID and round."""

    def __init__(
        self,
        source: Source,
        members: set[str],
        credentials: dict[str, str],
        owner_token: str,
    ):
        if source.submitter not in members:
            raise ValueError("submitter must be a member")
        owner_token = _secret(owner_token)
        if not isinstance(credentials, dict) or set(credentials) != set(members):
            raise ValueError("credentials must match the roster")
        clean = {_secret(key): _secret(value) for key, value in credentials.items()}
        if len(set(clean.values()) | {owner_token}) != len(clean) + 1:
            raise ValueError("credentials must be distinct")
        self._source = source
        self._eligible = frozenset(members - {source.submitter})
        self._credentials = clean
        self._owner_token = owner_token
        self._reviews: dict[str, Review] = {}
        self._confirmed: set[str] = set()
        self._decision: Decision | None = None

    @property
    def source(self) -> Source:
        return self._source

    def review(self, review: Review, token: str) -> None:
        if self._decision is not None:
            raise ValueError("review closed")
        expected = (
            self._credentials.get(review.reviewer) if isinstance(review.reviewer, str) else None
        )
        if not _token_ok(expected, token):
            raise PermissionError("reviewer authentication failed")
        if review.reviewer not in self._eligible:
            raise PermissionError("reviewer is not eligible")
        if review.reviewer in self._reviews:
            raise ValueError("duplicate review")
        self._reviews[review.reviewer] = review

    def confirm_inspection(self, reviewer: str, token: str) -> None:
        """Owner confirms a real inspection. A reviewer's own token cannot."""

        if self._decision is not None:
            raise ValueError("review closed")
        if not _token_ok(self._owner_token, token):
            raise PermissionError("owner authentication failed")
        if reviewer not in self._eligible or reviewer not in self._reviews:
            raise ValueError("no eligible review to confirm")
        self._confirmed.add(reviewer)

    def close(self) -> Decision:
        if self._decision is not None:
            return self._decision
        accepts = sum(
            review.vote == Vote.ACCEPT and reviewer in self._confirmed
            for reviewer, review in self._reviews.items()
        )
        rejects = sum(review.vote == Vote.REJECT for review in self._reviews.values())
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

    def inspection_confirmed(self, reviewer: str) -> bool:
        return reviewer in self._confirmed


def annotate_sources(
    synthesis: Synthesis, decisions: Mapping[str, Decision] | None = None
) -> Synthesis:
    """Label unadmitted claims. Do not drop claims, disagreements, or minority positions."""

    notes = list(synthesis.uncertainty)
    notes.append(
        "Participant-supplied claim support is not admitted evidence "
        "unless independent review accepts that claim."
    )
    if decisions is not None:
        for group in synthesis.claims_by_participant:
            for claim in group.claims:
                decision = decisions.get(claim.claim_id)
                if decision is Decision.ACCEPTED:
                    continue
                status = decision.value if isinstance(decision, Decision) else "unverified"
                safe_id = "".join(ch if ch.isprintable() else " " for ch in claim.claim_id)[:80]
                notes.append(f"claim {safe_id} is not admitted evidence ({status}).")
    return synthesis.model_copy(update={"uncertainty": list(dict.fromkeys(notes))})
