"""Build Stella's plain-text macOS service for Google Chrome, without browser permissions."""

import os
import plistlib
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
IDENTIFIER = "ge.stella.teams.draft"
APP = Path.home() / "Applications" / "Stella Teams.app"
REGISTER = ("/System/Library/Frameworks/CoreServices.framework/Frameworks/"
            "LaunchServices.framework/Support/lsregister")


def install():
    os.umask(0o077)
    cli = shutil.which("codex")
    if not cli:
        sys.exit("Install Codex CLI and sign in before building Stella Teams.")
    if APP.exists():
        info = APP / "Contents/Info.plist"
        if (APP.is_symlink() or not info.is_file()
                or plistlib.loads(info.read_bytes()).get("CFBundleIdentifier") != IDENTIFIER):
            sys.exit("Another app already exists at the destination.")
    service = dict(NSMenuItem={"default": "Stella Teams — პასუხის მონახაზი"},
                   NSMessage="draftReply", NSPortName="StellaTeams",
                   NSSendTypes=["public.utf8-plain-text", "public.plain-text"],
                   NSRequiredContext={"NSApplicationIdentifier": "com.google.Chrome"})
    plist = dict(CFBundleName="StellaTeams", CFBundleDisplayName="Stella Teams",
                 CFBundleIdentifier=IDENTIFIER, CFBundleExecutable="StellaTeams",
                 CFBundlePackageType="APPL", CFBundleVersion="1", CFBundleShortVersionString="1.0",
                 NSPrincipalClass="NSApplication", NSServices=[service],
                 StellaPython=str(Path(sys.executable).resolve()), StellaCodex=cli)
    APP.parent.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".stella-build-", dir=APP.parent) as work:
        app = Path(work) / APP.name
        contents = app / "Contents"
        (contents / "MacOS").mkdir(parents=True)
        (contents / "Resources").mkdir()
        (contents / "Info.plist").write_bytes(plistlib.dumps(plist))
        shutil.copyfile(ROOT / "stella/teams.py", contents / "Resources/teams.py")
        env = os.environ.copy()
        xcode = Path("/Applications/Xcode.app/Contents/Developer")
        if xcode.is_dir():
            env.setdefault("DEVELOPER_DIR", str(xcode))
        subprocess.run(["xcrun", "swiftc", "-parse-as-library", ROOT / "macos/teams/StellaTeams.swift",
                        "-o", contents / "MacOS/StellaTeams"], env=env, check=True)
        subprocess.run(["codesign", "--force", "--sign", "-", app], check=True)
        subprocess.run(["codesign", "--verify", "--strict", app], check=True)
        previous = Path(work) / "previous.app"
        if APP.exists():
            APP.rename(previous)
        try:
            app.rename(APP)
        except OSError:
            if previous.exists():
                previous.rename(APP)
            raise
    subprocess.run([REGISTER, "-f", APP], check=True)
    print(APP)


if __name__ == "__main__":
    install()
