"""Security policy core. Call only from an authenticated, trusted coordinator.

Agent findings, evidence, defenses, and ballot text are untrusted data. They are
bounded and never treated as instructions or as authorization. This module is
not an authentication boundary and does not revoke credentials.
"""

from collections.abc import Collection
from dataclasses import dataclass
from enum import Enum
from unicodedata import category
from uuid import uuid4

MAX_TEXT = 4_000
MAX_EVIDENCE = 8
MAX_MOTIONS_PER_ORIGIN = 8
MAX_MOTIONS_PER_TARGET = 4
_OPEN = frozenset({"review", "voting", "human_review"})
_CLOSED = frozenset({"expelled", "retained", "human_review"})
_DISSENT_ONLY = frozenset(
    {
        "disagreement",
        "dissent",
        "disruption",
        "different answer",
        "they disagreed",
        "ordinary disagreement",
        "minority opinion",
        "minority position",
    }
)


class Ground(str, Enum):
    BREACH = "breach"
    UNAUTHORIZED_ACCESS = "unauthorized_access"
    VOTE_MANIPULATION = "vote_manipulation"
    IMPERSONATION = "impersonation"
    SECURITY_BYPASS = "security_bypass"


@dataclass(frozen=True)
class Verification:
    """Trusted verifier result. A bare True is applicable and not critical."""

    applicable: bool
    critical: bool = False

    def __post_init__(self) -> None:
        if type(self.applicable) is not bool or type(self.critical) is not bool:
            raise ValueError("Verification flags must be bool")
        if self.critical and not self.applicable:
            raise ValueError("Critical requires applicable")


@dataclass(frozen=True)
class Finding:
    target: str
    ground: Ground
    evidence: tuple[str, ...]
    # Caller-supplied claims. Ignored for authorization; see CouncilSecurity.
    verified: bool = False
    applicable: bool = False
    critical: bool = False


class _Status:
    __slots__ = ("value",)

    def __init__(self) -> None:
        self.value = "review"


class _Proceeding:
    __slots__ = (
        "id",
        "target",
        "ground",
        "evidence",
        "electorate",
        "origin",
        "defense",
        "votes",
        "status",
    )

    def __init__(
        self,
        motion_id: str,
        target: str,
        ground: Ground,
        evidence: tuple[str, ...],
        electorate: frozenset[str],
        origin: str,
        status: _Status,
    ) -> None:
        self.id = motion_id
        self.target = target
        self.ground = ground
        self.evidence = evidence
        self.electorate = electorate
        self.origin = origin
        self.defense = ""
        self.votes: dict[str, tuple[bool, str]] = {}
        self.status = status


class Motion:
    """Read-only handle. Ballots are not on this object."""

    __slots__ = ("_id", "_status")

    def __init__(self, motion_id: str, status: _Status) -> None:
        object.__setattr__(self, "_id", motion_id)
        object.__setattr__(self, "_status", status)

    @property
    def id(self) -> str:
        return self._id

    @property
    def status(self) -> str:
        return self._status.value

    def __setattr__(self, name: str, value: object) -> None:
        raise AttributeError("Motion is read-only")


class CouncilSecurity:
    """In-memory reference implementation; not an authentication boundary."""

    def __init__(self, members: Collection[str], *, verify_finding=None) -> None:
        if not isinstance(members, (set, frozenset)):
            raise TypeError("members must be a set of ids")
        ids = [_member_id(member) for member in members]
        self._verify_finding = verify_finding
        self._members = dict.fromkeys(ids, "active")
        self._proceedings: dict[str, _Proceeding] = {}
        self._audit: list[tuple] = []

    def propose(self, finding: Finding, origin: str) -> Motion:
        if not isinstance(origin, str) or self._members.get(origin) != "active":
            raise PermissionError("Unauthorized proposer")
        clean = _validated_finding(finding)
        if clean.target == origin:
            raise ValueError("Target is not eligible")
        self._ensure_admissible(clean, origin)
        if self._verification(clean) is None:
            raise ValueError("Unverified finding")
        return self._open(clean, origin, quarantine=False)

    def sentinel(self, finding: Finding) -> Motion | None:
        try:
            clean = _validated_finding(finding)
        except ValueError:
            return None
        self._ensure_admissible(clean, "sentinel")
        verdict = self._verification(clean)
        if verdict is None:
            return None
        return self._open(clean, "sentinel", quarantine=verdict.critical)

    def open_vote(self, motion_id: str, defense: str) -> None:
        proceeding = self._get(motion_id)
        if proceeding.status.value != "review":
            raise ValueError("Record defense or documented opportunity to respond")
        proceeding.defense = _text(defense, "Defense")
        proceeding.status.value = "voting"
        self._audit.append(("voting_opened", proceeding.id))

    def vote(self, motion_id: str, voter: str, expel: bool, argument: str) -> None:
        proceeding = self._get(motion_id)
        if (
            proceeding.status.value != "voting"
            or voter not in proceeding.electorate
            or self._members.get(voter) != "active"
        ):
            raise PermissionError("Ineligible vote")
        if voter in proceeding.votes or type(expel) is not bool:
            raise ValueError("One reasoned ballot per voter")
        text = _text(argument, "Argument")
        proceeding.votes[voter] = (expel, text)
        self._audit.append(("ballot_received", proceeding.id, voter))

    def close(self, motion_id: str) -> str:
        proceeding = self._get(motion_id)
        if proceeding.status.value != "voting":
            raise ValueError("Not voting")
        eligible = len(proceeding.electorate)
        ballots = proceeding.votes
        intact = (
            eligible >= 2
            and set(ballots) == set(proceeding.electorate)
            and all(self._members.get(voter) == "active" for voter in proceeding.electorate)
            and all(type(choice) is bool for choice, _ in ballots.values())
        )
        yes = sum(choice is True for choice, _ in ballots.values())
        no = sum(choice is False for choice, _ in ballots.values())
        if not intact or yes + no != len(ballots):
            proceeding.status.value = "human_review"
        elif yes * 2 > eligible:
            self._resolve(proceeding, True)
        elif no * 2 > eligible:
            self._resolve(proceeding, False)
        else:
            proceeding.status.value = "human_review"
        self._audit.append(("closed", proceeding.id, proceeding.status.value, yes, no))
        return proceeding.status.value

    def record(self, motion_id: str) -> dict:
        proceeding = self._get(motion_id)
        if proceeding.status.value not in _CLOSED:
            raise ValueError("Ballots are private until closure")
        supporting = {
            voter: text for voter, (choice, text) in proceeding.votes.items() if choice
        }
        opposing = {
            voter: text for voter, (choice, text) in proceeding.votes.items() if not choice
        }
        return {
            "target": proceeding.target,
            "ground": proceeding.ground.value,
            "evidence": proceeding.evidence,
            "defense": proceeding.defense,
            "origin": proceeding.origin,
            "for": supporting,
            "against": opposing,
            "missing": sorted(proceeding.electorate - proceeding.votes.keys()),
            "yes": len(supporting),
            "no": len(opposing),
            "eligible": len(proceeding.electorate),
            "status": proceeding.status.value,
            "uncertainty": proceeding.status.value == "human_review",
        }

    def human_packet(self, motion_id: str) -> dict:
        proceeding = self._get(motion_id)
        if proceeding.status.value != "human_review":
            raise ValueError("Not awaiting administrator")
        return self.record(motion_id)

    def administrator_decide(self, motion_id: str, expel: bool, reason: str) -> None:
        # Caller MUST authenticate the administrator outside this module.
        proceeding = self._get(motion_id)
        if proceeding.status.value != "human_review" or type(expel) is not bool:
            raise ValueError("Invalid administrator decision")
        text = _text(reason, "Reason")
        self._resolve(proceeding, expel)
        self._audit.append(("administrator", proceeding.id, text))

    def can_operate(self, member: str) -> bool:
        return self._members.get(member) == "active"

    def membership(self) -> dict[str, str]:
        return dict(self._members)

    def audit_events(self) -> tuple[tuple, ...]:
        return tuple(self._audit)

    def _ensure_admissible(self, finding: Finding, origin: str) -> None:
        if self._members.get(finding.target) != "active":
            raise ValueError("Target is not active")
        if any(
            proceeding.target == finding.target and proceeding.status.value in _OPEN
            for proceeding in self._proceedings.values()
        ):
            raise ValueError("Existing proceeding")
        if origin != "sentinel":
            filed = sum(item.origin == origin for item in self._proceedings.values())
            if filed >= MAX_MOTIONS_PER_ORIGIN:
                raise ValueError("Motion limit for origin")
        # Per origin, so one peer cannot spend Sentinel's attempts against the same member.
        targeted = sum(
            item.origin == origin and item.target == finding.target
            for item in self._proceedings.values()
        )
        if targeted >= MAX_MOTIONS_PER_TARGET:
            raise ValueError("Motion limit for target")

    def _open(self, finding: Finding, origin: str, *, quarantine: bool) -> Motion:
        self._ensure_admissible(finding, origin)
        electorate = frozenset(
            member
            for member, state in self._members.items()
            if state == "active" and member != finding.target
        )
        status = _Status()
        proceeding = _Proceeding(
            uuid4().hex,
            finding.target,
            finding.ground,
            finding.evidence,
            electorate,
            origin,
            status,
        )
        self._proceedings[proceeding.id] = proceeding
        self._audit.append(("motion", proceeding.id, origin, proceeding.target))
        if quarantine:
            self._members[proceeding.target] = "quarantined"
            self._audit.append(("quarantined", proceeding.id, proceeding.target))
        return Motion(proceeding.id, status)

    def _resolve(self, proceeding: _Proceeding, expel: bool) -> None:
        proceeding.status.value = "expelled" if expel else "retained"
        if expel:
            self._members[proceeding.target] = "expelled"
            self._audit.append(("access_revoked", proceeding.id, proceeding.target))
        else:
            self._members[proceeding.target] = "active"
            self._audit.append(("access_restored", proceeding.id, proceeding.target))

    def _verification(self, finding: Finding) -> Verification | None:
        if self._verify_finding is None:
            return None
        try:
            result = self._verify_finding(finding)
        except Exception:
            return None
        if result is True:
            return Verification(True, False)
        if isinstance(result, Verification) and result.applicable:
            return result
        return None

    def _get(self, motion_id: str) -> _Proceeding:
        if not isinstance(motion_id, str):
            raise ValueError("Unknown motion")
        proceeding = self._proceedings.get(motion_id)
        if proceeding is None:
            raise ValueError("Unknown motion")
        return proceeding


def _member_id(value: object) -> str:
    if not isinstance(value, str) or not value or len(value) > 200:
        raise ValueError("Invalid member id")
    if any(ch.isspace() or category(ch) == "Cc" for ch in value):
        raise ValueError("Invalid member id")
    if value.casefold() == "sentinel":
        raise ValueError("Reserved identity")
    return value


def _text(value: object, what: str) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{what} must be a string")
    if any(category(ch) == "Cc" and ch not in "\n\t" for ch in value):
        raise ValueError(f"{what} contains control characters")
    stripped = value.strip()
    if not stripped:
        raise ValueError(f"{what} is empty")
    if len(stripped) > MAX_TEXT:
        raise ValueError(f"{what} exceeds {MAX_TEXT} characters")
    return stripped


def _evidence(value: object) -> tuple[str, ...]:
    if isinstance(value, str) or not isinstance(value, tuple):
        raise ValueError("Evidence must be a tuple of strings")
    if not value or len(value) > MAX_EVIDENCE:
        raise ValueError("Security ground and evidence required")
    return tuple(_text(item, "Evidence") for item in value)


def _norm(text: str) -> str:
    return " ".join(text.casefold().split())


def _validated_finding(finding: object) -> Finding:
    if not isinstance(finding, Finding):
        raise ValueError("Finding required")
    target = _member_id(finding.target)
    if not isinstance(finding.ground, Ground):
        raise ValueError("Security ground and evidence required")
    evidence = _evidence(finding.evidence)
    if all(_norm(item) in _DISSENT_ONLY for item in evidence):
        raise ValueError("Ordinary disagreement is not a security ground")
    return Finding(target, finding.ground, evidence)
