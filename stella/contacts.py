"""Owner-managed address book and scoped sender lookup."""

import json
import re
import unicodedata
from datetime import date


def name_key(value):
    value = unicodedata.normalize("NFC", value).casefold()
    key = " ".join(value.split())
    if not key:
        raise ValueError("Empty name")
    return key


def normalize_phone(value):
    value = re.sub(r"[\s().-]", "", value)
    if value.startswith("00"):
        value = "+" + value[2:]
    elif re.fullmatch(r"5[0-9]{8}", value):
        value = "+995" + value
    elif re.fullmatch(r"995[0-9]{9}", value):
        value = "+" + value
    if not re.fullmatch(r"\+[1-9][0-9]{6,14}", value):
        raise ValueError("Expected E.164 or a Georgian mobile number")
    return value


def add_contact(db, *, id, name, relationship, phones=(), aliases=(), preferred_name=None,
                profile="", recorded_at=None, organization=None, position=None,
                permissions=(), relationships=None, accounts=()):
    """Insert a complete new contact in the caller's transaction. Never overwrite an ID."""
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]*", id):
        raise ValueError("Invalid contact ID")
    if isinstance(aliases, str) or isinstance(phones, str):
        raise ValueError("Use arrays for phones and aliases")
    if preferred_name and preferred_name not in aliases and preferred_name != name:
        aliases = [*aliases, preferred_name]
    recorded = date.fromisoformat(recorded_at) if recorded_at else date.today()
    if organization:
        db.execute("INSERT INTO organizations(name) VALUES (?) ON CONFLICT(name) DO NOTHING",
                   (organization,))
    db.execute("""
        INSERT INTO contacts(id,name,name_key,preferred_name,relationship,organization_id,
                             position,profile,recorded_at)
        VALUES(?,?,?,?,?,(SELECT id FROM organizations WHERE name=?),?,?,?)
    """, (id, name, name_key(name), preferred_name, relationship, organization, position,
          profile, recorded.isoformat()))
    db.executemany("INSERT INTO contact_phones(phone_e164,contact_id) VALUES(?,?)",
                   [(normalize_phone(p), id) for p in phones])
    db.executemany("INSERT INTO contact_aliases(contact_id,alias,alias_key) VALUES(?,?,?)",
                   [(id, s, name_key(s)) for s in aliases])
    db.executemany("INSERT INTO permissions(contact_id,action,topic,effect) VALUES(?,?,?,?)",
                   [(id, action, topic, effect) for action, topic, effect in permissions])
    add_relationships(db, id, relationships or {})
    for account in accounts:
        link_account(db, id, **account)
    return id


def add_relationships(db, contact_id, relationships):
    db.executemany("INSERT INTO relationships(contact_id,related_id,relation) VALUES(?,?,?)",
                   [(contact_id, other, label) for other, label in relationships.items()])


def read_legacy_profile(path):
    """Read the fixed original Stella front matter, without executing arbitrary YAML."""
    parts = path.read_text(encoding="utf-8").split("---\n", 2)
    if len(parts) != 3 or parts[0]:
        raise ValueError(f"Invalid contact header in {path.name}")
    fields = {}
    for line in parts[1].splitlines():
        key, value = line.split(": ", 1)
        if key in fields:
            raise ValueError(f"Duplicate field in {path.name}")
        fields[key] = value if key == "id" else json.loads(value)
    if fields["id"] != path.stem:
        raise ValueError(f"Mismatched ID in {path.name}")
    fields["phones"] = [fields.pop("phone_e164")]
    fields["profile"] = parts[2].strip()
    return fields


def import_people(db, directory):
    """The original Markdown address book is a one-time migration, never a sync."""
    if db.execute("SELECT 1 FROM action_logs WHERE action='import_people'").fetchone():
        return 0
    extra = json.loads((directory / "migration.json").read_text(encoding="utf-8"))
    paths = sorted(p for p in directory.glob("*.md") if p.name != "README.md")
    if not paths or {p.stem for p in paths} != set(extra):
        raise ValueError("Profile list and migration metadata differ")
    for path in paths:
        metadata = {k: v for k, v in extra[path.stem].items() if k != "relationships"}
        add_contact(db, **read_legacy_profile(path), **metadata)
    for key, metadata in extra.items():
        add_relationships(db, key, metadata.get("relationships", {}))
    db.execute("INSERT INTO action_logs(action,result) VALUES('import_people',?)",
               (str(len(paths)),))
    return len(paths)


SUMMARY = """
    SELECT c.id, c.name, c.preferred_name, c.relationship, o.name AS organization, c.position
    FROM contacts c LEFT JOIN organizations o ON o.id=c.organization_id
"""


def get_contact_by_phone(db, phone):
    row = db.execute(SUMMARY + """
        JOIN contact_phones p ON c.id=p.contact_id WHERE p.phone_e164=?
    """, (normalize_phone(phone),)).fetchone()
    return {**row, "permissions": get_permissions(db, row["id"])} if row else None


def get_caller_name(db, phone):
    """Read only the name needed to address an incoming caller."""
    row = db.execute("""
        SELECT c.name, c.preferred_name FROM contacts c
        JOIN contact_phones p ON c.id=p.contact_id WHERE p.phone_e164=?
    """, (normalize_phone(phone),)).fetchone()
    if row:
        preferred = (row["preferred_name"] or "").strip()
        return preferred or row["name"].split()[0]
    return None


def find_contact_by_name(db, name):
    """Keep ambiguous matches and support Georgian dative forms of known names."""
    key = name_key(name)
    candidates = [key]
    if key.endswith("ს") and len(key) > 2:
        candidates.append(key[:-1])
    for candidate in candidates:
        rows = db.execute(SUMMARY + """
            WHERE c.id IN (SELECT id FROM contacts WHERE name_key=?
                           UNION SELECT contact_id FROM contact_aliases WHERE alias_key=?
                           UNION SELECT id FROM contacts
                                 WHERE instr(' ' || name_key || ' ', ' ' || ? || ' ') > 0)
            ORDER BY c.name,c.id
        """, (candidate, candidate, candidate)).fetchall()
        if rows:
            return [dict(row) for row in rows]
    return []


def get_relationships(db, contact_id):
    return [dict(r) for r in db.execute("""
        SELECT c.id,c.name,r.relation FROM relationships r
        JOIN contacts c ON c.id=r.related_id WHERE r.contact_id=? ORDER BY c.name
    """, (contact_id,))]


def get_permissions(db, contact_id):
    return [dict(r) for r in db.execute("""
        SELECT action,topic,effect FROM permissions WHERE contact_id=? ORDER BY action,topic
    """, (contact_id,))]


def get_channels(db, contact_id):
    return [dict(r) for r in db.execute("""
        SELECT platform,scope,external_id,status FROM contact_channels
        WHERE contact_id=? ORDER BY platform,scope,external_id
    """, (contact_id,))]


def get_contact(db, contact_id):
    row = db.execute(SUMMARY + " WHERE c.id=?", (contact_id,)).fetchone()
    if not row:
        return None
    notes = db.execute("SELECT profile,recorded_at FROM contacts WHERE id=?", (contact_id,)).fetchone()
    return {
        **dict(row), **dict(notes),
        "phones": [r[0] for r in db.execute(
            "SELECT phone_e164 FROM contact_phones WHERE contact_id=? ORDER BY phone_e164",
            (contact_id,))],
        "aliases": [r[0] for r in db.execute(
            "SELECT alias FROM contact_aliases WHERE contact_id=? ORDER BY rowid", (contact_id,))],
        "relationships": get_relationships(db, contact_id),
        "permissions": get_permissions(db, contact_id),
        "channels": get_channels(db, contact_id),
    }


def link_account(db, contact_id, platform, scope, external_id, *, verified=False):
    """Only the local owner may confirm an exact binding. Never transfer an identity."""
    if not isinstance(verified, bool):
        raise ValueError("verified must be a boolean")
    if any(not isinstance(s, str) or not s.strip() or s != s.strip()
           for s in (scope, external_id)):
        raise ValueError("Scope and external ID must be nonempty exact strings")
    cursor = db.execute("""
        INSERT INTO contact_accounts(platform,scope,external_id,contact_id,verified_at)
        VALUES (?,?,?,?,CASE WHEN ? THEN CURRENT_TIMESTAMP END)
        ON CONFLICT(platform,scope,external_id) DO UPDATE SET
            verified_at=coalesce(contact_accounts.verified_at,excluded.verified_at)
        WHERE contact_accounts.contact_id=excluded.contact_id
    """, (platform, scope, external_id, contact_id, verified))
    if cursor.rowcount != 1:
        raise ValueError("Account is already linked to a different contact")
    return get_channels(db, contact_id)


def unlink_account(db, contact_id, platform, scope, external_id):
    removed = db.execute("""
        DELETE FROM contact_accounts
        WHERE contact_id=? AND platform=? AND scope=? AND external_id=?
    """, (contact_id, platform, scope, external_id))
    return removed.rowcount


def get_contact_by_account(db, platform, scope, external_id):
    row = db.execute(SUMMARY + """
        JOIN contact_accounts a ON c.id=a.contact_id
        WHERE a.platform=? AND a.scope=? AND a.external_id=? AND a.verified_at IS NOT NULL
    """, (platform, scope, external_id)).fetchone()
    return {**row, "permissions": get_permissions(db, row["id"])} if row else None
