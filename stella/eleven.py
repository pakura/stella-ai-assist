"""ElevenLabs server-side speech recognition and Georgian PCM synthesis."""
import base64
import json
import ssl
import time
from urllib.parse import urlencode

TTS_MODEL = "eleven_v4_turbo"
STT_MODEL = "scribe_v3_live"


class SpeechError(Exception):
    pass


def socket(config, path, params):
    import certifi
    from websockets.sync.client import connect

    return connect("wss://api.elevenlabs.io/v1/" + path + "?" + urlencode(params),
                   additional_headers={"xi-api-key": config["key"]},
                   ssl=ssl.create_default_context(cafile=certifi.where()), proxy=None,
                   open_timeout=5, close_timeout=1, compression=None)


def connect_recognition(config):
    return socket(config, "speech-to-text/realtime", {
        "model_id": STT_MODEL, "audio_format": "pcm_24000",
        "commit_strategy": "turn_prediction", "vad_silence_threshold_secs": 1.5,
        "end_of_turn_silence_ms": 450,
    })


def send_audio(ws, pcm, *, commit=False):
    ws.send(json.dumps({"message_type": "input_audio_chunk", "sample_rate": 24000,
                        "audio_base_64": base64.b64encode(pcm).decode("ascii"), "commit": commit}))


def recognition_event(ws, timeout):
    event = json.loads(ws.recv(timeout=timeout))
    kind = event.get("message_type", "")
    if "error" in event or kind.endswith("error") or kind in {
        "auth_error", "invalid_request", "quota_exceeded", "rate_limited",
        "queue_overflow", "session_time_limit_exceeded", "resource_exhausted",
        "transcriber_error", "unaccepted_terms", "too_many_requests",
    }:
        raise SpeechError("recognition_" + (kind if kind.isidentifier() else "error"))
    return event


def stream_speech(config, text, cancelled):
    """Yield raw 24 kHz PCM chunks in order; only the response text is sent."""
    with socket(config, "text-to-dialogue/stream-input", {
        "model_id": TTS_MODEL, "output_format": "pcm_24000", "language_code": "ka",
    }) as ws:
        voice = config["voice_id"]
        ws.send(json.dumps({"voices": [voice]}))
        if cancelled.is_set():
            return
        ws.send(json.dumps({"inputs": [{"text": text, "voice_id": voice}], "flush": True},
                           ensure_ascii=False))
        deadline = time.monotonic() + 25
        received = False
        while not cancelled.is_set() and time.monotonic() < deadline:
            try:
                event = json.loads(ws.recv(timeout=0.25))
            except TimeoutError:
                continue
            if "error" in event or event.get("type") == "error":
                raise SpeechError("synthesis_error")
            if event.get("audio"):
                pcm = base64.b64decode(event["audio"], validate=True)
                if len(pcm) % 2:
                    raise SpeechError("invalid_pcm")
                if pcm:
                    received = True
                    yield pcm
            if event.get("is_final_audio_for_turn") or event.get("is_final"):
                if not received:
                    raise SpeechError("no_audio")
                return
        if not cancelled.is_set():
            raise SpeechError("synthesis_timeout")
