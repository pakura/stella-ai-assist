import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from stella import backup, connect, contacts, knowledge


class StoreTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.db = connect(self.root / "test.sqlite3", initialize=True)
        self.addCleanup(self.db.close)
        with self.db:
            contacts.add_contact(self.db, id="a", name="სოფო ერთი", relationship="ტესტი",
                                 phones=["+995 555 000 011"], aliases=["სოფი"])
            contacts.add_contact(self.db, id="b", name="სოფო ორი", relationship="ტესტი")

    def test_phone_alias_and_name_ambiguity(self):
        for number in ("+995(555)000011", "555-000-011", "995555000011", "00995555000011"):
            self.assertEqual(contacts.get_contact_by_phone(self.db, number)["id"], "a")
        for alias in ("სოფი", "სოფის", "სოფი".upper()):
            self.assertEqual(contacts.find_contact_by_name(self.db, alias)[0]["id"], "a")
        self.assertEqual(len(contacts.find_contact_by_name(self.db, "სოფო")), 2)
        self.assertIsNone(contacts.get_contact_by_phone(self.db, "+995555000012"))

    def test_platform_scope_verification_and_ownership(self):
        resolve = contacts.get_contact_by_account
        link = contacts.link_account
        self.assertEqual(len(contacts.get_channels(self.db, "a")), 3)
        with self.db:
            link(self.db, "a", "slack", "workspace", "0001")
            self.assertIsNone(resolve(self.db, "slack", "workspace", "0001"))
            link(self.db, "a", "slack", "workspace", "0001", verified=True)
            link(self.db, "a", "slack", "workspace", "0001")
            link(self.db, "b", "slack", "other", "0001", verified=True)
            link(self.db, "b", "teams", "workspace", "0001", verified=True)
            link(self.db, "a", "whatsapp", "owner", "0001", verified=True)
        with self.assertRaises(ValueError), self.db:
            link(self.db, "b", "slack", "workspace", "0001", verified=True)
        self.assertIsNone(resolve(self.db, "slack", "workspace", "1"))
        self.assertIsNone(resolve(self.db, "whatsapp", "owner", "995555000011"))
        self.assertEqual(resolve(self.db, "slack", "workspace", "0001")["id"], "a")
        self.assertEqual(resolve(self.db, "slack", "other", "0001")["id"], "b")
        self.assertEqual(resolve(self.db, "teams", "workspace", "0001")["id"], "b")
        self.assertEqual(resolve(self.db, "whatsapp", "owner", "0001")["id"], "a")
        with self.db:
            self.assertEqual(contacts.unlink_account(self.db, "a", "teams", "workspace", "0001"), 0)
            self.assertEqual(contacts.unlink_account(self.db, "b", "teams", "workspace", "0001"), 1)
        self.assertIsNone(resolve(self.db, "teams", "workspace", "0001"))

    def test_import_rollback_and_retry(self):
        people = self.root / "people"
        people.mkdir()
        metadata = {"c": {"relationship": "ტესტი", "relationships": {"d": "ძმა"}},
                    "d": {"relationship": "ტესტი", "permissions": [["discuss", "work", "only"]]}}
        (people / "migration.json").write_text(json.dumps(metadata), encoding="utf-8")
        for key in metadata:
            (people / f"{key}.md").write_text(
                f'---\nid: {key}\nname: "ტესტი"\nphone_e164: "+995555000012"\n'
                'aliases: []\nrecorded_at: "2026-01-01"\n---\n\nშენიშვნა', encoding="utf-8")
        with self.assertRaises(sqlite3.IntegrityError), self.db:
            contacts.import_people(self.db, people)
        self.assertIsNone(contacts.get_contact(self.db, "c"))
        profile = people / "d.md"
        profile.write_text(profile.read_text(encoding="utf-8").replace("0012", "0013"), encoding="utf-8")
        with self.db:
            self.assertEqual(contacts.import_people(self.db, people), 2)
            self.assertEqual(contacts.import_people(self.db, people), 0)
        self.assertEqual(contacts.get_relationships(self.db, "c")[0]["relation"], "ძმა")
        self.assertEqual(contacts.get_permissions(self.db, "d")[0]["effect"], "only")

    def test_search_refresh_and_approval(self):
        skill = self.root / "skills" / "sample" / "SKILL.md"
        skill.parent.mkdir(parents=True)
        skill.write_text("# შემოწმება\nგანათლება", encoding="utf-8")
        doc = self.root / "knowledge" / "test.md"
        doc.parent.mkdir()
        doc.write_text("# განათლების ჩანაწერი", encoding="utf-8")
        (self.root / "README.md").write_text("# განათლება", encoding="utf-8")
        with self.db:
            self.assertEqual(knowledge.index_documents(self.db, self.root), 3)
            for kind in ("knowledge", "plan", "skill"):
                found = knowledge.search_knowledge(self.db, "განათლებ", kind=kind)
                self.assertEqual([x["kind"] for x in found], [kind])
            self.db.execute("INSERT INTO lessons(question,outcome,lesson) VALUES('q','a','ცარიელი სია')")
            self.assertFalse(knowledge.search_lessons(self.db, "ცარიელი"))
            self.db.execute("UPDATE lessons SET status='approved'")
            self.assertEqual(len(knowledge.search_lessons(self.db, "ცარიელი")), 1)
            doc.write_text("# შეცვლილი", encoding="utf-8")
            skill.unlink()
            knowledge.index_documents(self.db, self.root)
            self.assertFalse(knowledge.search_knowledge(self.db, "განათლებ"))
            self.assertTrue(knowledge.search_knowledge(self.db, "შეცვლილი"))
            self.assertFalse(self.db.execute("SELECT id FROM skills").fetchall())

    def test_backup_memory_and_conversation_scope(self):
        with self.db:
            knowledge.save_memory(self.db, "a", "ტესტი")
            self.db.execute("INSERT INTO conversations(platform,scope,chat_id) VALUES('teams','t','c')")
            self.db.execute("INSERT INTO conversation_contacts VALUES('a',1)")
        copy = self.root / "snapshot.sqlite3"
        backup(self.db, copy)
        with self.assertRaises(FileExistsError):
            backup(self.db, copy)
        with closing(connect(copy, readonly=True)) as db:
            self.assertEqual(knowledge.get_memories(db, "a")[0]["note"], "ტესტი")
            self.assertFalse(knowledge.get_memories(db, "b"))
            self.assertEqual(len(knowledge.get_recent_conversations(db, "a", "teams", "t")), 1)
            self.assertFalse(knowledge.get_recent_conversations(db, "a", "teams", "x"))
            with self.assertRaises(sqlite3.OperationalError):
                knowledge.save_memory(db, "b", "ტესტი")
