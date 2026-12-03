import unittest
from highcouncil.security import CouncilSecurity, Finding, Ground

class SecurityTests(unittest.TestCase):
    def setUp(self):
        self.c = CouncilSecurity({"a", "b", "c"}, verify_finding=lambda f: f.evidence == ("verified advisory",))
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

    def test_peer_cannot_quarantine(self):
        self.c.propose(self.f, "b")
        self.assertTrue(self.c.can_operate("a"))

    def test_verifier_fails_closed(self):
        c = CouncilSecurity({"a", "b", "c"})
        self.assertIsNone(c.sentinel(self.f))
        self.assertTrue(c.can_operate("a"))
        self.assertIsNone(self.c.sentinel(Finding("a", Ground.BREACH, ("forged",), True, True, True)))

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

if __name__ == "__main__":
    unittest.main()
