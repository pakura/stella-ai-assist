"""Local, JSON-producing commands for Stella and the owner."""

import argparse
import json
import sqlite3
import sys
from contextlib import closing

from . import ROOT, backup, connect, contacts, knowledge


def parse_args():
    parser = argparse.ArgumentParser(prog="python3 -m stella")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("init", help="Initialize the database and index Markdown")
    commands.add_parser("import-people", help="Import the original private address book once")
    commands.add_parser("index", help="Refresh Markdown knowledge, skill and plan indexes")
    commands.add_parser("stats")
    commands.add_parser("backup").add_argument("destination")
    commands.add_parser("add-contact", help="Read a new contact as JSON from standard input")
    commands.add_parser("phone").add_argument("number")
    commands.add_parser("find").add_argument("name")
    for action in ("show", "permissions", "relationships", "channels", "memories", "remember"):
        commands.add_parser(action).add_argument("contact_id")
    for action in ("link", "unlink", "resolve", "recent"):
        cmd = commands.add_parser(action)
        if action != "resolve":
            cmd.add_argument("contact_id")
        cmd.add_argument("platform", choices=("slack", "teams", "whatsapp"))
        cmd.add_argument("scope", help="Slack workspace, Teams tenant or receiving WhatsApp account")
        if action != "recent":
            cmd.add_argument("external_id", help="Exact user ID supplied by the platform")
        if action == "link":
            cmd.add_argument("--verified", action="store_true", help="Owner confirms this exact identity")
    search = commands.add_parser("search")
    search.add_argument("query")
    search.add_argument("--kind", choices=("knowledge", "skill", "plan", "lesson"), default="knowledge")
    return parser.parse_args()


def stats(db):
    tables = ("contacts", "contact_phones", "contact_aliases", "organizations",
              "relationships", "permissions", "contact_accounts", "skills", "lessons")
    counts = {table: db.execute(f"SELECT count(*) FROM {table}").fetchone()[0] for table in tables}
    counts["documents"] = dict(db.execute("SELECT kind,count(*) FROM knowledge GROUP BY kind"))
    counts["verified_accounts"] = db.execute(
        "SELECT count(*) FROM contact_accounts WHERE verified_at IS NOT NULL").fetchone()[0]
    return counts


def run(db, args):
    cmd = args.command
    if cmd in ("init", "index"):
        return {"indexed": knowledge.index_documents(db, ROOT)}
    if cmd == "stats":
        return stats(db)
    if cmd == "import-people":
        return {"imported": contacts.import_people(db, ROOT / "people")}
    if cmd == "add-contact":
        return {"id": contacts.add_contact(db, **json.load(sys.stdin))}
    if cmd == "phone":
        return contacts.get_contact_by_phone(db, args.number)
    if cmd == "find":
        return contacts.find_contact_by_name(db, args.name)
    if cmd == "resolve":
        return contacts.get_contact_by_account(db, args.platform, args.scope, args.external_id)
    if cmd == "link":
        return contacts.link_account(db, args.contact_id, args.platform, args.scope,
                                     args.external_id, verified=args.verified)
    if cmd == "unlink":
        return {"removed": contacts.unlink_account(
            db, args.contact_id, args.platform, args.scope, args.external_id)}
    if cmd == "search":
        if args.kind == "lesson":
            return knowledge.search_lessons(db, args.query)
        return knowledge.search_knowledge(db, args.query, kind=args.kind)
    if cmd == "recent":
        return knowledge.get_recent_conversations(db, args.contact_id, args.platform, args.scope)
    if cmd == "remember":
        return {"id": knowledge.save_memory(db, args.contact_id, sys.stdin.read())}
    readers = {
        "show": contacts.get_contact,
        "channels": contacts.get_channels,
        "permissions": contacts.get_permissions,
        "relationships": contacts.get_relationships,
        "memories": knowledge.get_memories,
    }
    return readers[cmd](db, args.contact_id)


def main():
    args = parse_args()
    write = args.command in {"init", "import-people", "index", "add-contact", "link", "unlink", "remember"}
    try:
        with closing(connect(initialize=args.command == "init", readonly=not write)) as db:
            if args.command == "backup":
                result = {"backup": backup(db, args.destination)}
            else:
                with db:
                    db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
                    result = run(db, args)
    except (sqlite3.Error, OSError, TypeError, KeyError, ValueError) as error:
        sys.exit(f"Stella: {error}")
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
