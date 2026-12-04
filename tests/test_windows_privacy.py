"""NTFS privacy checks. These do not run on POSIX, and the POSIX mode tests do not run here."""

import os
import tempfile
import unittest
from pathlib import Path

from highcouncil.manual_transport import ManualTransport

EVERYONE = "S-1-1-0"


@unittest.skipUnless(os.name == "nt", "NTFS DACLs are the privacy check on Windows")
class WindowsPrivacyTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.token = os.environ.get("HIGHCOUNCIL_TRANSPORT_TOKEN")
        os.environ["HIGHCOUNCIL_TRANSPORT_TOKEN"] = "test-token"

    def tearDown(self):
        self.tmp.cleanup()
        if self.token is None:
            os.environ.pop("HIGHCOUNCIL_TRANSPORT_TOKEN", None)
        else:
            os.environ["HIGHCOUNCIL_TRANSPORT_TOKEN"] = self.token

    def test_fresh_database_and_created_directory_are_private(self):
        from highcouncil.windows_acl import assert_private

        parent = Path(self.tmp.name) / "queue"
        path = parent / "tasks.db"
        transport = ManualTransport(str(path))
        transport.enqueue("grok", "prompt")
        transport.close()
        assert_private(path, is_dir=False)
        assert_private(parent, is_dir=True)

    def test_reopen_removes_an_everyone_ace(self):
        from highcouncil.windows_acl import allow_sid_strings, assert_private, grant_extra_allow

        path = Path(self.tmp.name) / "tasks.db"
        transport = ManualTransport(str(path))
        transport.close()
        grant_extra_allow(path, EVERYONE, is_dir=False)
        self.assertIn(EVERYONE, allow_sid_strings(path))
        transport = ManualTransport(str(path))
        transport.close()
        self.assertNotIn(EVERYONE, allow_sid_strings(path))
        assert_private(path, is_dir=False)

    def test_existing_directory_acl_is_left_alone(self):
        from highcouncil.windows_acl import allow_sid_strings, assert_private, grant_extra_allow

        parent = Path(self.tmp.name) / "shared"
        parent.mkdir()
        grant_extra_allow(parent, EVERYONE, is_dir=True)
        before = allow_sid_strings(parent)
        self.assertIn(EVERYONE, before)
        transport = ManualTransport(str(parent / "tasks.db"))
        transport.close()
        self.assertEqual(allow_sid_strings(parent), before)
        assert_private(parent / "tasks.db", is_dir=False)
        self.assertNotIn(EVERYONE, allow_sid_strings(parent / "tasks.db"))

    def test_reparse_point_is_refused(self):
        real = Path(self.tmp.name) / "real.db"
        real.write_text("keep", encoding="utf-8")
        link = Path(self.tmp.name) / "link.db"
        os.symlink(real, link)
        with self.assertRaises(OSError):
            ManualTransport(str(link))
        self.assertEqual(real.read_text(encoding="utf-8"), "keep")


if __name__ == "__main__":
    unittest.main()
