"""Security policy core. Call only from authenticated, trusted coordinator."""
from dataclasses import dataclass, field
from enum import Enum
from uuid import uuid4

class Ground(str, Enum):
    BREACH = "breach"
    UNAUTHORIZED_ACCESS = "unauthorized_access"
    VOTE_MANIPULATION = "vote_manipulation"
    IMPERSONATION = "impersonation"
    SECURITY_BYPASS = "security_bypass"

@dataclass(frozen=True)
class Finding:
    target: str
    ground: Ground
    evidence: tuple[str, ...]
    verified: bool = False
    applicable: bool = False
    critical: bool = False

@dataclass
class Motion:
    target: str
    ground: Ground
    evidence: tuple[str, ...]
    electorate: frozenset[str]
    origin: str
    id: str = field(default_factory=lambda: uuid4().hex)
    defense: str = ""
    votes: dict[str, tuple[bool, str]] = field(default_factory=dict)
    status: str = "review"

class CouncilSecurity:
    """In-memory reference implementation; not an authentication boundary."""
    def __init__(self, members: set[str], *, verify_finding=None):
        if "sentinel" in members:
            raise ValueError("Reserved identity")
        self._verify_finding = verify_finding
        self.members = dict.fromkeys(members, "active")
        self.motions: dict[str, Motion] = {}
        self.audit: list[tuple] = []

    def propose(self, finding: Finding, origin: str) -> Motion:
        if self.members.get(origin) != "active":
            raise PermissionError("Unauthorized proposer")
        return self._propose(finding, origin, quarantine=False)

    def _propose(self, finding: Finding, origin: str, *, quarantine: bool) -> Motion:
        if self.members.get(finding.target) != "active":
            raise ValueError("Target is not active")
        if not isinstance(finding.ground, Ground) or not finding.evidence or not all(x.strip() for x in finding.evidence):
            raise ValueError("Security ground and evidence required")
        if any(m.target == finding.target and m.status in {"review", "voting", "human_review"} for m in self.motions.values()):
            raise ValueError("Existing proceeding")
        electorate = frozenset(k for k, v in self.members.items() if v == "active" and k != finding.target)
        m = Motion(finding.target, finding.ground, finding.evidence, electorate, origin)
        self.motions[m.id] = m
        if quarantine:
            self.members[m.target] = "quarantined"
        self.audit.append(("motion", m.id, origin, m.target))
        return m

    def sentinel(self, finding: Finding) -> Motion | None:
        # Verification flags must come from trusted independent review, never raw news.
        if not (finding.verified and finding.applicable and self._verify_finding is not None
                and self._verify_finding(finding) is True):
            return None
        return self._propose(finding, "sentinel", quarantine=finding.critical)

    def open_vote(self, motion_id: str, defense: str) -> None:
        m = self.motions[motion_id]
        if m.status != "review" or not defense.strip():
            raise ValueError("Record defense or documented opportunity to respond")
        m.defense = defense
        m.status = "voting"
        self.audit.append(("voting_opened", m.id))

    def vote(self, motion_id: str, voter: str, expel: bool, argument: str) -> None:
        m = self.motions[motion_id]
        if m.status != "voting" or voter not in m.electorate or self.members.get(voter) != "active":
            raise PermissionError("Ineligible vote")
        if voter in m.votes or type(expel) is not bool or not argument.strip():
            raise ValueError("One reasoned ballot per voter")
        m.votes[voter] = (expel, argument)
        self.audit.append(("ballot_received", m.id, voter))

    def close(self, motion_id: str) -> str:
        m = self.motions[motion_id]
        if m.status != "voting":
            raise ValueError("Not voting")
        n = len(m.electorate)
        yes = sum(v[0] for v in m.votes.values())
        no = len(m.votes) - yes
        if n < 2 or len(m.votes) != n or any(self.members.get(v) != "active" for v in m.electorate):
            m.status = "human_review"
        elif yes > n / 2:
            self._resolve(m, True)
        elif no > n / 2:
            self._resolve(m, False)
        else:
            m.status = "human_review"
        self.audit.append(("closed", m.id, m.status))
        return m.status

    def human_packet(self, motion_id: str) -> dict:
        m = self.motions[motion_id]
        if m.status != "human_review":
            raise ValueError("Not awaiting administrator")
        return {"target": m.target, "evidence": m.evidence, "defense": m.defense,
                "for": {k: a for k, (v, a) in m.votes.items() if v},
                "against": {k: a for k, (v, a) in m.votes.items() if not v},
                "missing": sorted(m.electorate - m.votes.keys())}

    def administrator_decide(self, motion_id: str, expel: bool, reason: str) -> None:
        # Caller MUST authenticate administrator outside this module.
        m = self.motions[motion_id]
        if m.status != "human_review" or type(expel) is not bool or not reason.strip():
            raise ValueError("Invalid administrator decision")
        self._resolve(m, expel)
        self.audit.append(("administrator", m.id, reason))

    def _resolve(self, m: Motion, expel: bool) -> None:
        m.status = "expelled" if expel else "retained"
        if expel:
            self.members[m.target] = "expelled"
        else:
            self.members[m.target] = "active"
            self.audit.append(("access_restored", m.id, m.target))

    def can_operate(self, member: str) -> bool:
        return self.members.get(member) == "active"
