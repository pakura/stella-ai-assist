CREATE TABLE organizations (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL UNIQUE CHECK(length(trim(name)) > 0)
);

CREATE TABLE contacts (
    id TEXT PRIMARY KEY NOT NULL CHECK(length(trim(id)) > 0),
    name TEXT NOT NULL CHECK(length(trim(name)) > 0),
    name_key TEXT NOT NULL,
    preferred_name TEXT,
    relationship TEXT NOT NULL,
    organization_id INTEGER REFERENCES organizations(id),
    position TEXT,
    profile TEXT NOT NULL DEFAULT '',
    recorded_at TEXT NOT NULL
);
CREATE INDEX contacts_by_name ON contacts(name_key);
CREATE INDEX contacts_by_organization ON contacts(organization_id);

CREATE TABLE contact_phones (
    phone_e164 TEXT PRIMARY KEY NOT NULL
        CHECK(phone_e164 GLOB '+[1-9]*' AND length(phone_e164) BETWEEN 8 AND 16
              AND substr(phone_e164, 2) NOT GLOB '*[^0-9]*'),
    contact_id TEXT NOT NULL REFERENCES contacts(id) ON DELETE CASCADE
);
CREATE INDEX phones_by_contact ON contact_phones(contact_id);

CREATE TABLE contact_aliases (
    contact_id TEXT NOT NULL REFERENCES contacts(id) ON DELETE CASCADE,
    alias TEXT NOT NULL,
    alias_key TEXT NOT NULL,
    PRIMARY KEY(contact_id, alias_key)
);
CREATE INDEX aliases_by_name ON contact_aliases(alias_key);

-- IDs are opaque. A workspace, tenant or receiving WhatsApp account is part of the key.
CREATE TABLE contact_accounts (
    platform TEXT NOT NULL CHECK(platform IN ('teams','slack','whatsapp')),
    scope TEXT NOT NULL CHECK(length(trim(scope)) > 0 AND scope = trim(scope)),
    external_id TEXT NOT NULL CHECK(length(trim(external_id)) > 0 AND external_id = trim(external_id)),
    contact_id TEXT NOT NULL REFERENCES contacts(id) ON DELETE CASCADE,
    verified_at TEXT,
    PRIMARY KEY(platform, scope, external_id)
);
CREATE INDEX accounts_by_contact ON contact_accounts(contact_id, platform);

CREATE VIEW contact_channels AS
WITH channels(platform) AS (VALUES ('teams'), ('slack'), ('whatsapp'))
SELECT c.id AS contact_id, p.platform, a.scope, a.external_id,
       CASE WHEN a.external_id IS NULL THEN 'unlinked'
            WHEN a.verified_at IS NULL THEN 'pending' ELSE 'verified' END AS status
FROM contacts c CROSS JOIN channels p
LEFT JOIN contact_accounts a ON a.contact_id = c.id AND a.platform = p.platform;

CREATE TABLE relationships (
    contact_id TEXT NOT NULL REFERENCES contacts(id) ON DELETE CASCADE,
    related_id TEXT NOT NULL REFERENCES contacts(id) ON DELETE CASCADE,
    relation TEXT NOT NULL CHECK(length(trim(relation)) > 0),
    PRIMARY KEY(contact_id, related_id, relation),
    CHECK(contact_id <> related_id)
);
CREATE INDEX relationships_by_relative ON relationships(related_id);

-- Topic restrictions are independent from permission to perform an action.
CREATE TABLE permissions (
    contact_id TEXT NOT NULL REFERENCES contacts(id) ON DELETE CASCADE,
    action TEXT NOT NULL,
    topic TEXT NOT NULL,
    effect TEXT NOT NULL CHECK(effect IN ('only','deny','require_approval')),
    PRIMARY KEY(contact_id, action, topic)
);

CREATE TABLE knowledge (
    id INTEGER PRIMARY KEY,
    path TEXT NOT NULL UNIQUE,
    kind TEXT NOT NULL CHECK(kind IN ('knowledge','skill','plan')),
    title TEXT NOT NULL,
    body TEXT NOT NULL
);
CREATE VIRTUAL TABLE knowledge_fts USING fts5(title, body, content='knowledge', content_rowid='id');
CREATE TRIGGER knowledge_added AFTER INSERT ON knowledge BEGIN
    INSERT INTO knowledge_fts(rowid,title,body) VALUES(new.id,new.title,new.body);
END;
CREATE TRIGGER knowledge_removed AFTER DELETE ON knowledge BEGIN
    INSERT INTO knowledge_fts(knowledge_fts,rowid,title,body) VALUES('delete',old.id,old.title,old.body);
END;
CREATE TRIGGER knowledge_updated AFTER UPDATE ON knowledge BEGIN
    INSERT INTO knowledge_fts(knowledge_fts,rowid,title,body) VALUES('delete',old.id,old.title,old.body);
    INSERT INTO knowledge_fts(rowid,title,body) VALUES(new.id,new.title,new.body);
END;
CREATE TABLE skills (
    id TEXT PRIMARY KEY NOT NULL,
    document_id INTEGER NOT NULL UNIQUE REFERENCES knowledge(id) ON DELETE CASCADE
);
CREATE TABLE lessons (
    id INTEGER PRIMARY KEY,
    skill_id TEXT REFERENCES skills(id) ON DELETE SET NULL,
    question TEXT NOT NULL,
    outcome TEXT NOT NULL,
    lesson TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'candidate' CHECK(status IN ('candidate','approved','rejected')),
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE VIRTUAL TABLE lessons_fts USING fts5(question, outcome, lesson, content='lessons', content_rowid='id');
CREATE TRIGGER lesson_added AFTER INSERT ON lessons BEGIN
    INSERT INTO lessons_fts(rowid,question,outcome,lesson) VALUES(new.id,new.question,new.outcome,new.lesson);
END;
CREATE TRIGGER lesson_removed AFTER DELETE ON lessons BEGIN
    INSERT INTO lessons_fts(lessons_fts,rowid,question,outcome,lesson)
        VALUES('delete',old.id,old.question,old.outcome,old.lesson);
END;
CREATE TRIGGER lesson_updated AFTER UPDATE OF question,outcome,lesson ON lessons BEGIN
    INSERT INTO lessons_fts(lessons_fts,rowid,question,outcome,lesson)
        VALUES('delete',old.id,old.question,old.outcome,old.lesson);
    INSERT INTO lessons_fts(rowid,question,outcome,lesson) VALUES(new.id,new.question,new.outcome,new.lesson);
END;

CREATE TABLE conversations (
    id INTEGER PRIMARY KEY,
    platform TEXT NOT NULL,
    scope TEXT NOT NULL,
    chat_id TEXT NOT NULL,
    thread_id TEXT NOT NULL DEFAULT '',
    summary TEXT NOT NULL DEFAULT '',
    paused_until TEXT,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(platform, scope, chat_id, thread_id)
);
CREATE TABLE conversation_contacts (
    contact_id TEXT NOT NULL REFERENCES contacts(id) ON DELETE CASCADE,
    conversation_id INTEGER NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
    PRIMARY KEY(contact_id, conversation_id)
);
CREATE TABLE memories (
    id INTEGER PRIMARY KEY,
    contact_id TEXT NOT NULL REFERENCES contacts(id) ON DELETE CASCADE,
    note TEXT NOT NULL CHECK(length(trim(note)) > 0),
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX memories_by_contact ON memories(contact_id,id DESC);
CREATE TABLE tasks (
    id INTEGER PRIMARY KEY,
    conversation_id INTEGER REFERENCES conversations(id),
    description TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending' CHECK(status IN ('pending','active','done','cancelled','failed')),
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE approvals (
    id INTEGER PRIMARY KEY,
    task_id INTEGER NOT NULL REFERENCES tasks(id),
    version INTEGER NOT NULL CHECK(version > 0),
    draft TEXT NOT NULL,
    decision TEXT NOT NULL DEFAULT 'pending' CHECK(decision IN ('pending','approved','takeover','revise','expired')),
    expires_at TEXT,
    UNIQUE(task_id,version)
);
CREATE TABLE action_logs (
    id INTEGER PRIMARY KEY,
    task_id INTEGER REFERENCES tasks(id),
    action TEXT NOT NULL,
    result TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
