"""ElevenLabs speech recognition and synthesis with GPT-6.2 Sol text responses."""
import json
import ssl
import threading
import time
import urllib.error
import urllib.request

from .eleven import connect_recognition, recognition_event, send_audio, stream_speech
from .live import Audio, FRAME, GREETING, SILENCE, Transcript, start_event
from .voice_setup import read_eleven_config, read_sol_config, validate_eleven, validate_sol

MODEL = "gpt-6.2-sol"
TIER = "ultrafast"
PLAYBACK_GUARD = 0.45


def answer(config, turns, caller_name):
    import certifi

    instructions = start_event(caller_name)["session"]["instructions"]
    instructions += ("\nზარის საწყისი მისალმება უკვე შესრულებულია. ახლა მხოლოდ დამრეკველის ბოლო "
                     "რეპლიკას უპასუხე. დააბრუნე მხოლოდ ის ქართული ტექსტი, რომელიც ხმამაღლა უნდა წარმოთქვა, "
                     "სათაურების, Markdown-ის, კომენტარების ან ხმოვანი ეფექტების მითითებების გარეშე.")
    messages = [{"role": "developer", "content": instructions}]
    messages.extend({"role": "user" if who == "caller" else "assistant", "content": text}
                    for who, text in turns)
    body = {"model": MODEL, "service_tier": TIER, "store": False,
            "reasoning": {"effort": "low"}, "max_output_tokens": 1024, "input": messages}
    req = urllib.request.Request("https://api.openai.com/v1/responses", data=json.dumps(body).encode(),
                                 headers={"Authorization": "Bearer " + config["key"],
                                          "Content-Type": "application/json"})
    with urllib.request.urlopen(req, context=ssl.create_default_context(cafile=certifi.where()), timeout=18) as res:
        result = json.load(res)
    if result.get("model") != MODEL or result.get("service_tier") != TIER or result.get("status") != "completed":
        raise RuntimeError("Unexpected response model, tier or status")
    text = "".join(part["text"] for output in result.get("output", []) if output.get("type") == "message"
                   for part in output.get("content", []) if part.get("type") == "output_text").strip()
    if not text or len(text) > 1600:
        raise RuntimeError("Empty or excessive spoken response")
    return text


class Reply(threading.Thread):
    def __init__(self, session, *, greeting=False):
        super().__init__(daemon=True)
        self.session = session
        self.turns = [list(turn) for turn in session.transcript.turns]
        self.greeting = greeting
        self.cancelled = threading.Event()
        self.ready = threading.Event()
        self.finished = threading.Event()
        self.error = None
        self.text = None

    def run(self):
        try:
            self.text = GREETING if self.greeting else answer(self.session.sol, self.turns, self.session.caller_name)
            if self.cancelled.is_set():
                return
            if not self.greeting:
                print("Sol reply generated", MODEL, TIER, flush=True)
            for pcm in stream_speech(self.session.eleven, self.text, self.cancelled):
                with self.session.guard:
                    if self.cancelled.is_set():
                        return
                    if self.session.audio.enqueue(pcm):
                        self.ready.set()
            if not self.cancelled.is_set() and not self.ready.is_set():
                raise RuntimeError("No spoken audio")
        except Exception as error:
            if not self.cancelled.is_set():
                self.error = type(error).__name__
                if isinstance(error, urllib.error.HTTPError):
                    self.error += " HTTP " + str(error.code)
        finally:
            self.finished.set()


class SolSession(threading.Thread):
    """One call; audio reaches ElevenLabs, only committed text reaches Sol."""
    def __init__(self, sol, eleven, audio, *, caller_name=None):
        super().__init__(daemon=True)
        self.sol = sol
        self.eleven = eleven
        self.audio = audio
        self.audio.buffer_limit = 48000 * 20
        self.caller_name = caller_name
        self.ready = threading.Event()
        self.stop = threading.Event()
        self.guard = threading.Lock()
        self.transcript = Transcript()
        self.error = None
        self.partial = False
        self.reply = None
        self.heard_partial = False
        self.last_partial = ""
        self.drain_since = None
        self.ignored_during_playback = False

    def record(self, who, text):
        kind = "session.input_transcript.delta" if who == "caller" else "session.output_transcript.delta"
        if self.transcript.turns and self.transcript.turns[-1][0] == who:
            text = " " + text
        self.transcript.add({"type": kind, "delta": text})

    def start_reply(self, *, greeting=False):
        self.reply = Reply(self, greeting=greeting)
        self.drain_since = None
        self.ignored_during_playback = False
        self.reply.start()

    def playback_protected(self):
        """Do not transcribe the telephone's echo while Stella is speaking."""
        return self.reply is not None and (self.reply.greeting or self.reply.ready.is_set())

    def interrupt(self):
        if self.reply is None:
            return
        task = self.reply
        with self.guard:
            with self.audio.lock:
                drained = not self.audio.downlink
            task.cancelled.set()
            self.audio.discard()
        if task.finished.is_set() and task.ready.is_set() and drained and not task.error:
            self.record("stella", task.text)
        elif task.ready.is_set():
            self.partial = True
        self.reply = None
        self.drain_since = None

    def process_reply(self, now):
        task = self.reply
        if task is None:
            return
        if task.error:
            raise RuntimeError(task.error)
        if task.greeting and task.ready.is_set():
            self.ready.set()
        if not task.finished.is_set():
            return
        with self.audio.lock:
            drained = not self.audio.downlink
        if not drained:
            self.drain_since = None
            return
        if self.drain_since is None:
            self.drain_since = now
            return
        if now - self.drain_since < PLAYBACK_GUARD:
            return
        self.record("stella", task.text)
        print("Stella audio playback completed", "greeting" if task.greeting else "reply", flush=True)
        self.reply = None
        self.drain_since = None
        if task.text.rstrip(".!?… \n").endswith("ნახვამდის"):
            self.stop.set()

    def process_transcript(self, event):
        text = event.get("text", "").strip()
        kind = event.get("message_type")
        if self.playback_protected():
            if text and not self.ignored_during_playback:
                print("Ignored recognition during Stella playback", flush=True)
                self.ignored_during_playback = True
            return
        if kind == "partial_transcript" and text:
            self.last_partial = text
            if not self.heard_partial:
                self.heard_partial = True
                self.interrupt()
        elif kind == "committed_transcript":
            self.heard_partial = False
            self.last_partial = ""
            if text:
                self.interrupt()
                self.record("caller", text)
                self.start_reply()

    def run(self):
        try:
            with connect_recognition(self.eleven) as ws:
                if recognition_event(ws, 5).get("message_type") != "session_started":
                    raise RuntimeError("Recognition startup failed")
                print("ElevenLabs recognition ready", flush=True)
                self.start_reply(greeting=True)
                self.exchange(ws)
        except Exception as error:
            if self.reply and self.reply.error:
                self.error = self.reply.error
            else:
                self.error = type(error).__name__
        finally:
            self.interrupt()
            self.stop.set()

    def exchange(self, ws):
        tick = time.monotonic()
        chunks = bytearray()
        while not self.stop.is_set():
            now = time.monotonic()
            self.process_reply(now)
            if self.stop.is_set():
                break
            if now >= tick:
                pcm = self.audio.pull()
                if self.playback_protected():
                    # Keep the recognition connection alive with silence. Echo from
                    # remote telephone speakers is otherwise mistaken for a caller.
                    pcm = SILENCE
                chunks.extend(pcm)
                if len(chunks) >= FRAME * 5:
                    send_audio(ws, chunks)
                    chunks.clear()
                tick = max(tick + 0.02, now + 0.01)
            try:
                event = recognition_event(ws, max(0.001, tick - time.monotonic()))
            except TimeoutError:
                continue
            self.process_transcript(event)
        if self.last_partial:
            # Preserve the caller's last words if they hang up mid-utterance.
            send_audio(ws, chunks or SILENCE, commit=True)
            until = time.monotonic() + 2
            while time.monotonic() < until:
                try:
                    event = recognition_event(ws, max(0.001, until - time.monotonic()))
                except TimeoutError:
                    break
                if event.get("message_type") == "committed_transcript":
                    text = event.get("text", "").strip()
                    if text:
                        self.record("caller", text)
                        self.last_partial = ""
                    break
        if self.last_partial:
            self.record("caller", self.last_partial)
            self.partial = True


if __name__ == "__main__":
    sol, eleven = read_sol_config(), read_eleven_config()
    if not validate_sol(sol) or not validate_eleven(eleven):
        raise SystemExit("Stella Sol and ElevenLabs credentials are required")
    live = SolSession(sol, eleven, Audio())
    live.start()
    deadline = time.monotonic() + 20
    while not live.stop.is_set() and time.monotonic() < deadline:
        live.audio.take(FRAME)
        if live.transcript.turns:
            break
        time.sleep(0.02)
    live.stop.set()
    live.join(3)
    print("Speech probe bytes", live.audio.played, "error", live.error)
    if live.error or not live.transcript.turns:
        raise SystemExit(1)
