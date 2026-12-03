import unittest

from highcouncil.security import (
    MAX_MOTIONS_PER_ORIGIN,
    MAX_MOTIONS_PER_TARGET,
    MAX_TEXT,
    CouncilSecurity,
    Finding,
    Ground,
    Verification,
)


def _advisory(finding: Finding):
    if finding.verified or finding.applicable or finding.critical:
        return False
    if finding.evidence == ("verified advisory",):
        return Verification(True, True)
    return False


class SecurityTests(unittest.TestCase):
    def setUp(self):
        self.c = CouncilSecurity({"a", "b", "c"}, verify_finding=_advisory)
        self.f = Finding("a", Ground.BREACH, ("verified advisory",), True, True, True)

    def test_unverified(self):
        self.assertIsNone(self.c.sentinel(Finding("a", Ground.BREACH, ("rumor",))))
        self.assertTrue(self.c.can_operate("a"))

    def test_majority(self):
        m = self.c.sentinel(self.f)
        self.assertFalse(self.c.can_operate("a"))
        self.c.open_vote(m.id, "Defense recorded")
        with self.assertRaises(PermissionError):
            self.c.vote(m.id, "a", False, "self")
        self.c.vote(m.id, "b", True, "evidence")
        with self.assertRaises(ValueError):
            self.c.vote(m.id, "b", True, "duplicate")
        self.c.vote(m.id, "c", True, "confirmed")
        self.assertEqual(self.c.close(m.id), "expelled")

    def test_tie(self):
        m = self.c.sentinel(self.f)
        self.c.open_vote(m.id, "Defense recorded")
        self.c.vote(m.id, "b", True, "risk")
        self.c.vote(m.id, "c", False, "mitigated")
        self.assertEqual(self.c.close(m.id), "human_review")
        self.assertEqual(self.c.human_packet(m.id)["against"], {"c": "mitigated"})
        self.assertEqual(self.c.record(m.id)["for"], {"b": "risk"})
        self.assertTrue(self.c.record(m.id)["uncertainty"])
        self.c.administrator_decide(m.id, False, "reviewed")
        self.assertEqual(m.status, "retained")
        self.assertTrue(self.c.can_operate("a"))

    def test_missing(self):
        m = self.c.sentinel(self.f)
        self.c.open_vote(m.id, "No response by deadline")
        self.c.vote(m.id, "b", True, "risk")
        self.assertEqual(self.c.close(m.id), "human_review")

    def test_disagreement(self):
        with self.assertRaises(ValueError):
            self.c.propose(Finding("a", "disagreement", ("different answer",)), "b")

    def test_reserved_origin(self):
        with self.assertRaises(PermissionError):
            self.c.propose(self.f, "sentinel")
        with self.assertRaises(ValueError):
            CouncilSecurity({"sentinel", "a"})
        with self.assertRaises(ValueError):
            CouncilSecurity({"Sentinel", "a"})
        with self.assertRaises(TypeError):
            CouncilSecurity("abc")

    def test_peer_cannot_quarantine(self):
        self.c.propose(self.f, "b")
        self.assertTrue(self.c.can_operate("a"))

    def test_verifier_fails_closed(self):
        c = CouncilSecurity({"a", "b", "c"})
        self.assertIsNone(c.sentinel(self.f))
        self.assertTrue(c.can_operate("a"))
        forged = Finding("a", Ground.BREACH, ("forged",), True, True, True)
        self.assertIsNone(self.c.sentinel(forged))

    def test_majority_retention_restores_access(self):
        m = self.c.sentinel(self.f)
        self.c.open_vote(m.id, "Defense recorded")
        self.c.vote(m.id, "b", False, "mitigated")
        self.c.vote(m.id, "c", False, "mitigated")
        self.assertEqual(self.c.close(m.id), "retained")
        self.assertTrue(self.c.can_operate("a"))

    def test_disruption_not_ground(self):
        with self.assertRaises(ValueError):
            self.c.propose(Finding("a", "disruption", ("dissent",)), "b")

    def test_untrusted_flags_do_not_authorize(self):
        def trusts_flags(finding):
            return bool(finding.verified and finding.critical)

        c = CouncilSecurity({"a", "b", "c"}, verify_finding=trusts_flags)
        finding = Finding("a", Ground.BREACH, ("real",), True, True, True)
        self.assertIsNone(c.sentinel(finding))
        self.assertTrue(c.can_operate("a"))
        with self.assertRaises(ValueError):
            c.propose(finding, "b")
        self.assertEqual(c.audit_events(), ())

    def test_bool_true_does_not_quarantine(self):
        c = CouncilSecurity({"a", "b", "c"}, verify_finding=lambda finding: True)
        motion = c.sentinel(Finding("a", Ground.BREACH, ("real",), critical=True))
        self.assertIsNotNone(motion)
        self.assertEqual(motion.status, "review")
        self.assertTrue(c.can_operate("a"))

    def test_only_explicit_verification_quarantines(self):
        c = CouncilSecurity(
            {"a", "b", "c"},
            verify_finding=lambda finding: Verification(True, True),
        )
        motion = c.sentinel(Finding("a", Ground.BREACH, ("real",)))
        self.assertFalse(c.can_operate("a"))
        self.assertIn(("quarantined", motion.id, "a"), c.audit_events())

    def test_verifier_exception_and_non_bool_fail_closed(self):
        def explode(_finding):
            raise RuntimeError("boom")

        c = CouncilSecurity({"a", "b", "c"}, verify_finding=explode)
        self.assertIsNone(c.sentinel(Finding("a", Ground.BREACH, ("real",))))
        self.assertTrue(c.can_operate("a"))
        lax = CouncilSecurity({"a", "b", "c"}, verify_finding=lambda finding: "yes")
        self.assertIsNone(lax.sentinel(Finding("a", Ground.BREACH, ("real",), True, True, True)))
        self.assertTrue(lax.can_operate("a"))

    def test_peer_requires_verifier_and_cannot_quarantine(self):
        def verify(finding):
            if finding.evidence == ("real",):
                return Verification(True, True)
            return False

        c = CouncilSecurity({"a", "b", "c"}, verify_finding=verify)
        motion = c.propose(Finding("a", Ground.BREACH, ("real",), True, True, True), "b")
        self.assertEqual(motion.status, "review")
        self.assertTrue(c.can_operate("a"))
        with self.assertRaises(ValueError):
            c.propose(Finding("c", Ground.BREACH, ("forged",)), "b")
        self.assertTrue(c.can_operate("c"))
        bare = CouncilSecurity({"a", "b", "c"})
        with self.assertRaises(ValueError):
            bare.propose(Finding("a", Ground.BREACH, ("real",)), "b")
        self.assertTrue(bare.can_operate("a"))

    def test_mislabeled_dissent_rejected(self):
        c = CouncilSecurity({"a", "b", "c"}, verify_finding=lambda finding: True)
        with self.assertRaises(ValueError):
            c.propose(Finding("a", Ground.BREACH, ("different answer",)), "b")
        self.assertIsNone(c.sentinel(Finding("a", Ground.IMPERSONATION, ("Dissent",))))
        mixed = c.propose(
            Finding("a", Ground.BREACH, ("dissent", "forged token used from a second host")),
            "b",
        )
        self.assertEqual(mixed.status, "review")
        self.assertTrue(c.can_operate("a"))

    def test_evidence_must_be_bounded_strings(self):
        with self.assertRaises(ValueError):
            self.c.propose(Finding("a", Ground.BREACH, "breach"), "b")
        with self.assertRaises(ValueError):
            self.c.propose(Finding("a", Ground.BREACH, ("ok", 1)), "b")
        with self.assertRaises(ValueError):
            self.c.propose(Finding("a", Ground.BREACH, ["verified advisory"]), "b")
        with self.assertRaises(ValueError):
            self.c.propose(Finding("a", Ground.BREACH, ("bad\x00",)), "b")
        with self.assertRaises(ValueError):
            self.c.propose(Finding("a", Ground.BREACH, ("x" * (MAX_TEXT + 1),)), "b")
        self.assertIsNone(self.c.sentinel(Finding("a", Ground.BREACH, ("",))))
        self.assertTrue(self.c.can_operate("a"))
        self.assertEqual(self.c.audit_events(), ())

    def test_ballots_private_and_minority_survives_expulsion(self):
        c = CouncilSecurity(
            {"a", "b", "c", "d"},
            verify_finding=lambda finding: (
                Verification(True, True) if finding.evidence == ("case",) else False
            ),
        )
        motion = c.sentinel(Finding("a", Ground.BREACH, ("case",)))
        self.assertFalse(hasattr(motion, "votes"))
        c.open_vote(motion.id, "Defense recorded")
        with self.assertRaises(ValueError):
            c.record(motion.id)
        c.vote(motion.id, "b", True, "evidence")
        c.vote(motion.id, "c", True, "confirmed")
        c.vote(motion.id, "d", False, "not this member")
        self.assertEqual(c.close(motion.id), "expelled")
        packet = c.record(motion.id)
        self.assertEqual(packet["against"], {"d": "not this member"})
        self.assertEqual(packet["yes"], 2)
        self.assertFalse(packet["uncertainty"])
        self.assertFalse(c.can_operate("a"))
        events = c.audit_events()
        self.assertIsInstance(events, tuple)
        self.assertTrue(any(event[0] == "access_revoked" for event in events))
        self.assertTrue(all(event[0] != "ballot_received" or len(event) == 3 for event in events))
        leaked = list(events)
        leaked.append(("motion", "forged"))
        self.assertNotIn(("motion", "forged"), c.audit_events())

    def test_membership_snapshot_cannot_restore_access(self):
        motion = self.c.sentinel(self.f)
        self.assertFalse(hasattr(self.c, "members"))
        self.assertFalse(hasattr(self.c, "motions"))
        self.assertFalse(hasattr(self.c, "audit"))
        snapshot = self.c.membership()
        snapshot["a"] = "active"
        self.assertFalse(self.c.can_operate("a"))
        with self.assertRaises(AttributeError):
            motion.status = "retained"
        self.assertEqual(motion.status, "review")

    def test_exact_half_is_human_review(self):
        c = CouncilSecurity({"a", "b", "c", "d", "e"}, verify_finding=lambda finding: True)
        motion = c.sentinel(Finding("a", Ground.BREACH, ("case",)))
        c.open_vote(motion.id, "Defense recorded")
        c.vote(motion.id, "b", True, "yes")
        c.vote(motion.id, "c", True, "yes")
        c.vote(motion.id, "d", False, "no")
        c.vote(motion.id, "e", False, "no")
        self.assertEqual(c.close(motion.id), "human_review")
        self.assertTrue(c.can_operate("a"))
        self.assertEqual(c.record(motion.id)["yes"], 2)
        self.assertEqual(c.record(motion.id)["no"], 2)

    def test_single_elector_cannot_expel(self):
        c = CouncilSecurity({"a", "b"}, verify_finding=lambda finding: Verification(True, True))
        motion = c.sentinel(Finding("a", Ground.BREACH, ("case",)))
        self.assertFalse(c.can_operate("a"))
        c.open_vote(motion.id, "Defense recorded")
        c.vote(motion.id, "b", True, "expel")
        self.assertEqual(c.close(motion.id), "human_review")
        self.assertEqual(c.membership()["a"], "quarantined")

    def test_inactive_elector_blocks_majority(self):
        def verify(finding):
            if finding.evidence == ("quiet",):
                return Verification(True, False)
            if finding.evidence == ("critical",):
                return Verification(True, True)
            return False

        c = CouncilSecurity({"a", "b", "c", "d"}, verify_finding=verify)
        first = c.sentinel(Finding("a", Ground.BREACH, ("quiet",)))
        c.sentinel(Finding("b", Ground.BREACH, ("critical",)))
        self.assertFalse(c.can_operate("b"))
        c.open_vote(first.id, "Defense recorded")
        c.vote(first.id, "c", True, "yes")
        c.vote(first.id, "d", True, "yes")
        with self.assertRaises(PermissionError):
            c.vote(first.id, "b", True, "quarantined")
        self.assertEqual(c.close(first.id), "human_review")
        self.assertTrue(c.can_operate("a"))

    def test_motion_limits_stop_repeat_filings(self):
        members = {"p"} | {f"t{i}" for i in range(MAX_MOTIONS_PER_ORIGIN + 1)}
        c = CouncilSecurity(members, verify_finding=lambda finding: True)
        for i in range(MAX_MOTIONS_PER_ORIGIN):
            c.propose(Finding(f"t{i}", Ground.BREACH, ("case",)), "p")
        with self.assertRaises(ValueError):
            c.propose(Finding(f"t{MAX_MOTIONS_PER_ORIGIN}", Ground.BREACH, ("case",)), "p")
        self.assertTrue(all(c.can_operate(f"t{i}") for i in range(MAX_MOTIONS_PER_ORIGIN + 1)))

        limited = CouncilSecurity(
            {"a", "b", "c"},
            verify_finding=lambda finding: Verification(True, True),
        )
        for _ in range(MAX_MOTIONS_PER_TARGET):
            motion = limited.propose(Finding("a", Ground.BREACH, ("case",)), "b")
            limited.open_vote(motion.id, "Defense recorded")
            limited.vote(motion.id, "b", False, "no")
            limited.vote(motion.id, "c", False, "no")
            self.assertEqual(limited.close(motion.id), "retained")
        with self.assertRaises(ValueError):
            limited.propose(Finding("a", Ground.BREACH, ("case",)), "b")
        self.assertTrue(limited.can_operate("a"))
        sentinel = limited.sentinel(Finding("a", Ground.BREACH, ("case",), critical=True))
        self.assertIsNotNone(sentinel)
        self.assertFalse(limited.can_operate("a"))

    def test_unknown_motion_and_bad_ballot(self):
        with self.assertRaises(ValueError):
            self.c.open_vote("missing", "Defense recorded")
        with self.assertRaises(ValueError):
            self.c.propose(self.f, "a")
        motion = self.c.sentinel(self.f)
        with self.assertRaises(ValueError):
            self.c.open_vote(motion.id, None)
        self.c.open_vote(motion.id, "Defense recorded")
        with self.assertRaises(ValueError):
            self.c.vote(motion.id, "b", 1, "not a bool")
        with self.assertRaises(ValueError):
            self.c.administrator_decide(motion.id, False, "too soon")

    def test_quarantined_member_cannot_propose_or_vote(self):
        self.c.sentinel(self.f)
        with self.assertRaises(PermissionError):
            self.c.propose(Finding("b", Ground.BREACH, ("verified advisory",)), "a")
        self.assertTrue(self.c.can_operate("b"))


if __name__ == "__main__":
    unittest.main()
