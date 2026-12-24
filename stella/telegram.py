"""One-time private pairing. No inbound Telegram listeners in normal service."""
import json
import re
import secrets
import ssl
import time
from http.client import HTTPSConnection
from http.server import HTTPServer
from urllib.parse import parse_qs

from .voice_setup import Setup

SERVICE = "ge.stella.phone.telegram"


def credentials():
    from keyring.backends.macOS import Keyring
    return json.loads(Keyring().get_password(SERVICE, "private") or "{}")


def api(token, method, **args):
    import certifi
    if not re.fullmatch(r"[0-9]{5,16}:[\w-]{30,80}", token, re.ASCII):
        raise ValueError("Invalid bot token format")
    connection = HTTPSConnection("api.telegram.org", timeout=14,
                                 context=ssl.create_default_context(cafile=certifi.where()))
    try:
        connection.request("POST", f"/bot{token}/{method}", json.dumps(args).encode(),
                           {"Content-Type": "application/json"})
        response = connection.getresponse()
        payload = json.loads(response.read())
        if response.status != 200 or not payload.get("ok"):
            raise RuntimeError(f"Telegram {response.status}")
        return payload["result"]
    finally:
        connection.close()


def send(text):
    cfg = credentials()
    owner = cfg.get("owner")
    if type(owner) is not int or owner <= 0:
        raise ValueError("No paired user")
    message = api(cfg["token"], "sendMessage", chat_id=owner, text=text,
                  protect_content=True, link_preview_options={"is_disabled": True})
    if (message["chat"]["id"] != owner or message["chat"]["type"] != "private"
            or not message.get("message_id")):
        raise RuntimeError("Delivery not confirmed")


def pairing_owner(message, command):
    user = message.get("from", {})
    chat = message.get("chat", {})
    if (message.get("text") == command and chat.get("type") == "private"
            and not user.get("is_bot", True) and not message.get("forward_origin")
            and chat.get("id") == user.get("id") and type(chat.get("id")) is int
            and chat["id"] > 0):
        return chat["id"]


class BotSetup(Setup):
    def do_GET(self):
        if not self.allowed():
            return self.respond(404, "")
        self.respond(200, f"""<h1>Stella · Telegram</h1>
            <form method=post autocomplete=off>
            <input type=hidden name=nonce value="{self.server.nonce}">
            <label>Bot token <input name=bot type=password autocomplete=new-password required></label>
            <button>Connect bot</button></form>""")

    def do_POST(self):
        if not self.allowed() or self.headers.get("Origin") != "http://" + self.server.host:
            return self.respond(403, "")
        try:
            n = int(self.headers.get("Content-Length", ""))
            if not 0 < n < 1000:
                raise ValueError
            data = parse_qs(self.rfile.read(n).decode("ascii"), max_num_fields=2)
            if data["nonce"] != [self.server.nonce]:
                raise ValueError
            token = data["bot"][0].strip()
            info = api(token, "getMe")
            if not info["is_bot"] or not re.fullmatch(r"[a-zA-Z0-9_]{5,32}", info["username"]):
                raise ValueError
            if api(token, "getWebhookInfo").get("url"):
                raise ValueError
        except Exception:
            return self.respond(400, "Could not verify this bot.")
        self.server.token = token
        self.respond(200, f'<h1>@{info["username"]}</h1><p>Send this once in your private bot chat.</p>'
                     f'<code>{self.server.command}</code>')


def setup_bot():
    from keyring.backends.macOS import Keyring
    if credentials():
        raise SystemExit("Already paired")
    with HTTPServer(("127.0.0.1", 0), BotSetup) as server:
        server.host = f"127.0.0.1:{server.server_port}"
        server.token = None
        server.timeout = 2
        server.nonce = secrets.token_urlsafe()
        server.command = "/start " + secrets.token_urlsafe(20)
        print(f"http://{server.host}/", flush=True)
        deadline = time.monotonic() + 900
        while not server.token and time.monotonic() < deadline:
            server.handle_request()
        if not server.token:
            raise SystemExit("Setup timed out")
        token, command = server.token, server.command
    print("Waiting for private pairing", flush=True)
    offset = 0
    while time.monotonic() < deadline:
        try:
            updates = api(token, "getUpdates", offset=offset, allowed_updates=["message"], timeout=5)
        except Exception:
            time.sleep(3)
            continue
        for update in updates:
            offset = update["update_id"] + 1
            owner = pairing_owner(update.get("message", {}), command)
            if owner:
                cfg = {"token": token, "owner": owner}
                Keyring().set_password(SERVICE, "private", json.dumps(cfg))
                if credentials() != cfg:
                    raise SystemExit("Keychain verification failed")
                print("Private pairing verified in Keychain")
                return
    raise SystemExit("Pairing timed out")


if __name__ == "__main__":
    setup_bot()
