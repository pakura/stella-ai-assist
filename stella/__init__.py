"""Local SQLite storage for Stella. No network services or credentials required."""

import os
import sqlite3
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATABASE = ROOT / "data" / "stella.sqlite3"
APP_ID = 0x5354454C  # STEL
VERSION = 1


def create_private(path):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    os.close(fd)


def connect(path=DATABASE, *, initialize=False, readonly=False):
    path = Path(path).absolute()
    if initialize and not path.exists():
        create_private(path)
    mode = "ro" if readonly else "rw"
    db = sqlite3.connect(f"{path.as_uri()}?mode={mode}", uri=True, timeout=5)
    try:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys = ON")
        db.execute("PRAGMA temp_store = MEMORY")
        db.execute("PRAGMA cache_size = -4096")
        app_id = db.execute("PRAGMA application_id").fetchone()[0]
        version = db.execute("PRAGMA user_version").fetchone()[0]
        if initialize and (app_id, version) == (0, 0):
            if db.execute("SELECT 1 FROM sqlite_schema LIMIT 1").fetchone():
                raise ValueError("Refusing to initialize a nonempty database")
            schema = Path(__file__).with_name("schema.sql").read_text(encoding="utf-8")
            db.executescript(
                f"BEGIN IMMEDIATE;\n{schema}\nPRAGMA application_id = {APP_ID};"
                f"PRAGMA user_version = {VERSION}; COMMIT;"
            )
        elif (app_id, version) != (APP_ID, VERSION):
            raise ValueError("Unknown Stella database or schema version")
        return db
    except Exception:
        db.close()
        raise


def backup(db, destination):
    """Create a consistent, new SQLite snapshot even if another process is writing."""
    path = Path(destination).absolute()
    create_private(path)
    try:
        target = sqlite3.connect(path)
        try:
            db.backup(target)
            if target.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise ValueError("Backup integrity check failed")
        finally:
            target.close()
    except Exception:
        path.unlink(missing_ok=True)
        raise
    return str(path)
