"""Database helpers (SQLite). Kept very small and simple on purpose."""
import sqlite3
from flask import g, current_app

SCHEMA = """
CREATE TABLE IF NOT EXISTS admins (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    email TEXT NOT NULL UNIQUE,
    mobile TEXT,
    password_hash TEXT NOT NULL,
    is_main INTEGER NOT NULL DEFAULT 0,
    approved INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS students (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    usn TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    phone TEXT NOT NULL,
    email TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,
    approved INTEGER NOT NULL DEFAULT 0,      -- Main Admin must approve
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS notes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    title TEXT NOT NULL,
    filename TEXT NOT NULL,          -- random name on disk
    original_name TEXT NOT NULL,     -- name shown to the admin
    text TEXT NOT NULL DEFAULT '',   -- extracted text
    uploaded_by INTEGER,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS questions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    text TEXT NOT NULL,
    opt_a TEXT NOT NULL,
    opt_b TEXT NOT NULL,
    opt_c TEXT NOT NULL,
    opt_d TEXT NOT NULL,
    correct TEXT NOT NULL CHECK (correct IN ('A','B','C','D')),
    marks INTEGER NOT NULL DEFAULT 1,
    difficulty TEXT NOT NULL DEFAULT 'Medium',
    topic TEXT NOT NULL DEFAULT '',
    subject_code TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'approved',
    source TEXT NOT NULL DEFAULT 'manual',    -- manual / topic / pdf
    created_by INTEGER,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS exams (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    title TEXT NOT NULL,
    subject_code TEXT NOT NULL DEFAULT '',
    exam_date TEXT NOT NULL,         -- 'YYYY-MM-DDTHH:MM'
    duration_min INTEGER NOT NULL,
    total_marks INTEGER NOT NULL DEFAULT 0,
    pass_percent INTEGER NOT NULL DEFAULT 40,
    access_code TEXT NOT NULL,
    published INTEGER NOT NULL DEFAULT 0,
    closed INTEGER NOT NULL DEFAULT 0,        -- 1 = admin closed the exam
    created_by INTEGER,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS exam_questions (
    exam_id INTEGER NOT NULL REFERENCES exams(id) ON DELETE CASCADE,
    question_id INTEGER NOT NULL REFERENCES questions(id) ON DELETE CASCADE,
    PRIMARY KEY (exam_id, question_id)
);

CREATE TABLE IF NOT EXISTS eligible (
    exam_id INTEGER NOT NULL REFERENCES exams(id) ON DELETE CASCADE,
    usn TEXT NOT NULL,
    PRIMARY KEY (exam_id, usn)       -- this prevents duplicate USNs
);

CREATE TABLE IF NOT EXISTS attempts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    exam_id INTEGER NOT NULL REFERENCES exams(id) ON DELETE CASCADE,
    student_id INTEGER NOT NULL REFERENCES students(id) ON DELETE CASCADE,
    started_at TEXT NOT NULL,
    submitted_at TEXT,
    status TEXT NOT NULL DEFAULT 'in_progress',  -- in_progress / submitted
    score INTEGER,
    total INTEGER,
    percent REAL,
    result TEXT,                                  -- Pass / Fail
    UNIQUE (exam_id, student_id)     -- one attempt per student = no duplicate submissions
);

CREATE TABLE IF NOT EXISTS answers (
    attempt_id INTEGER NOT NULL REFERENCES attempts(id) ON DELETE CASCADE,
    question_id INTEGER NOT NULL REFERENCES questions(id) ON DELETE CASCADE,
    selected TEXT NOT NULL,
    PRIMARY KEY (attempt_id, question_id)
);
"""


def get_db():
    if "db" not in g:
        g.db = sqlite3.connect(current_app.config["DATABASE"])
        g.db.row_factory = sqlite3.Row
        g.db.execute("PRAGMA foreign_keys = ON")
    return g.db


def close_db(error=None):
    conn = g.pop("db", None)
    if conn is not None:
        conn.close()


def _add_column(table, column, definition):
    """Add a column to an old database. Returns True if it was added now."""
    columns = [row["name"] for row in get_db().execute(f"PRAGMA table_info({table})")]
    if column in columns:
        return False
    get_db().execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")
    return True


def init_db():
    get_db().executescript(SCHEMA)
    # Databases created earlier miss some columns: add them.
    _add_column("admins", "mobile", "TEXT")
    if _add_column("students", "approved", "INTEGER NOT NULL DEFAULT 0"):
        get_db().execute("UPDATE students SET approved=1")       # existing students keep access
    _add_column("questions", "subject_code", "TEXT NOT NULL DEFAULT ''")
    _add_column("exams", "subject_code", "TEXT NOT NULL DEFAULT ''")
    _add_column("exams", "closed", "INTEGER NOT NULL DEFAULT 0")
    if _add_column("questions", "created_by", "INTEGER"):
        owner = get_db().execute(
            "SELECT id FROM admins WHERE is_main=0 AND approved=1 ORDER BY id LIMIT 1").fetchone()
        if owner:
            get_db().execute("UPDATE questions SET created_by=?", (owner["id"],))
    get_db().execute("UPDATE questions SET status='approved' WHERE status!='approved'")
    get_db().commit()


def query_all(sql, args=()):
    return get_db().execute(sql, args).fetchall()


def query_one(sql, args=()):
    return get_db().execute(sql, args).fetchone()


def execute(sql, args=()):
    """Run INSERT/UPDATE/DELETE, commit, return the new row id."""
    conn = get_db()
    cur = conn.execute(sql, args)
    conn.commit()
    return cur.lastrowid
