"""Offline loopback. Two local SIP endpoints and a fake Live connection."""
import importlib.util
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from stella import connect, contacts
from stella.live import Audio, CallEnd, FRAME, GREETING, SILENCE, Session, Transcript, start_event
from stella.voice_setup import validate

NUMBER = "+995500000000"
LOCAL = "127.0.0.1"
HAVE_SIP = importlib.util.find_spec("pjsua2") is not None


class AudioTests(unittest.TestCase):
    def test_playback_preserves_order_and_pads(self):
        audio = Audio()
        audio.enqueue(b"12")
        audio.enqueue(b"34")
        self.assertEqual(audio.take(3), b"123")
        self.assertEqual(audio.take(3), b"4\0\0")
        self.assertEqual(audio.played, 4)

    def test_config_requires_caller(self):
        config = dict(key="sk-" + "a"*24, user="test", password="fixture", did="+995320000000")
        self.assertFalse(validate(config))
        self.assertTrue(validate(dict(config, caller=NUMBER)))


class CallEndTests(unittest.TestCase):
    def test_caller_farewell_does_not_close_call(self):
        ending, audio = CallEnd(), Audio()
        ending.observe({"type": "session.input_transcript.delta", "delta": "ნახვამდის."}, 1)
        self.assertFalse(ending.ready(audio, 20))

    def test_split_farewell_waits_for_playback_and_late_audio(self):
        ending, audio = CallEnd(), Audio()
        ending.observe({"type": "session.output_transcript.delta", "delta": "მადლობა. ნახვა"}, 1)
        self.assertFalse(ending.ready(audio, 2))
        ending.observe({"type": "session.output_transcript.delta", "delta": "მდის."}, 2)
        audio.enqueue(b"12")
        self.assertFalse(ending.ready(audio, 4))
        audio.take(2)
        ending.observe({"type": "session.output_audio.delta"}, 4, speaking=True)
        self.assertFalse(ending.ready(audio, 4.5))
        self.assertTrue(ending.ready(audio, 5.1))

    def test_missing_playback_has_bounded_wait(self):
        ending, audio = CallEnd(), Audio()
        ending.observe({"type": "session.output_transcript.delta", "delta": "ნახვამდის"}, 1)
        audio.enqueue(b"12")
        self.assertFalse(ending.ready(audio, 8))
        self.assertTrue(ending.ready(audio, 9))

    def test_late_farewell_audio_is_not_cut_off_by_deadline(self):
        ending, audio = CallEnd(), Audio()
        ending.observe({"type": "session.output_transcript.delta", "delta": "ნახვამდის."}, 1)
        ending.observe({"type": "session.output_audio.delta"}, 8.5, speaking=True)
        audio.enqueue(b"12")
        self.assertFalse(ending.ready(audio, 10))
        audio.take(2)
        self.assertTrue(ending.ready(audio, 10))

    def test_continuous_silent_audio_does_not_keep_line_open(self):
        ending, audio = CallEnd(), Audio()
        ending.observe({"type": "session.output_transcript.delta", "delta": "ნახვამდის."}, 1)
        audio.enqueue(b"12")
        audio.take(2)
        for now in (1.5, 2, 2.5):
            speaking = audio.enqueue(SILENCE)
            ending.observe({"type": "session.output_audio.delta"}, now, speaking=speaking)
        self.assertTrue(audio.downlink)
        self.assertTrue(ending.ready(audio, 2.5))

    def test_farewell_fragments_cannot_cross_caller_turn(self):
        ending, audio = CallEnd(), Audio()
        ending.observe({"type": "session.output_transcript.delta", "delta": "ნახვა"}, 1)
        ending.observe({"type": "session.input_transcript.delta", "delta": "მოიცადეთ"}, 2)
        ending.observe({"type": "session.output_transcript.delta", "delta": "მდის"}, 3)
        self.assertFalse(ending.ready(audio, 20))

    def test_session_finalizes_after_spoken_farewell(self):
        import json
        live = Session("dummy", Audio())
        clock = [0]
        events = iter([
            {"type": "session.started", "session": {"model": "fixture"}},
            {"type": "session.output_transcript.delta", "delta": "ნახვამდის."},
            {"type": "session.closed"},
        ])

        def receive_event(ws, timeout):
            return next(events)

        def monotonic():
            clock[0] += 1.1
            return clock[0]

        with (patch("stella.live.connect_live") as connect,
              patch("stella.live.receive", side_effect=receive_event),
              patch("stella.live.time.monotonic", side_effect=monotonic)):
            live.run()
        messages = [json.loads(call.args[0]) for call in connect.return_value.__enter__.return_value.send.call_args_list]
        self.assertEqual(messages[-1], {"type": "session.close"})
        self.assertTrue(live.stop.is_set())
        self.assertIsNone(live.error)
        self.assertEqual(live.transcript.turns, [["stella", "ნახვამდის."]])


class FakeLive(threading.Thread):
    def __init__(self, key, audio, *, caller_name=None):
        super().__init__(daemon=True)
        self.ready = threading.Event()
        self.stop = threading.Event()
        self.audio = audio
        self.caller_name = caller_name
        self.error = None
        self.transcript = Transcript()

    def run(self):
        self.ready.set()
        end = time.monotonic() + 6
        while time.monotonic() < end and not self.stop.wait(0.02):
            self.audio.enqueue(b"\0\x20\0\x20\0\x20\0\xe0\0\xe0\0\xe0" * (FRAME // 12))
            while self.audio.uplink:
                if self.audio.uplink.popleft() != SILENCE:
                    self.audio.sent += FRAME
        self.stop.set()


@unittest.skipUnless(HAVE_SIP, "install the optional voice environment")
class PhoneTests(unittest.TestCase):
    def test_caller_name_lookup_reads_current_database(self):
        from stella.phone import lookup_caller_name, number_from_uri
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "test.sqlite3"
            with closing(connect(path, initialize=True)) as db, patch.dict(os.environ, STELLA_CONTACT_DB=str(path)):
                self.assertIsNone(lookup_caller_name(NUMBER))
                with db:
                    contacts.add_contact(db, id="test", name="სოფო მაგალითი", relationship="ტესტი",
                                         preferred_name="სოფი", phones=[NUMBER], profile="private fixture")
                for form in (NUMBER, NUMBER[1:], NUMBER[4:], "00" + NUMBER[1:]):
                    self.assertEqual(lookup_caller_name(number_from_uri(f'"Ignored" <sip:{form}@test>')), "სოფი")
                self.assertIsNone(lookup_caller_name(number_from_uri(f'"{NUMBER}" <sip:anonymous@test>')))
                self.assertIsNone(lookup_caller_name("+995500000001"))
                with db:
                    db.execute("UPDATE contacts SET preferred_name=NULL WHERE id='test'")
                self.assertEqual(lookup_caller_name(NUMBER), "სოფო")
                with db:
                    db.execute("DELETE FROM contacts WHERE id='test'")
                self.assertIsNone(lookup_caller_name(NUMBER))

    def test_caller_name_is_only_added_to_named_session(self):
        named = start_event("სოფი")["session"]
        unknown = start_event()["session"]
        self.assertIn("სოფი", named["instructions"])
        self.assertNotIn("სოფი", unknown["instructions"])
        self.assertEqual(named["input"], unknown["input"])
        self.assertIn(GREETING, unknown["input"][0]["content"][0]["text"])

    def test_registration_refresh(self):
        from stella.phone import RegistrationWatch
        watch = RegistrationWatch()
        now = time.time()
        watch.check(now, False)
        watch.check(now+5, True)
        watch.check(now+20, False)
        watch.check(now+31, False)
        with self.assertRaises(SystemExit):
            watch.check(now+41, False)
        with self.assertRaises(SystemExit):
            RegistrationWatch().check(now+40, True)

    def test_filter(self):
        from stella.phone import PROXY, allowed
        for fmt in (NUMBER, NUMBER[1:], NUMBER[4:]):
            self.assertTrue(allowed(PROXY+":5060", f'"test" <sip:{fmt}@test>', NUMBER))
        self.assertFalse(allowed(LOCAL, f"sip:{NUMBER}@test", NUMBER))
        self.assertFalse(allowed(PROXY, f'"{NUMBER}" <sip:anonymous@test>', NUMBER))
        self.assertFalse(allowed(PROXY, f"sip:{NUMBER}1@test", NUMBER))

    def test_sip_loopback(self):
        import stella.phone as p
        ep = p.pj.Endpoint()
        tid = p.start_endpoint(ep, LOCAL)
        port = ep.transportGetInfo(tid).localAddress.split(":")[-1]
        queue = unittest.mock.Mock()
        line = p.Line({"caller": "+995599999999", "key": "dummy"}, False, queue)
        opts = p.pj.AccountConfig()
        opts.idUri = "sip:receiver@" + LOCAL
        opts.mediaConfig.transportConfig.boundAddress = LOCAL
        line.create(opts)
        try:
            for caller_name in ("სოფი", None):
                with (patch.object(p, "PROXY", LOCAL), patch.object(p, "Session", FakeLive),
                      patch.object(p, "lookup_caller_name", return_value=caller_name) as lookup,
                      subprocess.Popen([sys.executable, "-m", "tests.test_phone", port]) as peer):
                    import threading
                    timer = threading.Timer(12, p.STOP.set)
                    timer.start()
                    try:
                        line.answer_one(ep)
                        self.assertEqual(peer.wait(timeout=10), 0)
                        self.assertGreater(line.live.audio.sent, 0)
                        self.assertGreater(line.live.audio.played, 0)
                        self.assertEqual(line.live.caller_name, caller_name)
                        lookup.assert_called_once_with(NUMBER)
                        line.finish_call(ep)
                        self.assertIsNone(line.call)
                    finally:
                        timer.cancel()
                        p.STOP.clear()
            self.assertEqual(queue.submit.call_count, 2)
            self.assertEqual(queue.submit.call_args.args[0]["number"], NUMBER)
        finally:
            line.cleanup(ep)
            del line
            ep.libDestroy()


def dial_local(port):
    import stella.phone as p
    ep = p.pj.Endpoint()
    p.start_endpoint(ep, LOCAL)
    account = p.pj.Account()
    opts = p.pj.AccountConfig()
    opts.idUri = f"sip:{NUMBER}@{LOCAL}"
    opts.mediaConfig.transportConfig.boundAddress = LOCAL
    account.create(opts)
    call = p.Incoming(account, -1)
    audio = Audio()
    echoed = False
    try:
        call.makeCall(f"sip:receiver@{LOCAL}:{int(port)}", p.pj.CallOpParam(True))
        end = time.monotonic() + 5
        while time.monotonic() < end and not call.disconnected:
            ep.libHandleEvents(10)
            if call.disconnected:
                break
            if call.port is None:
                call.connect_audio(audio)
            while audio.uplink:
                frame = audio.uplink.popleft()
                if frame != SILENCE:
                    echoed = True
                audio.enqueue(frame)
        if not call.disconnected:
            call.hangup(p.status(0))
            for _ in range(10):
                ep.libHandleEvents(20)
    finally:
        call.media = call.port = None
        del call
        account.shutdown()
        del account
        ep.libDestroy()
    return 0 if echoed else 1


if __name__ == "__main__":
    sys.exit(dial_local(sys.argv[1]))
