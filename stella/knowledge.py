"""Rebuildable Markdown indexes and SQLite-backed context for local tools."""

import re
import unicodedata


PLANS = ("README.md", "KNOWLEDGE-INTAKE.md", "WORKFLOW.md", "CHANNELS.md", "VOICE.md")


def documents(root):
    for filename in PLANS:
        path = root / filename
        if path.is_file():
            yield "plan", path
    for kind, directory, pattern in (("knowledge", "knowledge", "*.md"),
                                     ("skill", "skills", "SKILL.md")):
        for path in sorted((root / directory).rglob(pattern)):
            if not path.is_file() or path.resolve() != path:
                raise ValueError(f"Expected a local Markdown file: {path.name}")
            yield kind, path


def index_documents(db, root):
    """Only update indexed copies. A caller-owned transaction covers all files."""
    root = root.resolve()
    previous = {row[0] for row in db.execute("SELECT path FROM knowledge")}
    current = set()
    for kind, path in documents(root):
        relative = path.relative_to(root).as_posix()
        current.add(relative)
        body = path.read_text(encoding="utf-8")
        heading = re.search(r"^# (.+)$", body, re.MULTILINE)
        fallback = path.parent.name if kind == "skill" else path.stem
        title = heading[1].strip() if heading else fallback
        db.execute("""
            INSERT INTO knowledge(kind,path,title,body) VALUES(?,?,?,?)
            ON CONFLICT(path) DO UPDATE SET
                title=excluded.title,body=excluded.body,kind=excluded.kind
            WHERE title<>excluded.title OR body<>excluded.body OR kind<>excluded.kind
        """, (kind, relative, title, body))
        if kind == "skill":
            skill_id = path.parent.relative_to(root / "skills").as_posix()
            db.execute("""
                INSERT OR IGNORE INTO skills(id,document_id)
                SELECT ?,id FROM knowledge WHERE path=?
            """, (skill_id, relative))
    for obsolete in previous - current:
        db.execute("DELETE FROM knowledge WHERE path=?", (obsolete,))
    return len(current)


def fts_query(query):
    words = re.findall(r"[^\W_]+", unicodedata.normalize("NFC", query).casefold())
    if not words:
        raise ValueError("Provide at least one search term")
    return " AND ".join(f'"{word}"*' for word in words)


def search_knowledge(db, query, *, kind="knowledge", limit=5):
    return [dict(row) for row in db.execute("""
        SELECT k.kind,k.path,k.title,snippet(knowledge_fts,1,'[',']','…',30) AS excerpt
        FROM knowledge_fts JOIN knowledge k ON k.id=knowledge_fts.rowid
        WHERE knowledge_fts MATCH ? AND k.kind=? ORDER BY rank,k.path LIMIT ?
    """, (fts_query(query), kind, limit))]


def search_lessons(db, query, *, limit=5):
    return [dict(row) for row in db.execute("""
        SELECT l.id,l.skill_id,l.question,l.outcome,l.lesson FROM lessons_fts
        JOIN lessons l ON l.id=lessons_fts.rowid
        WHERE lessons_fts MATCH ? AND l.status='approved' ORDER BY rank,l.id LIMIT ?
    """, (fts_query(query), limit))]


def get_recent_conversations(db, contact_id, platform, scope, *, limit=5):
    return [dict(row) for row in db.execute("""
        SELECT c.chat_id,c.thread_id,c.summary,c.updated_at FROM conversations c
        JOIN conversation_contacts m ON m.conversation_id=c.id
        WHERE m.contact_id=? AND c.platform=? AND c.scope=?
        ORDER BY c.updated_at DESC,c.id DESC LIMIT ?
    """, (contact_id, platform, scope, limit))]


def save_memory(db, contact_id, note):
    return db.execute("INSERT INTO memories(contact_id,note) VALUES(?,?)",
                      (contact_id, note.strip())).lastrowid


def get_memories(db, contact_id, *, limit=5):
    return [dict(row) for row in db.execute("""
        SELECT id,note,created_at FROM memories
        WHERE contact_id=? ORDER BY id DESC LIMIT ?
    """, (contact_id, limit))]
