"""Conversation boundaries for the ElevenLabs / Sol engine without network calls."""
import threading
import unittest
from unittest.mock import Mock, patch

from stella.live import Audio, GREETING
from stella.sol import SolSession


def reply(text, finished=False):
    task = Mock()
    task.text = text
    task.error = None
    task.cancelled = threading.Event()
    task.ready = threading.Event()
    task.ready.set()
    task.finished = threading.Event()
    if finished:
        task.finished.set()
    task.greeting = False
    return task


class SolConversationTests(unittest.TestCase):
    def test_partial_speech_interrupts_pending_reply_and_commits_only_final_text(self):
        session = SolSession({}, {}, Audio())
        old = reply("ძველი პასუხი")
        old.ready.clear()
        session.reply = old
        with patch.object(session, "start_reply") as start:
            session.process_transcript({"message_type": "partial_transcript", "text": "მოიცადეთ"})
            self.assertTrue(old.cancelled.is_set())
            self.assertFalse(session.audio.downlink)
            self.assertFalse(session.partial)
            self.assertEqual(session.transcript.turns, [])
            session.process_transcript({"message_type": "partial_transcript", "text": "მოიცადეთ, ხვალ"})
            start.assert_not_called()
            session.process_transcript({"message_type": "committed_transcript", "text": "მოიცადეთ, ხვალ დილით."})
            start.assert_called_once_with()
        self.assertEqual(session.transcript.turns, [["caller", "მოიცადეთ, ხვალ დილით."]])

    def test_echo_cannot_cancel_greeting_or_generate_reply(self):
        session = SolSession({}, {}, Audio())
        greeting = reply(GREETING, finished=True)
        greeting.greeting = True
        session.reply = greeting
        session.audio.enqueue(b"\x00\x20" * 100)
        with patch.object(session, "start_reply") as start:
            session.process_transcript({"message_type": "partial_transcript", "text": "მე ვაჟას AI"})
            session.process_transcript({"message_type": "committed_transcript", "text": "მე ვაჟას AI"})
            self.assertFalse(greeting.cancelled.is_set())
            self.assertTrue(session.audio.downlink)
            start.assert_not_called()
            session.audio.take(200)
            session.process_reply(1)
            session.process_reply(1.3)
            self.assertTrue(session.playback_protected())
            session.process_reply(1.5)
            self.assertEqual(session.transcript.turns, [["stella", GREETING]])
            session.process_transcript({"message_type": "committed_transcript", "text": "გამარჯობა"})
            start.assert_called_once_with()

    def test_echo_cannot_cancel_normal_spoken_reply(self):
        session = SolSession({}, {}, Audio())
        task = reply("ვაჟას გადავცემ.", finished=True)
        session.reply = task
        session.audio.enqueue(b"\x00\x20" * 100)
        session.process_transcript({"message_type": "partial_transcript", "text": "ვაჟას"})
        self.assertFalse(task.cancelled.is_set())
        self.assertTrue(session.audio.downlink)

    def test_farewell_waits_for_elevenlabs_audio_playback(self):
        session = SolSession({}, {}, Audio())
        session.reply = reply("მადლობა. ნახვამდის.", finished=True)
        session.audio.enqueue(b"\x00\x20" * 100)
        session.process_reply(1)
        self.assertFalse(session.stop.is_set())
        session.audio.take(200)
        session.process_reply(2)
        self.assertFalse(session.stop.is_set())
        session.process_reply(2.5)
        self.assertTrue(session.stop.is_set())
        self.assertEqual(session.transcript.turns, [["stella", "მადლობა. ნახვამდის."]])
