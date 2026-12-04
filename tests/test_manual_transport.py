import contextlib
import io
import json
import os
import sqlite3
import stat
import sys
import tempfile
import unittest
from pathlib import Path

from highcouncil.manual_transport import (
    PAYLOAD_CAP_ENV,
    PENDING_CAP_ENV,
    PRESENTED_TOKEN_ENV,
    TOKEN_ENV,
    ManualTransport,
    main,
)

TOKEN = "test-token"


class _Case(unittest.TestCase):
    def setUp(self):
        self._saved = {
            TOKEN_ENV: os.environ.get(TOKEN_ENV),
            PRESENTED_TOKEN_ENV: os.environ.get(PRESENTED_TOKEN_ENV),
            PENDING_CAP_ENV: os.environ.get(PENDING_CAP_ENV),
            PAYLOAD_CAP_ENV: os.environ.get(PAYLOAD_CAP_ENV),
        }
        os.environ[TOKEN_ENV] = TOKEN
        os.environ.pop(PRESENTED_TOKEN_ENV, None)
        os.environ.pop(PENDING_CAP_ENV, None)
        os.environ.pop(PAYLOAD_CAP_ENV, None)
        self.tmp = tempfile.TemporaryDirectory()
        self.path = str(Path(self.tmp.name) / "tasks.db")

    def tearDown(self):
        self.tmp.cleanup()
        for name, value in self._saved.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value

    def open(self, **kwargs) -> ManualTransport:
        return ManualTransport(self.path, **kwargs)

    def rows(self, transport: ManualTransport, table: str = "manual_tasks") -> int:
        if table == "submission_keys":
            query = "SELECT COUNT(*) FROM submission_keys"
        else:
            query = "SELECT COUNT(*) FROM manual_tasks"
        return transport.db.execute(query).fetchone()[0]

    def cli(self, argv: list[str]) -> tuple[int, str, str]:
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = main(argv)
        return code, stdout.getvalue(), stderr.getvalue()


class ManualTests(_Case):
    def test_roundtrip(self):
        transport = self.open()
        task = transport.enqueue("grok", "Evaluate claim")
        self.assertIn(task, transport.export_prompt("grok", task, token=TOKEN))
        payload = json.dumps({"task_id": task, "response": "Evidence"})
        with self.assertRaises(ValueError):
            transport.submit("chatgpt", payload, token=TOKEN)
        transport.submit("grok", payload, token=TOKEN)
        with self.assertRaises(ValueError):
            transport.submit("grok", payload, token=TOKEN)
        transport.close()
        transport = self.open()
        self.assertEqual(transport.result(task), "Evidence")
        self.assertEqual(transport.pending("grok", token=TOKEN), [])
        with self.assertRaises(KeyError):
            transport.result(task, agent="chatgpt")
        self.assertEqual(transport.result(task, agent="grok"), "Evidence")
        transport.close()

    def test_old_schema_migrates_and_is_tightened(self):
        raw = sqlite3.connect(self.path)
        raw.execute(
            """CREATE TABLE manual_tasks (
                id TEXT PRIMARY KEY,
                agent TEXT NOT NULL,
                prompt TEXT NOT NULL,
                response TEXT,
                state TEXT NOT NULL DEFAULT 'pending'
            )"""
        )
        raw.execute(
            "INSERT INTO manual_tasks (id, agent, prompt) VALUES ('legacy', 'grok', 'old prompt')"
        )
        raw.commit()
        raw.close()
        os.chmod(self.path, 0o644)
        transport = self.open()
        self.assertEqual(
            transport.pending("grok", token=TOKEN),
            [{"task_id": "legacy", "prompt": "old prompt"}],
        )
        transport.close()
        _assert_private_file(self, Path(self.path))

    def test_quoted_agent_does_not_match_other_rows(self):
        transport = self.open()
        transport.enqueue("grok", "secret prompt")
        found = transport.pending("grok' OR '1'='1", token=TOKEN)
        self.assertEqual(found, [])
        transport.close()


class ManualLimitTests(_Case):
    def test_pending_cap_rejects_without_inserting(self):
        transport = self.open(max_pending=1)
        first = transport.enqueue("grok", "one")
        with self.assertRaises(ValueError) as caught:
            transport.enqueue("grok", "two")
        self.assertIn("pending task cap exceeded", str(caught.exception))
        self.assertEqual(self.rows(transport), 1)
        payload = json.dumps({"task_id": first, "response": "done"})
        transport.submit("grok", payload, token=TOKEN, idempotency_key="done")
        second = transport.enqueue("grok", "two")
        self.assertNotEqual(first, second)
        self.assertEqual(self.rows(transport), 2)
        transport.close()

    def test_default_caps_are_finite(self):
        transport = self.open()
        self.assertEqual(transport.max_pending, 100)
        self.assertEqual(transport.max_payload_bytes, 200_000)
        with self.assertRaises(ValueError) as caught:
            transport.enqueue("grok", "x" * (transport.max_payload_bytes + 1))
        self.assertIn("payload exceeds", str(caught.exception))
        self.assertEqual(self.rows(transport), 0)
        transport.close()

    def test_payload_cap_rejects_submit_and_stays_usable(self):
        transport = self.open(max_payload_bytes=80)
        task = transport.enqueue("grok", "ok")
        huge = json.dumps({"task_id": task, "response": "x" * 80})
        with self.assertRaises(ValueError) as caught:
            transport.submit("grok", huge, token=TOKEN, idempotency_key="huge")
        self.assertIn("payload exceeds", str(caught.exception))
        self.assertIsNone(transport.result(task))
        small = json.dumps({"task_id": task, "response": "ok"})
        result = transport.submit("grok", small, token=TOKEN, idempotency_key="small")
        self.assertEqual(result.response, "ok")
        self.assertFalse(result.replayed)
        transport.close()

    def test_invalid_cap_configuration_is_rejected(self):
        with self.assertRaises(ValueError):
            self.open(max_pending=0)
        os.environ[PENDING_CAP_ENV] = "nope"
        with self.assertRaises(ValueError):
            ManualTransport(self.path)

    def test_expired_tasks_do_not_hold_a_slot(self):
        clock = {"now": 1_000.0}
        transport = self.open(max_pending=1, ttl_seconds=5, clock=lambda: clock["now"])
        task = transport.enqueue("grok", "prompt")
        self.assertEqual(transport.task_status(task), "pending")
        clock["now"] = 1_005.0
        self.assertEqual(transport.task_status(task), "expired")
        self.assertEqual(transport.pending("grok", token=TOKEN), [])
        self.assertIsNone(transport.result(task))
        payload = json.dumps({"task_id": task, "response": "late"})
        with self.assertRaises(ValueError) as caught:
            transport.submit("grok", payload, token=TOKEN, idempotency_key="late")
        self.assertIn("expired", str(caught.exception))
        nxt = transport.enqueue("grok", "next")
        self.assertNotEqual(nxt, task)
        transport.close()


class ManualAuthTests(_Case):
    def test_submit_queue_and_cli_fail_closed_and_reject_bad_tokens(self):
        transport = self.open()
        task = transport.enqueue("grok", "Evaluate claim")
        payload = json.dumps({"task_id": task, "response": "Evidence"})
        os.environ.pop(TOKEN_ENV, None)
        with self.assertRaises(PermissionError):
            transport.submit("grok", payload, token=TOKEN)
        with self.assertRaises(PermissionError):
            transport.pending("grok", token=TOKEN)
        with self.assertRaises(PermissionError):
            transport.export_prompt("grok", task, token=TOKEN)
        still_queued = transport.enqueue("grok", "still queued")
        self.assertNotEqual(still_queued, transport.enqueue("grok", "another"))
        os.environ[TOKEN_ENV] = ""
        with self.assertRaises(PermissionError):
            transport.submit("grok", payload, token="anything")
        os.environ[TOKEN_ENV] = TOKEN
        with self.assertRaises(PermissionError):
            transport.submit("grok", payload)
        with self.assertRaises(PermissionError):
            transport.submit("grok", payload, token="nope")
        with self.assertRaises(PermissionError):
            transport.submit("grok", payload, token="x" * 20)
        transport.close()

        os.environ.pop(TOKEN_ENV, None)
        os.environ[PRESENTED_TOKEN_ENV] = TOKEN
        body = Path(self.tmp.name) / "answer.json"
        body.write_text(payload, encoding="utf-8")
        code, _out, err = self.cli(
            [
                "--db",
                self.path,
                "submit",
                "--agent",
                "grok",
                "--idempotency-key",
                "cli-1",
                "--payload-file",
                str(body),
            ]
        )
        self.assertEqual(code, 1)
        self.assertIn("unset", err)
        os.environ[TOKEN_ENV] = TOKEN
        os.environ[PRESENTED_TOKEN_ENV] = "wrong-token"
        code, _out, err = self.cli(
            [
                "--db",
                self.path,
                "submit",
                "--agent",
                "grok",
                "--idempotency-key",
                "cli-1",
                "--payload-file",
                str(body),
            ]
        )
        self.assertEqual(code, 1)
        self.assertIn("invalid transport token", err)
        os.environ[PRESENTED_TOKEN_ENV] = TOKEN
        code, out, _err = self.cli(
            [
                "--db",
                self.path,
                "submit",
                "--agent",
                "grok",
                "--idempotency-key",
                "cli-1",
                "--payload-file",
                str(body),
            ]
        )
        self.assertEqual(code, 0)
        self.assertIn('"replayed": false', out)
        code, out, _err = self.cli(["--db", self.path, "pending", "--agent", "grok"])
        self.assertEqual(code, 0)
        self.assertNotIn(task, out)

    def test_enqueue_without_a_key_still_allocates_distinct_ids(self):
        os.environ.pop(TOKEN_ENV, None)
        transport = self.open()
        first = transport.enqueue("grok", "one")
        second = transport.enqueue("grok", "two")
        self.assertNotEqual(first, second)
        transport.close()


class ManualIdempotencyTests(_Case):
    def test_repeated_submission_key_returns_the_original_and_does_not_insert(self):
        transport = self.open()
        task = transport.enqueue("grok", "prompt")
        other = transport.enqueue("chatgpt", "other")
        payload = json.dumps({"task_id": task, "response": "Evidence"})
        first = transport.submit("grok", payload, token=TOKEN, idempotency_key="answer-1")
        self.assertFalse(first.replayed)
        altered = json.dumps({"task_id": other, "response": "Overwrite"})
        second = transport.submit(
            "grok",
            altered,
            token=TOKEN,
            idempotency_key="answer-1",
        )
        self.assertTrue(second.replayed)
        self.assertEqual(second.task_id, first.task_id)
        self.assertEqual(second.response, "Evidence")
        self.assertIsNone(transport.result(other))
        self.assertEqual(transport.result(task), "Evidence")
        self.assertEqual(self.rows(transport), 2)
        self.assertEqual(self.rows(transport, "submission_keys"), 1)
        chatgpt = transport.submit(
            "chatgpt",
            json.dumps({"task_id": other, "response": "Separate"}),
            token=TOKEN,
            idempotency_key="answer-1",
        )
        self.assertFalse(chatgpt.replayed)
        self.assertEqual(chatgpt.response, "Separate")
        self.assertEqual(transport.result(task), "Evidence")
        transport.close()

    def test_enqueue_key_reuses_the_original_task(self):
        transport = self.open(max_pending=1)
        task = transport.enqueue("grok", "original", idempotency_key="turn-1")
        again = transport.enqueue("grok", "replacement", idempotency_key="turn-1")
        self.assertEqual(again, task)
        self.assertEqual(self.rows(transport), 1)
        stored = transport.db.execute("SELECT prompt FROM manual_tasks").fetchone()[0]
        self.assertEqual(stored, "original")
        transport.close()


class ManualJsonTests(_Case):
    def test_fenced_json_is_accepted_and_invalid_json_is_a_validation_error(self):
        transport = self.open()
        task = transport.enqueue("grok", "Evaluate claim")
        body = json.dumps({"task_id": task, "response": "Evidence"})
        for wrapped in (
            f"```json\n{body}\n```",
            f"```JSON\n{body}\n```",
            f"```\n{body}\n```",
            f"\n```json\r\n{body}\r\n```\n",
        ):
            fresh = transport.enqueue("grok", "Evaluate claim")
            fenced = wrapped.replace(task, fresh)
            result = transport.submit(
                "grok",
                fenced,
                token=TOKEN,
                idempotency_key=f"fence-{fresh}",
            )
            self.assertEqual(result.response, "Evidence")
            self.assertEqual(transport.result(fresh), "Evidence")
        with self.assertRaises(ValueError) as caught:
            transport.submit("grok", "```json\n{not json}\n```", token=TOKEN)
        self.assertNotIsInstance(caught.exception, json.JSONDecodeError)
        self.assertIn("Invalid JSON", str(caught.exception))
        nested = "[" * 10000 + "]" * 10000
        with self.assertRaises(ValueError) as caught:
            transport.submit("grok", nested, token=TOKEN)
        self.assertNotIsInstance(caught.exception, json.JSONDecodeError)
        transport.close()

        invalid = Path(self.tmp.name) / "bad.json"
        invalid.write_text("```json\n{not json}\n```", encoding="utf-8")
        os.environ[PRESENTED_TOKEN_ENV] = TOKEN
        code, _out, err = self.cli(
            [
                "--db",
                self.path,
                "submit",
                "--agent",
                "grok",
                "--idempotency-key",
                "bad-json",
                "--payload-file",
                str(invalid),
            ]
        )
        self.assertEqual(code, 2)
        self.assertIn("Invalid JSON", err)

    def test_cli_replay_does_not_replace_the_stored_answer(self):
        transport = self.open()
        task = transport.enqueue("grok", "Evaluate claim")
        transport.close()
        original = Path(self.tmp.name) / "original.json"
        original.write_text(
            json.dumps({"task_id": task, "response": "Evidence"}),
            encoding="utf-8",
        )
        replacement = Path(self.tmp.name) / "replacement.json"
        replacement.write_text(
            json.dumps({"task_id": task, "response": "Different"}),
            encoding="utf-8",
        )
        os.environ[PRESENTED_TOKEN_ENV] = TOKEN
        args = [
            "--db",
            self.path,
            "submit",
            "--agent",
            "grok",
            "--idempotency-key",
            "cli-replay",
            "--payload-file",
        ]
        code, out, _err = self.cli([*args, str(original)])
        self.assertEqual(code, 0)
        self.assertIn('"replayed": false', out)
        code, out, _err = self.cli([*args, str(replacement)])
        self.assertEqual(code, 0)
        self.assertIn('"replayed": true', out)
        self.assertIn("Evidence", out)
        self.assertNotIn("Different", out)
        transport = self.open()
        self.assertEqual(transport.result(task), "Evidence")
        self.assertEqual(self.rows(transport), 1)
        self.assertEqual(self.rows(transport, "submission_keys"), 1)
        transport.close()

    def test_stdin_payload_is_utf8_and_rejects_other_encodings(self):
        transport = self.open()
        task = transport.enqueue("grok", "Evaluate claim")
        transport.close()
        os.environ[PRESENTED_TOKEN_ENV] = TOKEN
        payload = json.dumps({"task_id": task, "response": "café"}, ensure_ascii=False)
        code, out, _err = self._cli_stdin(
            [
                "--db",
                self.path,
                "submit",
                "--agent",
                "grok",
                "--idempotency-key",
                "utf8",
                "--payload-file",
                "-",
            ],
            payload.encode("utf-8"),
        )
        self.assertEqual(code, 0)
        self.assertIn("café", out)
        transport = self.open()
        self.assertEqual(transport.result(task), "café")
        transport.close()
        code, _out, err = self._cli_stdin(
            [
                "--db",
                self.path,
                "submit",
                "--agent",
                "grok",
                "--idempotency-key",
                "bad-bytes",
                "--payload-file",
                "-",
            ],
            b"\xff\xfe not utf-8",
        )
        self.assertEqual(code, 2)
        self.assertIn("utf-8", err)

    def _cli_stdin(self, argv: list[str], raw: bytes) -> tuple[int, str, str]:
        previous = sys.stdin
        sys.stdin = _ByteStdin(raw)
        try:
            return self.cli(argv)
        finally:
            sys.stdin = previous


class _ByteStdin:
    def __init__(self, raw: bytes):
        self.buffer = io.BytesIO(raw)


class ManualPermissionTests(_Case):
    @unittest.skipUnless(
        os.name == "posix", "POSIX mode bits are the privacy check on Unix and macOS"
    )
    def test_created_database_and_directory_are_private_under_a_permissive_umask(self):
        previous = os.umask(0)
        try:
            parent = Path(self.tmp.name) / "queue"
            path = parent / "tasks.db"
            transport = ManualTransport(str(path))
            transport.enqueue("grok", "prompt")
            transport.close()
        finally:
            os.umask(previous)
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(parent.stat().st_mode & 0o777, 0o700)
        self.assertTrue(stat.S_ISREG(path.stat().st_mode))

    @unittest.skipUnless(
        os.name == "posix", "POSIX mode bits are the privacy check on Unix and macOS"
    )
    def test_existing_directory_mode_is_left_alone(self):
        parent = Path(self.tmp.name) / "shared"
        parent.mkdir()
        os.chmod(parent, 0o755)
        path = parent / "tasks.db"
        transport = ManualTransport(str(path))
        transport.close()
        self.assertEqual(parent.stat().st_mode & 0o777, 0o755)
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)

    @unittest.skipUnless(
        os.name == "posix", "POSIX mode bits are the privacy check on Unix and macOS"
    )
    def test_reopen_tightens_a_world_readable_file(self):
        transport = self.open()
        transport.close()
        os.chmod(self.path, 0o644)
        transport = self.open()
        transport.close()
        self.assertEqual(Path(self.path).stat().st_mode & 0o777, 0o600)

    def test_symlink_database_path_is_refused(self):
        real = Path(self.tmp.name) / "real.db"
        real.write_text("keep", encoding="utf-8")
        link = Path(self.tmp.name) / "link.db"
        link.symlink_to(real)
        with self.assertRaises(OSError):
            ManualTransport(str(link))
        self.assertEqual(real.read_text(encoding="utf-8"), "keep")


def _assert_private_file(case: unittest.TestCase, path: Path) -> None:
    if os.name == "nt":
        from highcouncil.windows_acl import assert_private

        assert_private(path, is_dir=False)
        return
    mode = path.stat().st_mode
    case.assertTrue(stat.S_ISREG(mode))
    case.assertEqual(mode & 0o777, 0o600)


if __name__ == "__main__":
    unittest.main()
