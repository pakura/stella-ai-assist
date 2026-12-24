"""Install the phone runtime with a read-only lookup of the project's contact database."""
import argparse
import os
import plistlib
import shutil
import subprocess
import sys
import sysconfig
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BASE = Path.home() / "Library" / "Application Support" / "StellaVoice"
RUNTIME = BASE / "runtime"
LABEL = "ge.stella.voice"
PLIST = Path.home() / "Library" / "LaunchAgents" / (LABEL + ".plist")
DOMAIN = f"gui/{os.getuid()}"
SERVICE = f"{DOMAIN}/{LABEL}"


def install(engine=None):
    os.umask(0o077)
    codex = shutil.which("codex")
    if not codex or sys.prefix == sys.base_prefix:
        raise SystemExit("Use the Stella venv with Codex CLI available.")
    if PLIST.exists() and plistlib.loads(PLIST.read_bytes()).get("WorkingDirectory") != str(RUNTIME):
        raise SystemExit("Existing unrelated launch agent. No changes made.")
    if engine is None:
        engine = (plistlib.loads(PLIST.read_bytes()).get("EnvironmentVariables", {}).get("STELLA_VOICE_ENGINE", "live")
                  if PLIST.exists() else "live")
    if engine == "sol-elevenlabs":
        subprocess.run([sys.executable, "-B", "-c",
                        "from stella.sol import SolSession; from stella.voice_setup import *; assert validate_sol(read_sol_config()); "
                        "assert validate_eleven(read_eleven_config())"], cwd=ROOT, check=True)
    elif engine == "live-sol":
        subprocess.run([sys.executable, "-B", "-c",
                        "from stella.live_backend import Backend; from stella.voice_setup import read_sol_config, validate_sol; "
                        "assert validate_sol(read_sol_config())"], cwd=ROOT, check=True)
    BASE.mkdir(exist_ok=True, parents=True)
    PLIST.parent.mkdir(exist_ok=True, parents=True)
    python = str(Path(sys.executable).resolve())
    config = dict(Label=LABEL, ProgramArguments=[python, "-B", "-u", "-s", "-m", "stella.phone", "--serve"],
                  RunAtLoad=True, KeepAlive=True, ThrottleInterval=20, WorkingDirectory=str(RUNTIME),
                  StandardOutPath=str(BASE / "phone.log"), StandardErrorPath=str(BASE / "errors.log"),
                  EnvironmentVariables=dict(PATH="/usr/bin:/bin:/usr/sbin:/sbin:/opt/homebrew/bin",
                                             STELLA_CODEX=codex, PYTHONNOUSERSITE="1",
                                             STELLA_VOICE_ENGINE=engine,
                                             STELLA_CONTACT_DB=str(ROOT / "data" / "stella.sqlite3")),
                  Umask=0o077, ExitTimeOut=18)
    if subprocess.run(["launchctl", "print", SERVICE], stdout=subprocess.DEVNULL,
                      stderr=subprocess.DEVNULL).returncode == 0:
        latest = (BASE / "phone.log").read_text()[-4000:]
        if latest.rfind("Incoming call,") > latest.rfind("READY for incoming"):
            raise SystemExit("Call in progress. Wait for hangup.")
        subprocess.run(["launchctl", "bootout", SERVICE], check=True)
        for _ in range(90):
            if subprocess.run(["launchctl", "print", SERVICE], stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL).returncode != 0:
                break
            time.sleep(0.25)
        else:
            raise SystemExit("Previous launch agent still stopping")
    RUNTIME.mkdir(exist_ok=True)
    src = Path(sysconfig.get_path("purelib"))
    modules = ("_pjsua2", "pjsua2", "certifi", "websockets", "keyring", "jaraco",
               "more_itertools", "cryptography", "cffi", "_cffi_backend", "pycparser", "packaging")
    for entry in src.iterdir():
        if not entry.name.startswith(modules):
            continue
        if entry.is_dir():
            shutil.copytree(entry, RUNTIME / entry.name, dirs_exist_ok=True,
                            ignore=shutil.ignore_patterns("__pycache__"))
        else:
            shutil.copy2(entry, RUNTIME / entry.name)
    package = RUNTIME / "stella"
    package.mkdir(exist_ok=True)
    for name in ("__init__", "contacts", "phone", "live", "reports", "telegram", "voice_setup", "eleven", "sol", "live_backend"):
        shutil.copy2(ROOT / "stella" / f"{name}.py", package)
    subprocess.run([python, "-B", "-s", "-c", "from stella.phone import *; from stella.reports import cipher;"
                    "import websockets,certifi; assert validate(read_config()); cipher()"], cwd=RUNTIME, check=True)
    PLIST.write_bytes(plistlib.dumps(config))
    subprocess.run(["plutil", "-lint", PLIST], check=True)
    subprocess.run(["launchctl", "bootstrap", DOMAIN, PLIST], check=True)
    print("Stella Voice installed")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--engine", choices=("live", "sol-elevenlabs", "live-sol"))
    install(parser.parse_args().engine)
