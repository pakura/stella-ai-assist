"""Incoming calls only. --serve for normal use, --check to check registration."""
import argparse
import gc
import fcntl
import os
import signal
import sqlite3
import threading
import re
import time
from contextlib import closing

import pjsua2 as pj

from . import DATABASE, connect
from .contacts import get_caller_name, normalize_phone
from .live import Audio, FRAME, Session
from .voice_setup import read_config, read_eleven_config, read_sol_config, validate, validate_eleven, validate_sol

PROXY = "89.150.1.11"
WAIT = 180
MAX_CALL = 90
CALL_LIMIT = 600
STOP = threading.Event()


class RegistrationWatch:
    """During REGISTER refresh PJSIP briefly reports zero seconds to next refresh."""
    def __init__(self):
        self.checked = time.time()
        self.inactive = None

    def check(self, now, active):
        if now - self.checked > 30:
            raise SystemExit("Re-register after wake")
        self.checked = now
        if active:
            self.inactive = None
        elif self.inactive is None:
            self.inactive = now
        elif now - self.inactive >= 20:
            raise SystemExit("SIP registration lost, restarting")


def from_proxy(source):
    return source.partition(":")[0] == PROXY


def number_from_uri(uri):
    # Ignore the untrusted display name. The number is metadata, never identity.
    target = uri.rsplit("<", 1)[-1]
    found = re.match(r"sips?:(\+?[0-9]{6,15})@", target, re.ASCII | re.I)
    if not found:
        return "დაფარული ან უცნობი"
    number = found[1]
    if number.startswith("995") and len(number) == 12:
        return "+" + number
    if len(number) == 9 and number.startswith("5"):
        return "+995" + number
    return number


def lookup_caller_name(number):
    try:
        number = normalize_phone(number)
    except ValueError:
        return None
    try:
        with closing(connect(os.environ.get("STELLA_CONTACT_DB", DATABASE), readonly=True)) as db:
            return get_caller_name(db, number)
    except (OSError, sqlite3.Error, ValueError):
        print("Contact name lookup unavailable", flush=True)
        return None


def allowed(source, remote_uri, caller):
    """Caller ID is a routing filter, never proof of identity."""
    if source.partition(":")[0] != PROXY:
        return False
    match = re.search(r"(?:^|<)sips?:(\+?9955\d{8}|5\d{8})@", remote_uri, re.ASCII)
    return bool(match and match[1] in (caller, caller[1:], caller[4:]))


def status(code):
    op = pj.CallOpParam()
    op.statusCode = code
    return op


class Port(pj.AudioMediaPort):
    def __init__(self, audio):
        super().__init__()
        self.audio = audio
        fmt = pj.MediaFormatAudio()
        fmt.init(pj.PJMEDIA_FORMAT_PCM, 24000, 1, 20000, 16)
        self.createPort("stella", fmt)

    def onFrameRequested(self, frame):
        frame.type = pj.PJMEDIA_FRAME_TYPE_AUDIO
        frame.buf.assign_from_bytes(self.audio.take(frame.size))

    def onFrameReceived(self, frame):
        if frame.type == pj.PJMEDIA_FRAME_TYPE_AUDIO and frame.size == FRAME:
            data = bytearray(FRAME)
            frame.buf.copy_to_bytearray(data)
            self.audio.push(data)


class Incoming(pj.Call):
    def __init__(self, account, call_id):
        super().__init__(account, call_id)
        self.disconnected = False
        self.answered = False
        self.port = None
        self.media = None
        self.started = time.monotonic()

    def onCallTransferRequest(self, prm):
        prm.statusCode = 403

    def onCallReplaceRequest(self, prm):
        prm.statusCode = 403

    def onCallState(self, prm):
        if self.getInfo().state == pj.PJSIP_INV_STATE_DISCONNECTED:
            self.disconnected = True

    def connect_audio(self, audio):
        info = self.getInfo()
        for medium in info.media:
            if medium.type != pj.PJMEDIA_TYPE_AUDIO or medium.status != pj.PJSUA_CALL_MEDIA_ACTIVE:
                continue
            self.media = self.getAudioMedia(medium.index)
            self.port = Port(audio)
            self.media.startTransmit(self.port)
            self.port.startTransmit(self.media)
            print("SIP media connected", flush=True)
            try:
                stream = self.getStreamInfo(medium.index)
                print("SIP audio codec:", stream.codecName, stream.codecClockRate, flush=True)
            except pj.Error:
                pass
            break


class Line(pj.Account):
    def __init__(self, config, once, outbox=None):
        super().__init__()
        self.config = config
        self.once = once
        self.outbox = outbox
        self.continuous = outbox is not None
        self.partial = False
        self.armed = False
        self.call = self.live = None
        self.rejected = []

    def onIncomingCall(self, prm):
        call = Incoming(self, prm.callId)
        source, uri = prm.rdata.srcAddress, call.getInfo().remoteUri
        accept = from_proxy(source) if self.continuous else allowed(source, uri, self.config["caller"])
        if not self.armed or self.call is not None or not accept:
            self.rejected.append(call)
            print("Busy or outside incoming filter", flush=True)
            call.answer(status(486))
            return
        self.armed = False
        self.call = call
        self.number = number_from_uri(uri)
        self.start_time = time.time()
        self.partial = False
        call.answer(status(180))
        print("Incoming call, connecting to Live", flush=True)
        caller_name = lookup_caller_name(self.number)
        if "eleven" in self.config:
            from .sol import SolSession
            self.live = SolSession(self.config["sol"], self.config["eleven"], Audio(), caller_name=caller_name)
        elif "sol" in self.config:
            self.live = Session(self.config["key"], Audio(), caller_name=caller_name,
                                sol_config=self.config["sol"])
        else:
            self.live = Session(self.config["key"], Audio(), caller_name=caller_name)
        self.live.start()

    def listen(self, ep):
        until = time.monotonic() + 15
        last = None
        while time.monotonic() < until:
            ep.libHandleEvents(15)
            info = self.getInfo()
            if info.regStatus != last:
                print("SIP registration", info.regStatus, flush=True)
                last = info.regStatus
            if info.regIsActive and info.regStatus == 200:
                break
            if info.regStatus >= 400 and info.regStatus not in (401, 407):
                raise SystemExit("MyPhone registration rejected")
        else:
            raise SystemExit("MyPhone registration timed out")
        if self.continuous:
            while not STOP.is_set():
                try:
                    self.answer_one(ep)
                finally:
                    self.finish_call(ep)
        elif self.once:
            self.answer_one(ep)

    def answer_one(self, ep):
        self.armed = True
        if self.continuous:
            print("READY for incoming MyPhone calls", flush=True)
        else:
            print("READY for one test caller for", WAIT, "seconds", flush=True)
        deadline = time.monotonic() + WAIT
        watch = RegistrationWatch()
        while not self.call and not STOP.is_set() and (self.continuous or time.monotonic() < deadline):
            ep.libHandleEvents(40)
            self.rejected = [c for c in self.rejected if not c.disconnected]
            now = time.time()
            if self.continuous and not self.call and now - watch.checked > 4:
                watch.check(now, self.getInfo().regIsActive)
        self.armed = False
        if not self.call:
            return
        while not self.call.disconnected and not self.live.stop.is_set() and not STOP.is_set():
            ep.libHandleEvents(10)
            if self.call.disconnected:
                break
            duration = time.monotonic() - self.call.started
            if duration >= (CALL_LIMIT if self.continuous else MAX_CALL) or (duration >= 12 and not self.call.port):
                self.partial = True
                print("Call reached time limit", flush=True)
                break
            if not self.call.answered and self.live.ready.is_set():
                self.call.answer(status(200))
                self.call.answered = True
            if self.call.answered and self.call.port is None and not self.call.disconnected:
                self.call.connect_audio(self.live.audio)

    def finish_call(self, ep):
        self.armed = False
        if not self.call:
            return
        elapsed = round(time.monotonic() - self.call.started)
        answered = self.call.answered
        if self.live:
            self.live.stop.set()
        if self.call and not self.call.disconnected:
            self.call.hangup(status(0 if self.call.answered else 480))
            end = time.monotonic() + 2
            while not self.call.disconnected and time.monotonic() < end:
                ep.libHandleEvents(20)
        if self.call:
            self.call.media = self.call.port = None
            self.call = None
        self.rejected.clear()
        if self.live:
            self.live.join(6)
            audio = self.live.audio
            print("PCM bytes from SIP / generated / to SIP:", audio.sent, audio.received, audio.played, flush=True)
            print("SIP input frames dropped:", audio.input_dropped, flush=True)
            print("Signal above threshold caller / Live:", audio.caller_voice, audio.reply_voice, flush=True)
            if self.live.error:
                print("Live error:", self.live.error)
            live, self.live = self.live, None
            if self.continuous:
                transcript = live.transcript
                self.outbox.submit({"start": self.start_time, "duration": elapsed,
                                    "number": self.number, "turns": transcript.turns,
                                    "partial": bool(self.partial or not answered or live.error
                                                    or live.is_alive() or transcript.truncated
                                                    or getattr(live, "partial", False))})
        gc.collect()

    def cleanup(self, ep):
        self.armed = False
        self.finish_call(ep)
        self.rejected.clear()
        if self.getInfo().regIsActive:
            self.setRegistration(False)
            end = time.monotonic() + 3
            while self.getInfo().regIsActive and time.monotonic() < end:
                ep.libHandleEvents(20)
            print("SIP registered at shutdown:", self.getInfo().regIsActive, flush=True)
        self.shutdown()


def start_endpoint(ep, bind=""):
    ep.libCreate()
    settings = pj.EpConfig()
    settings.logConfig.level = settings.logConfig.consoleLevel = 0
    settings.logConfig.msgLogging = 0
    settings.uaConfig.threadCnt = 0
    settings.uaConfig.mainThreadOnly = True
    settings.medConfig.clockRate = settings.medConfig.sndClockRate = 24000
    settings.medConfig.audioFramePtime = 20
    settings.medConfig.noVad = True
    ep.libInit(settings)
    transport = pj.TransportConfig()
    transport.port = 0
    transport.boundAddress = bind
    tid = ep.transportCreate(pj.PJSIP_TRANSPORT_UDP, transport)
    ep.libStart()
    ep.audDevManager().setNullDev()
    for codec in ep.codecEnum2():
        if not codec.codecId.startswith(("PCMA/", "PCMU/")):
            ep.codecSetPriority(codec.codecId, 0)
    return tid


def registration(config):
    opts = pj.AccountConfig()
    opts.idUri = f"sip:{config['user']}@{PROXY}"
    opts.regConfig.registrarUri = "sip:" + PROXY
    opts.regConfig.timeoutSec = 300
    opts.regConfig.retryIntervalSec = 8
    opts.regConfig.firstRetryIntervalSec = 4
    opts.sipConfig.authCreds.append(pj.AuthCredInfo(
        "digest", "*", config["user"], 0, config["password"]))
    opts.natConfig.sdpNatRewriteUse = 1
    opts.natConfig.udpKaIntervalSec = 15
    return opts


def run(once, serve=False):
    from .reports import HOME, Outbox
    HOME.mkdir(mode=0o700, parents=True, exist_ok=True)
    lock = (HOME / "phone.lock").open("a")
    try:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        raise SystemExit("Stella already has the line open.")
    if serve:
        signal.signal(signal.SIGTERM, lambda *_: STOP.set())
        signal.signal(signal.SIGINT, lambda *_: STOP.set())
    outbox = Outbox() if serve else None
    if outbox:
        outbox.worker.start()
    config = read_config()
    if not validate(config):
        raise SystemExit("Stella voice setup is required")
    if os.environ.get("STELLA_VOICE_ENGINE") == "sol-elevenlabs":
        config["sol"], config["eleven"] = read_sol_config(), read_eleven_config()
        if not validate_sol(config["sol"]) or not validate_eleven(config["eleven"]):
            raise SystemExit("Stella Sol and ElevenLabs credentials are required")
        print("Voice engine: Sol Ultrafast / ElevenLabs", flush=True)
    elif os.environ.get("STELLA_VOICE_ENGINE") == "live-sol":
        config["sol"] = read_sol_config()
        if not validate_sol(config["sol"]):
            raise SystemExit("Stella Sol credentials are required")
        print("Voice engine: GPT-Live / Sol Ultrafast", flush=True)
    ep = pj.Endpoint()
    start_endpoint(ep)
    line = Line(config, once, outbox)
    try:
        line.create(registration(config))
        line.listen(ep)
    finally:
        if line.isValid():
            line.cleanup(ep)
        del line
        gc.collect()
        ep.libDestroy()
        if outbox:
            outbox.close()
        lock.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--serve", action="store_true")
    mode.add_argument("--check", action="store_true")
    mode.add_argument("--once", action="store_true")
    try:
        args = parser.parse_args()
        run(args.once, args.serve)
    except pj.Error as exc:
        raise SystemExit(f"PJSIP error {exc.status} in {exc.title}") from None
