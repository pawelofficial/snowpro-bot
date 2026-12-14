"""SQLite storage: one file holds topics, links, scraped docs, jobs and questions."""

import sqlite3
from datetime import datetime, timezone

from snowpro import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS topics (
    topic_id        TEXT PRIMARY KEY,          -- e.g. '1.4-07'
    domain_id       TEXT NOT NULL,             -- '1.0'
    domain_name     TEXT NOT NULL,
    domain_weight   REAL NOT NULL,             -- percent of the exam
    objective_id    TEXT NOT NULL,             -- '1.4'
    objective_name  TEXT NOT NULL,
    path            TEXT NOT NULL,             -- 'Best practices > Workloads > High concurrency'
    name            TEXT NOT NULL,             -- leaf name
    excluded        INTEGER NOT NULL DEFAULT 0,-- 1 = guide says "not tested until GA"
    note            TEXT
);

CREATE TABLE IF NOT EXISTS topic_links (
    topic_id  TEXT NOT NULL REFERENCES topics(topic_id),
    url       TEXT NOT NULL,
    rank      INTEGER NOT NULL,
    PRIMARY KEY (topic_id, url)
);

CREATE TABLE IF NOT EXISTS pages (
    url          TEXT PRIMARY KEY,
    final_url    TEXT,
    title        TEXT,
    http_status  INTEGER,
    fetched_at   TEXT,
    html_z       BLOB,                         -- zlib-compressed raw HTML (for --reparse)
    error        TEXT
);

CREATE TABLE IF NOT EXISTS sections (
    url           TEXT NOT NULL,               -- page url
    ord           INTEGER NOT NULL,
    anchor        TEXT,                        -- heading id; NULL for the page intro
    level         INTEGER NOT NULL,
    heading       TEXT NOT NULL,
    heading_path  TEXT NOT NULL,
    section_url   TEXT NOT NULL,               -- url#anchor
    text          TEXT NOT NULL,               -- markdown
    PRIMARY KEY (url, ord)
);
CREATE INDEX IF NOT EXISTS ix_sections_section_url ON sections(section_url);

CREATE TABLE IF NOT EXISTS jobs (
    job_id      INTEGER PRIMARY KEY AUTOINCREMENT,
    kind        TEXT NOT NULL,                 -- 'generate' | 'verify'
    topic_id    TEXT,
    payload     TEXT NOT NULL,                 -- JSON
    status      TEXT NOT NULL DEFAULT 'pending', -- pending | done | failed
    error       TEXT,
    runner      TEXT,                          -- 'session' | 'claude-cli'
    cost_usd    REAL,                          -- notional cost reported by claude -p
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_jobs_status ON jobs(kind, status);

CREATE TABLE IF NOT EXISTS questions (
    question_id     INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id          INTEGER REFERENCES jobs(job_id),
    topic_id        TEXT NOT NULL REFERENCES topics(topic_id),
    qtype           TEXT NOT NULL,             -- 'single' | 'multiple'
    difficulty      TEXT,
    stem            TEXT NOT NULL,
    options         TEXT NOT NULL,             -- JSON [{letter, text, correct, rationale}]
    correct         TEXT NOT NULL,             -- 'B' or 'A,D'
    explanation     TEXT NOT NULL,
    source_url      TEXT,
    evidence_quote  TEXT,
    status          TEXT NOT NULL,             -- accepted | rejected | duplicate
    reject_reason   TEXT,
    verify_status   TEXT,                      -- NULL | pass | flag (key confirmed, docs support unclear) | fail
    verify_notes    TEXT,
    created_at      TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_questions_topic ON questions(topic_id, status);
"""


def now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def connect() -> sqlite3.Connection:
    config.ensure_dirs()
    conn = sqlite3.connect(config.DB_PATH, timeout=60)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=60000")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.executescript(SCHEMA)
    return conn
