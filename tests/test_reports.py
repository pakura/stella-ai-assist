import importlib.util
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch
from stella import live, reports, telegram


class ReportTests(unittest.TestCase):
    def setUp(self):
        self.job = dict(start=time.time(), number="anonymous", duration=46, partial=False,
                        turns=[["stella", "hello"], ["caller", "private words"]])

    def test_deltas(self):
        t = live.Transcript()
        for role, text in [("output", "hi"), ("input", "call"), ("input", " back")]:
            t.add(dict(type="session."+role+"_transcript.delta", delta=text))
        self.assertEqual(t.turns, [["stella", "hi"], ["caller", "call back"]])

    def test_permission(self):
        with patch.object(reports, "summarize", return_value=None):
            text = reports.report(self.job)
            self.assertNotIn("anonymous", text)
            self.assertNotIn("private words", text)
        with patch.object(reports, "summarize") as model:
            self.job["turns"] = [["stella", "hello"]]
            self.assertIn("უცნობია", reports.report(self.job))
            model.assert_not_called()

    def test_pair_only_private(self):
        cmd = "/start once"
        msg = {"from": {"id": 55, "is_bot": False}, "chat": {"id":55, "type":"private"}, "text":cmd}
        self.assertIsNone(telegram.pairing_owner(msg, cmd+"wrong"))
        self.assertEqual(telegram.pairing_owner(msg, cmd), 55)
        for change in ({"type":"group"}, {"id":66}):
            self.assertIsNone(telegram.pairing_owner(dict(msg, chat={**msg["chat"], **change}), cmd))

    @unittest.skipUnless(importlib.util.find_spec("cryptography"), "voice environment needed")
    def test_delivery_retries_from_encrypted_summary(self):
        from cryptography.fernet import Fernet
        with tempfile.TemporaryDirectory() as folder:
            q = reports.Outbox(Path(folder), Fernet(Fernet.generate_key()))
            q.submit(self.job)
            path, = Path(folder).glob("*.pending")
            self.assertNotIn(b"private words", path.read_bytes())
            with patch.object(reports, "summarize", return_value="message") as model, \
                    patch.object(telegram, "send", side_effect=[TimeoutError, None]) as deliver:
                with self.assertRaises(TimeoutError):
                    q.process(path)
                self.assertNotIn(b"message", path.read_bytes())
                self.assertNotIn(b"private words", q.box.decrypt(path.read_bytes()))
                q.process(path)
                self.assertFalse(path.exists())
                model.assert_called_once()
                self.assertEqual(deliver.call_count, 2)


if __name__ == "__main__":
    unittest.main()
