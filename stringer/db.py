import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from pathlib import Path

from flask import current_app, g

RACKET_CHARGE = "COALESCE(job_rackets.override_cents, job_rackets.suggested_cents)"
JOB_DETAILS = f"""
    SELECT jobs.*, strings.name AS string_name, first_racket.tension AS racket_tension,
           totals.racket_count, totals.rackets_ready, totals.charge_cents
    FROM jobs
    JOIN (
        SELECT job_id, COUNT(*) AS racket_count, COUNT(ready_at) AS rackets_ready,
               CASE WHEN COUNT({RACKET_CHARGE}) = COUNT(*) THEN SUM({RACKET_CHARGE}) END AS charge_cents
        FROM job_rackets GROUP BY job_id
    ) totals ON totals.job_id = jobs.id
    JOIN job_rackets first_racket ON first_racket.job_id = jobs.id AND first_racket.position = 1
    LEFT JOIN strings ON strings.id = first_racket.string_id
"""

SCHEMA = """
CREATE TABLE IF NOT EXISTS operator_sessions (
    id TEXT PRIMARY KEY NOT NULL,
    subject TEXT NOT NULL,
    refresh_token BLOB NOT NULL,
    refresh_at INTEGER NOT NULL,
    expires_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS purchases (
    id INTEGER PRIMARY KEY,
    submission_key TEXT NOT NULL UNIQUE,
    purchased_on TEXT NOT NULL,
    amount_cents INTEGER NOT NULL CHECK (amount_cents >= 0),
    note TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS strings (
    id INTEGER PRIMARY KEY,
    name TEXT COLLATE NOCASE NOT NULL UNIQUE,
    adult_cents INTEGER NOT NULL CHECK (adult_cents >= 0)
);
CREATE TABLE IF NOT EXISTS jobs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    submission_key TEXT NOT NULL UNIQUE,
    owner_token TEXT NOT NULL UNIQUE,
    first_name TEXT NOT NULL,
    last_name TEXT NOT NULL,
    received_at TEXT NOT NULL,
    tension TEXT NOT NULL DEFAULT '',
    string_id INTEGER REFERENCES strings(id),
    child INTEGER NOT NULL DEFAULT 0 CHECK (child IN (0, 1)),
    suggested_cents INTEGER CHECK (suggested_cents >= 0),
    override_cents INTEGER CHECK (override_cents >= 0),
    priority INTEGER NOT NULL DEFAULT 0 CHECK (priority IN (0, 1)),
    status TEXT NOT NULL DEFAULT 'received'
        CHECK (status IN ('received', 'ready', 'returned')),
    paid_at TEXT,
    ready_at TEXT,
    returned_at TEXT
);
CREATE TABLE IF NOT EXISTS pickup_notifications (
    job_id INTEGER PRIMARY KEY REFERENCES jobs(id),
    email TEXT,
    claimed_at TEXT,
    state TEXT NOT NULL DEFAULT 'subscribed'
        CHECK (state IN ('subscribed', 'queued', 'sending', 'sent', 'failed', 'uncertain'))
);
CREATE TABLE IF NOT EXISTS job_rackets (
    job_id INTEGER NOT NULL REFERENCES jobs(id),
    position INTEGER NOT NULL CHECK (position >= 1),
    tension TEXT NOT NULL DEFAULT '',
    string_id INTEGER REFERENCES strings(id),
    child INTEGER NOT NULL DEFAULT 0 CHECK (child IN (0, 1)),
    suggested_cents INTEGER CHECK (suggested_cents >= 0),
    override_cents INTEGER CHECK (override_cents >= 0),
    ready_at TEXT,
    PRIMARY KEY (job_id, position)
);
"""


def connect(path: str | Path) -> sqlite3.Connection:
    connection = sqlite3.connect(path)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    return connection


def db() -> sqlite3.Connection:
    if "db" not in g:
        g.db = connect(current_app.config["DATABASE"])
    return g.db


@contextmanager
def write() -> Iterator[sqlite3.Connection]:
    connection = db()
    with connection:
        connection.execute("BEGIN IMMEDIATE")
        yield connection


def init_db(path: str | Path) -> None:
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    with closing(connect(path)) as connection, connection:
        connection.executescript("BEGIN IMMEDIATE;\n" + SCHEMA)
        columns = {column["name"] for column in connection.execute("PRAGMA table_info(jobs)")}
        if "paid_at" not in columns:
            connection.execute("ALTER TABLE jobs ADD COLUMN paid_at TEXT")
        connection.execute("""
            INSERT INTO job_rackets (job_id, position, tension, string_id, child,
                                     suggested_cents, override_cents, ready_at)
            SELECT id, 1, tension, string_id, child, suggested_cents, override_cents,
                   CASE WHEN status != 'received' THEN COALESCE(ready_at, returned_at, received_at) END
            FROM jobs WHERE NOT EXISTS (SELECT 1 FROM job_rackets WHERE job_id = jobs.id)
        """)


def close_db(_error: BaseException | None = None) -> None:
    connection = g.pop("db", None)
    if connection is not None:
        connection.close()
