import json
import tempfile
import unittest
from pathlib import Path
from highcouncil.manual_transport import ManualTransport

class ManualTests(unittest.TestCase):
    def test_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = str(Path(tmp) / "tasks.db")
            t = ManualTransport(path)
            task = t.enqueue("grok", "Evaluate claim")
            self.assertIn(task, t.export_prompt("grok", task))
            payload = json.dumps({"task_id": task, "response": "Evidence"})
            with self.assertRaises(ValueError):
                t.submit("chatgpt", payload)
            t.submit("grok", payload)
            with self.assertRaises(ValueError):
                t.submit("grok", payload)
            t.close()
            t = ManualTransport(path)
            self.assertEqual(t.result(task), "Evidence")
            self.assertEqual(t.pending("grok"), [])
            t.close()
