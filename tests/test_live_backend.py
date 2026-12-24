"""Offline client-delegation tests using a deferred mock worker."""

import json
import unittest
from unittest.mock import patch

from stella.live_backend import Backend, BackendError, UNAVAILABLE


class Socket:
    def __init__(self):
        self.events = []

    def send(self, payload):
        self.events.append(json.loads(payload))


class BackendTests(unittest.TestCase):
    def setUp(self):
        self.ws = Socket()
        self.backend = Backend({}, "სოფი")
        self.turns = [["stella", "გამარჯობა."]]
        self.jobs = []
        mock_thread = patch("stella.live_backend.threading.Thread", side_effect=self.make_worker)
        self.addCleanup(mock_thread.stop)
        mock_thread.start()
        mock_answer = patch("stella.live_backend.answer", return_value="გისმენთ.")
        self.addCleanup(mock_answer.stop)
        self.answer = mock_answer.start()

    def make_worker(self, target, args, daemon):
        jobs = self.jobs

        class Worker:
            def start(self):
                jobs.append(lambda: target(*args))

        return Worker()

    def event(self, event, now):
        self.backend.observe(self.ws, event, self.turns, now)

    def input(self, text, now, *, start_ms=0, end_ms=100):
        if self.turns[-1][0] == "caller":
            self.turns[-1][1] += text
        else:
            self.turns.append(["caller", text])
        self.event({"type": "session.input_transcript.delta", "delta": text,
                    "start_ms": start_ms, "end_ms": end_ms}, now)

    def delegate(self, item, now, offset_ms=1000):
        self.event({"type": "session.delegation.created", "offset_ms": offset_ms,
                    "delegation": {"target": "client", "id": item}}, now)

    def poll(self, now):
        self.backend.poll(self.ws, self.turns, now)

    def finish(self, now):
        self.jobs.pop(0)()
        self.poll(now)

    def ack(self, now, event_id):
        self.event({"type": "session.commentary.appended", "client_event_id": event_id}, now)

    def test_native_delegation_waits_for_late_transcript_and_commentary_ack(self):
        self.assertTrue(self.backend.allow_audio)
        self.input("ხვალ", 1)
        self.assertFalse(self.backend.allow_audio)
        self.delegate("native", 1.1)
        self.assertEqual(self.ws.events[-1]["type"], "session.thinking.append")
        self.input(" დილით დამირეკოს.", 1.3, start_ms=100, end_ms=200)
        self.poll(1.5)
        self.assertEqual(self.jobs, [])
        self.poll(1.7)
        self.assertEqual(len(self.jobs), 1)
        self.finish(1.9)
        self.answer.assert_called_once_with({}, self.turns, "სოფი")
        reply = self.ws.events[-1]
        self.assertEqual(reply["type"], "session.commentary.append")
        self.assertEqual(reply["delegation_id"], "native")
        self.assertFalse(self.backend.allow_audio)
        self.ack(2, "unrelated")
        self.assertFalse(self.backend.allow_audio)
        self.ack(2.1, reply["event_id"])
        self.assertTrue(self.backend.allow_audio)

    def test_fallback_works_without_native_delegation(self):
        self.input("გამარჯობა", 1)
        self.poll(1.9)
        self.assertEqual(self.jobs, [])
        self.poll(2.1)
        self.finish(2.2)
        self.assertIsNone(self.ws.events[-1]["delegation_id"])
        self.assertFalse(self.backend.allow_audio)
        self.ack(2.3, self.ws.events[-1]["event_id"])
        self.assertTrue(self.backend.allow_audio)

    def test_native_arrival_binds_the_pending_fallback_without_duplicate_reply(self):
        self.input("გთხოვთ", 1)
        self.poll(2.1)
        self.delegate("late_native", 2.2)
        self.poll(2.3)
        self.assertEqual(len(self.jobs), 1)
        self.finish(2.4)
        self.assertEqual(self.ws.events[-1]["delegation_id"], "late_native")
        self.delegate("duplicate", 2.5)
        self.poll(4)
        self.answer.assert_called_once()
        self.assertEqual(sum(event["type"] == "session.commentary.append" for event in self.ws.events), 1)

    def test_changed_transcript_invalidates_an_inflight_result(self):
        self.input("ხვალ", 1)
        self.delegate("original", 1)
        self.poll(1.5)
        self.input(" არა, ზეგ.", 1.6, start_ms=100, end_ms=200)
        self.finish(2)
        self.assertFalse(any(event["type"] == "session.commentary.append" for event in self.ws.events))
        self.assertEqual(len(self.jobs), 1)
        self.finish(2.1)
        self.assertEqual(self.answer.call_args.args[1][-1][1], "ხვალ არა, ზეგ.")
        self.assertEqual(self.ws.events[-1]["type"], "session.commentary.append")

    def test_new_input_invalidates_a_pending_ack(self):
        self.input("გამარჯობა", 1)
        self.poll(2.1)
        self.finish(2.2)
        old = self.ws.events[-1]["event_id"]
        self.input(" სხვა კითხვა მაქვს", 2.3, start_ms=2000, end_ms=2200)
        self.ack(2.4, old)
        self.assertFalse(self.backend.allow_audio)

    def test_backend_exception_becomes_a_safe_spoken_fallback(self):
        self.answer.side_effect = RuntimeError("secret service details")
        self.input("გთხოვთ", 1)
        self.delegate("item", 1.1)
        self.poll(1.5)
        self.finish(1.6)
        self.assertEqual(self.ws.events[-1]["content"], UNAVAILABLE)
        self.ack(1.7, self.ws.events[-1]["event_id"])
        self.assertTrue(self.backend.allow_audio)

    def test_missing_commentary_ack_stops_instead_of_releasing_audio(self):
        self.input("გთხოვთ", 1)
        self.poll(2.1)
        self.finish(2.2)
        with self.assertRaisesRegex(BackendError, "commentary_ack_timeout"):
            self.poll(7.3)
        self.assertFalse(self.backend.allow_audio)
