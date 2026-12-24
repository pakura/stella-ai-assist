"""Asynchronous client delegation from GPT-Live to Stella's Sol backend.

The Live session thread owns all WebSocket operations and decisions about
playback. The worker only prepares text using a snapshot of the transcript.
"""

import json
import threading
from queue import Empty, Queue


NATIVE_SETTLE = 0.35
FALLBACK_SETTLE = 1.0
TRANSCRIPT_TIMEOUT = 3.0
ACK_TIMEOUT = 5.0
LATE_TRANSCRIPT_MS = 350
UNAVAILABLE = "ვწუხვარ, ამ მომენტში პასუხს ვერ მოვამზადებ. მადლობა ზარისთვის. ნახვამდის."
REPEAT = "ვერ გავიგე, თუ შეიძლება, გაიმეორეთ."


class BackendError(Exception):
    pass


def answer(config, turns, caller_name):
    # Avoid a circular import while live.py defines the shared prompt helpers.
    from .sol import answer as sol_answer

    return sol_answer(config, turns, caller_name)


class Backend:
    def __init__(self, config, caller_name=None):
        self.config = config
        self.caller_name = caller_name
        self.allow_audio = True  # The initial greeting does not require Sol.
        self._revision = 0
        self._sent_revision = 0
        self._last_input = None
        self._last_input_end = None
        self._native = None  # (delegation id, arrival time, timeline offset)
        self._candidate = None
        self._delegations = set()
        self._working = None
        self._results = Queue()
        self._ack = None  # (client event id, deadline)
        self._counter = 0
        self._stopped = False

    def _send(self, ws, kind, delegation_id, content):
        self._counter += 1
        event_id = f"stella_backend_{self._counter}"
        ws.send(json.dumps({"type": kind, "event_id": event_id,
                            "delegation_id": delegation_id, "content": content}, ensure_ascii=False))
        return event_id

    def observe(self, ws, event, turns, now):
        """Observe server events after the caller's transcript was recorded."""
        if self._stopped:
            return
        kind = event.get("type")
        if kind == "session.input_transcript.delta" and event.get("delta", "").strip():
            self._observe_input(event, now)
        elif kind == "session.delegation.created":
            self._observe_delegation(ws, event, now)
        elif kind == "session.commentary.appended" and self._ack:
            if event.get("client_event_id") == self._ack[0]:
                self._ack = None
                self.allow_audio = True

    def _observe_input(self, event, now):
        start_ms = event.get("start_ms")
        end_ms = event.get("end_ms")
        if self._revision and self._sent_revision == self._revision:
            # Caller audio arrived after a reply was selected. A delegation that
            # arrived before this transcript may belong to the next utterance.
            self._native = None
            if self._candidate is not None:
                _, arrived, offset_ms = self._candidate
                if now - arrived <= TRANSCRIPT_TIMEOUT and (
                    offset_ms is None or start_ms is None or offset_ms >= start_ms - LATE_TRANSCRIPT_MS
                ):
                    self._native = self._candidate
            self._candidate = None
        elif self._native is not None:
            _, _, offset_ms = self._native
            # A sufficiently newer utterance supersedes the original request.
            # Fragments from audio preceding the delegation can arrive late.
            if start_ms is not None and offset_ms is not None and start_ms > offset_ms + LATE_TRANSCRIPT_MS:
                self._native = None
        self._revision += 1
        self._last_input = now
        if end_ms is not None:
            self._last_input_end = end_ms
        self._ack = None
        self.allow_audio = False

    def _observe_delegation(self, ws, event, now):
        delegation = event.get("delegation", {})
        delegation_id = delegation.get("id")
        if (delegation.get("target") != "client" or not isinstance(delegation_id, str)
                or not delegation_id or delegation_id in self._delegations):
            return
        self._delegations.add(delegation_id)
        # A thinking append cancels the model's automatic spoken acknowledgement.
        self._send(ws, "session.thinking.append", delegation_id,
                   "Backend is preparing the exact reply. Do not speak until its commentary arrives.")
        offset_ms = event.get("offset_ms")
        native = (delegation_id, now, offset_ms)
        if self._revision and self._sent_revision == self._revision:
            # Ignore a late delegation for a reply already sent. Retain its ID
            # briefly in case the next caller transcript is simply delayed.
            self._candidate = native
            return
        if (offset_ms is not None and self._last_input_end is not None
                and offset_ms + LATE_TRANSCRIPT_MS < self._last_input_end):
            return
        # Bind a native delegation even if the app-owned fallback already has a
        # worker in flight. It still uses the same transcript and emits once.
        self._native = native
        self.allow_audio = False

    def _worker(self, revision, turns):
        try:
            text = answer(self.config, turns, self.caller_name)
            if not isinstance(text, str) or not text.strip() or len(text) > 450:
                raise BackendError("invalid_spoken_reply")
            text = text.strip()
            # sol.answer() verifies the returned model and service tier.
            print("Sol reply generated gpt-6.2-sol ultrafast", flush=True)
        except Exception:
            # Neither backend exception details nor credentials enter speech.
            print("Sol delegation failed", flush=True)
            text = UNAVAILABLE
        self._results.put((revision, text))

    def _emit(self, ws, text, now):
        delegation_id = self._native[0] if self._native is not None else None
        event_id = self._send(ws, "session.commentary.append", delegation_id, text)
        self._ack = (event_id, now + ACK_TIMEOUT)
        self._native = None
        self._sent_revision = self._revision
        self.allow_audio = False
        print("Sol reply handed to Live", flush=True)

    def poll(self, ws, turns, now):
        """Drain worker results and schedule settled requests without blocking audio."""
        if self._stopped:
            return
        if self._ack is not None and now >= self._ack[1]:
            raise BackendError("commentary_ack_timeout")
        try:
            revision, text = self._results.get_nowait()
        except Empty:
            pass
        else:
            self._working = None
            if revision == self._revision and revision != self._sent_revision:
                self._emit(ws, text, now)
                return
        if self._last_input is None:
            if self._native and now - self._native[1] >= TRANSCRIPT_TIMEOUT:
                self._emit(ws, REPEAT, now)
            return
        if self._working is not None or self._sent_revision == self._revision:
            return
        if self._native:
            if now - max(self._last_input, self._native[1]) < NATIVE_SETTLE:
                return
        elif now - self._last_input < FALLBACK_SETTLE:
            return
        else:
            print("Live delegation missing; requesting Sol directly", flush=True)
        snapshot = [list(turn) for turn in turns]
        self._working = self._revision
        threading.Thread(target=self._worker, args=(self._working, snapshot), daemon=True).start()

    def stop(self):
        self._stopped = True
        self.allow_audio = False
