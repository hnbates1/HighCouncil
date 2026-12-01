import unittest
from highcouncil.security import CouncilSecurity, Finding, Ground

class SecurityTests(unittest.TestCase):
    def setUp(self):
        self.c = CouncilSecurity({"a", "b", "c"})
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
        self.assertFalse(self.c.can_operate("a"))

    def test_missing(self):
        m = self.c.sentinel(self.f)
        self.c.open_vote(m.id, "No response by deadline")
        self.c.vote(m.id, "b", True, "risk")
        self.assertEqual(self.c.close(m.id), "human_review")

    def test_disagreement(self):
        with self.assertRaises(ValueError):
            self.c.propose(Finding("a", "disagreement", ("different answer",)), "b")

if __name__ == "__main__":
    unittest.main()
