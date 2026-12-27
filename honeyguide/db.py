"""Persistence stratum: SQLite schema and the ISO 8601 change log.

Purpose
    To hold every artefact of the apparatus -- plays, canonical recordings,
    uploads, the similarity graph, the API cache, dig results and the
    listener's verdicts -- in one portable file, and to record every
    mutating operation in an append-only ledger whose timestamps conform to
    ISO 8601 (UTC, second precision, explicit offset).

Design
    * ``recordings`` is the canonical identity; ``uploads`` maps the many
      YouTube video ids that carry one recording onto it.  That bijection
      is the whole of the reupload-deduplication scheme at rest.
    * ``PRAGMA user_version`` carries the schema revision so that later
      migrations may be applied idempotently.
    * Foreign keys are enforced; WAL journalling is used so a long dig does
      not block a concurrent read.

Sources
    SQLite PRAGMA documentation: https://www.sqlite.org/pragma.html
    ISO 8601-1:2019, date and time representations.
"""

import json
import sqlite3
from datetime import datetime, timezone

SCHEMA_VERSION = 1

SCHEMA = """
CREATE TABLE IF NOT EXISTS recordings (
    recording_key TEXT PRIMARY KEY,   -- canonical identity (see normalize)
    work_key      TEXT NOT NULL,      -- the underlying composition
    artist        TEXT,               -- performing/credited artist, if known
    base_title    TEXT NOT NULL,      -- title shorn of version and noise
    version_sig   TEXT NOT NULL,      -- e.g. 'remix:machaki' or ''
    first_seen    TEXT NOT NULL       -- ISO 8601 UTC
);
CREATE INDEX IF NOT EXISTS recordings_work ON recordings (work_key);

CREATE TABLE IF NOT EXISTS uploads (
    video_id      TEXT PRIMARY KEY,
    recording_key TEXT NOT NULL REFERENCES recordings (recording_key),
    channel       TEXT,
    raw_title     TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS plays (
    id            INTEGER PRIMARY KEY,
    video_id      TEXT NOT NULL REFERENCES uploads (video_id),
    played_at     TEXT NOT NULL,      -- ISO 8601 UTC from Takeout
    header        TEXT NOT NULL,      -- 'YouTube Music' or 'YouTube'
    music_score   REAL NOT NULL,      -- classifier confidence, 0..1+
    UNIQUE (video_id, played_at)
);

CREATE TABLE IF NOT EXISTS review_queue (
    video_id      TEXT PRIMARY KEY,
    raw_title     TEXT NOT NULL,
    channel       TEXT,
    music_score   REAL NOT NULL,
    decision      TEXT                -- NULL, 'music' or 'not_music'
);

CREATE TABLE IF NOT EXISTS artists (
    artist_key    TEXT PRIMARY KEY,   -- folded name
    name          TEXT NOT NULL,
    mbid          TEXT,
    listeners     INTEGER             -- Last.fm listener count, if fetched
);

CREATE TABLE IF NOT EXISTS edges (
    src           TEXT NOT NULL REFERENCES artists (artist_key),
    dst           TEXT NOT NULL REFERENCES artists (artist_key),
    weight        REAL NOT NULL,      -- fused similarity, 0..1
    provenance    TEXT NOT NULL,      -- JSON: per-source ranks
    PRIMARY KEY (src, dst)
);

CREATE TABLE IF NOT EXISTS api_cache (
    url           TEXT PRIMARY KEY,
    fetched_at    TEXT NOT NULL,
    body          TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS picks (
    run_id        TEXT NOT NULL,
    rank          INTEGER NOT NULL,
    kind          TEXT NOT NULL,      -- 'lateral' or 'version'
    artist        TEXT,
    title         TEXT NOT NULL,
    score         REAL NOT NULL,
    trail         TEXT NOT NULL,      -- JSON list explaining the pick
    spotify_uri   TEXT,
    PRIMARY KEY (run_id, rank)
);

CREATE TABLE IF NOT EXISTS verdicts (
    subject       TEXT PRIMARY KEY,   -- 'artist:<key>' or 'rec:<key>'
    verdict       TEXT NOT NULL CHECK (verdict IN ('keep', 'skip')),
    decided_at    TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS change_log (
    id            INTEGER PRIMARY KEY,
    at            TEXT NOT NULL,      -- ISO 8601 UTC, e.g. 2026-12-08T11:25:00+00:00
    operation     TEXT NOT NULL,      -- verb, e.g. 'ingest', 'expand'
    entity        TEXT NOT NULL,      -- table or subject affected
    detail        TEXT NOT NULL       -- JSON payload
);
"""


def utc_now_iso():
    """Return the present instant as an ISO 8601 UTC string, second precision."""
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def connect(path):
    """Open (creating if need be) the Honeyguide database at PATH.

    The schema is applied idempotently and the revision recorded in
    ``user_version``; a database bearing a newer revision is refused rather
    than silently misread.
    """
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    found = conn.execute("PRAGMA user_version").fetchone()[0]
    if found > SCHEMA_VERSION:
        raise RuntimeError(
            f"database schema {found} is newer than this program ({SCHEMA_VERSION})")
    conn.executescript(SCHEMA)
    conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
    return conn


def log_change(conn, operation, entity, detail):
    """Append one entry to the change log.  DETAIL is serialised as JSON."""
    conn.execute(
        "INSERT INTO change_log (at, operation, entity, detail) VALUES (?, ?, ?, ?)",
        (utc_now_iso(), operation, entity, json.dumps(detail, sort_keys=True)))
