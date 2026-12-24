"""One-shot loopback form for Stella's test line. No secrets in argv, disk logs or SQLite."""

import argparse
import json
import re
import secrets
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs

SERVICE = "ge.stella.test.voice"
ELEVEN_SERVICE = "ge.stella.elevenlabs"
SOL_SERVICE = "ge.stella.sol"
# Alicia is the Infinity replacement for the Alice voice used in the Georgian demo.
ELEVEN_VOICE = "BFd5oBc2DDna33pSi4Gf"


def read_config():
    from keyring.backends.macOS import Keyring
    return json.loads(Keyring().get_password(SERVICE, "config") or "{}")


def read_eleven_config():
    from keyring.backends.macOS import Keyring
    return json.loads(Keyring().get_password(ELEVEN_SERVICE, "config") or "{}")


def read_sol_config():
    from keyring.backends.macOS import Keyring
    return json.loads(Keyring().get_password(SOL_SERVICE, "config") or "{}")


def validate_sol(fields):
    return set(fields) == {"key"} and bool(re.fullmatch(r"sk-[A-Za-z0-9_-]{20,500}", fields["key"]))


def validate_eleven(fields):
    return (set(fields) == {"key", "voice_id"}
            and bool(re.fullmatch(r"[A-Za-z0-9_-]{20,250}", fields["key"]))
            and bool(re.fullmatch(r"[A-Za-z0-9]{20}", fields["voice_id"])))


def validate(fields):
    patterns = {
        "key": r"sk-[A-Za-z0-9_-]{20,500}",
        "user": r"[a-zA-Z0-9_.-]{3,64}",
        "password": r"[!-~]{6,128}",
        "did": r"\+99532[0-9]{7}",
        "caller": r"\+9955[0-9]{8}",
    }
    return all(re.fullmatch(pattern, fields.get(k, "")) for k, pattern in patterns.items())


class Setup(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def setup(self):
        super().setup()
        self.connection.settimeout(5)

    def allowed(self):
        return self.path == "/" and self.headers.get("Host") == self.server.host

    def respond(self, code, body):
        self.send_response(code)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Security-Policy",
                         "default-src 'none'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'")
        self.end_headers()
        self.wfile.write(("<!doctype html><html lang=ka><title>Stella · Voice</title>" + body).encode())

    def do_GET(self):
        if not self.allowed():
            return self.respond(404, "")
        if self.server.sol:
            return self.respond(200, f"""
                <h1>Stella · OpenAI GPT-6.2 Sol</h1>
                <p>გასაღები ინახება ამ Mac-ის Keychain-ში და გამოიყენება მხოლოდ პასუხის მომზადებისთვის.</p>
                <form method=post autocomplete=off>
                <input type=hidden name=nonce value="{self.server.nonce}">
                <p><label>OpenAI API key <input type=password name=key autocomplete=new-password required></label></p>
                <button>Keychain-ში შენახვა</button></form>""")
        if self.server.eleven:
            return self.respond(200, f"""
                <h1>Stella · ElevenLabs ხმა</h1>
                <p>API გასაღები მხოლოდ ამ Mac-ის Keychain-ში შეინახება. ხმა შეიცვლება შემოწმების შემდეგ.</p>
                <form method=post autocomplete=off>
                <input type=hidden name=nonce value="{self.server.nonce}">
                <p><label>ElevenLabs API key <input type=password name=key autocomplete=new-password required></label></p>
                <p><label>Voice ID <input name=voice_id value="{ELEVEN_VOICE}" required></label></p>
                <button>Keychain-ში შენახვა</button></form>""")
        phone = "" if self.server.renew else """
            <p><label>VoIP ID <input type=password name=user autocomplete=off required></label></p>
            <p><label>VoIP password <input type=password name=password autocomplete=new-password required></label></p>
            <p><label>MyPhone number <input type=tel name=did required></label></p>
            <p><label>Test caller <input type=tel name=caller required></label></p>
        """
        self.respond(200, f"""
            <h1>Stella · სატესტო ხაზი</h1>
            <p>მონაცემები ინახება ამ Mac-ის Keychain-ში. ზარის მიღება ცალკე ირთვება.</p>
            <form method=post autocomplete=off>
            <input type=hidden name=nonce value="{self.server.nonce}">
            <p><label>OpenAI Live <input type=password name=key autocomplete=new-password required></label></p>
            {phone}
            <button>Keychain-ში შენახვა</button></form>""")

    def do_POST(self):
        if not self.allowed() or self.headers.get("Origin") != "http://" + self.server.host:
            return self.respond(403, "")
        try:
            size = int(self.headers.get("Content-Length", ""))
            if not 0 < size < 4096 or self.headers.get_content_type() != "application/x-www-form-urlencoded":
                raise ValueError
            form = parse_qs(self.rfile.read(size).decode("ascii"), max_num_fields=6)
            if form.pop("nonce", []) != [self.server.nonce]:
                raise ValueError
            values = {k: v[0] for k, v in form.items()}
            if self.server.sol:
                if not validate_sol(values):
                    raise ValueError
            elif self.server.eleven:
                if not validate_eleven(values):
                    raise ValueError
            elif self.server.renew:
                if set(values) != {"key"}:
                    raise ValueError
                values = dict(read_config(), key=values["key"])
            if not self.server.eleven and not self.server.sol and not validate(values):
                raise ValueError
        except ValueError:
            return self.respond(400, "შეამოწმეთ ველები.")
        try:
            from keyring.backends.macOS import Keyring
            service = SOL_SERVICE if self.server.sol else ELEVEN_SERVICE if self.server.eleven else SERVICE
            Keyring().set_password(service, "config", json.dumps(values))
            current = read_sol_config() if self.server.sol else read_eleven_config() if self.server.eleven else read_config()
            if current != values:
                raise RuntimeError
        except Exception:
            return self.respond(500, "Keychain-ის შეცდომა.")
        self.server.saved = True
        self.respond(200, "<h1>Stella · Keychain-ში შენახულია და გადამოწმებულია</h1>")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--renew-key", action="store_true")
    modes.add_argument("--elevenlabs", action="store_true")
    modes.add_argument("--sol", action="store_true")
    args = parser.parse_args()
    if not args.elevenlabs and not args.sol and bool(read_config()) != args.renew_key:
        raise SystemExit("Use --renew-key only when replacing an existing key.")
    with HTTPServer(("127.0.0.1", 0), Setup) as server:
        server.renew = args.renew_key
        server.eleven = args.elevenlabs
        server.sol = args.sol
        server.host = f"127.0.0.1:{server.server_port}"
        server.nonce = secrets.token_urlsafe()
        server.timeout = 2
        server.saved = False
        print(f"http://{server.host}/", flush=True)
        deadline = time.monotonic() + 600
        while not server.saved and time.monotonic() < deadline:
            server.handle_request()
        print("Saved" if server.saved else "Setup timed out")


if __name__ == "__main__":
    main()
