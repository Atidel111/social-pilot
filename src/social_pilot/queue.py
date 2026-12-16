"""SQLite is the source of truth. Uncertain external writes are never retried."""
from __future__ import annotations

import json
import sqlite3
import uuid
from contextlib import contextmanager
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS inbox (
    source_key TEXT PRIMARY KEY, state TEXT NOT NULL, detail TEXT NOT NULL, created TEXT DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS jobs (
    id INTEGER PRIMARY KEY, source_key TEXT NOT NULL REFERENCES inbox(source_key), payload TEXT NOT NULL,
    state TEXT NOT NULL DEFAULT 'queued', result TEXT, live INTEGER NOT NULL, target TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS jobs_state ON jobs(state, id);
CREATE TABLE IF NOT EXISTS profile (
    key TEXT PRIMARY KEY, value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS setup_steps (
    platform TEXT NOT NULL, step_index INTEGER NOT NULL, title_en TEXT NOT NULL, title_ar TEXT NOT NULL,
    done INTEGER NOT NULL DEFAULT 0, done_at TEXT, PRIMARY KEY(platform, step_index)
);
CREATE TABLE IF NOT EXISTS accounts (
    account_id TEXT PRIMARY KEY, platform TEXT NOT NULL, label TEXT NOT NULL, target TEXT NOT NULL,
    created TEXT DEFAULT CURRENT_TIMESTAMP, UNIQUE(platform, target)
);
CREATE TABLE IF NOT EXISTS intelligence_events (
    id INTEGER PRIMARY KEY,
    source TEXT NOT NULL,
    state TEXT NOT NULL,
    confidence REAL NOT NULL,
    detail TEXT NOT NULL,
    created TEXT DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS provisioning_accounts (
    platform TEXT PRIMARY KEY, status TEXT NOT NULL DEFAULT 'not_started',
    handle TEXT NOT NULL DEFAULT '', profile_url TEXT NOT NULL DEFAULT '',
    existing_account INTEGER NOT NULL DEFAULT 0,
    blocker_code TEXT NOT NULL DEFAULT '', blocker_detail TEXT NOT NULL DEFAULT '',
    attempt_count INTEGER NOT NULL DEFAULT 0, next_retry_at TEXT,
    generated_json TEXT, created_at TEXT DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS provisioning_tasks (
    id INTEGER PRIMARY KEY, platform TEXT NOT NULL, task_key TEXT NOT NULL,
    title_en TEXT NOT NULL, title_ar TEXT NOT NULL, mode TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending', sort INTEGER NOT NULL DEFAULT 0,
    done_at TEXT, UNIQUE(platform, task_key)
);
CREATE TABLE IF NOT EXISTS provisioning_audit (
    id INTEGER PRIMARY KEY, platform TEXT NOT NULL, event TEXT NOT NULL,
    detail TEXT NOT NULL DEFAULT '{}', created TEXT DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS provisioning_audit_platform ON provisioning_audit(platform, id);
CREATE TABLE IF NOT EXISTS provisioning_runs (
    id INTEGER PRIMARY KEY, platform TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'running',
    driver TEXT NOT NULL DEFAULT 'manual', current_step INTEGER NOT NULL DEFAULT 0,
    checkpoint TEXT NOT NULL DEFAULT '', instruction_en TEXT NOT NULL DEFAULT '',
    instruction_ar TEXT NOT NULL DEFAULT '', blocker_code TEXT NOT NULL DEFAULT '',
    blocker_detail TEXT NOT NULL DEFAULT '', next_retry_at TEXT,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP, updated_at TEXT DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS provisioning_runs_platform ON provisioning_runs(platform, id);
CREATE TABLE IF NOT EXISTS provisioning_run_steps (
    id INTEGER PRIMARY KEY, run_id INTEGER NOT NULL REFERENCES provisioning_runs(id),
    sort INTEGER NOT NULL, step_key TEXT NOT NULL, kind TEXT NOT NULL,
    title_en TEXT NOT NULL, title_ar TEXT NOT NULL, instruction_en TEXT NOT NULL DEFAULT '',
    instruction_ar TEXT NOT NULL DEFAULT '', status TEXT NOT NULL DEFAULT 'pending',
    detail TEXT NOT NULL DEFAULT '{}', created_at TEXT DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT DEFAULT CURRENT_TIMESTAMP, UNIQUE(run_id, sort)
);
CREATE TABLE IF NOT EXISTS owner_vault (
    id INTEGER PRIMARY KEY CHECK(id=1), salt TEXT NOT NULL, ciphertext TEXT NOT NULL,
    updated_at TEXT DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS content_calendar (
    id INTEGER PRIMARY KEY, day_offset INTEGER NOT NULL, date TEXT NOT NULL,
    platform TEXT NOT NULL, format TEXT NOT NULL, pillar TEXT NOT NULL,
    title TEXT NOT NULL, caption_en TEXT NOT NULL, caption_ar TEXT NOT NULL,
    hashtags TEXT NOT NULL DEFAULT '[]', scheduled_at TEXT NOT NULL,
    timezone TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'draft'
);
CREATE TABLE IF NOT EXISTS trend_signals (
    id INTEGER PRIMARY KEY, fingerprint TEXT NOT NULL UNIQUE, topic TEXT NOT NULL,
    source TEXT NOT NULL, pillar TEXT NOT NULL, keywords TEXT NOT NULL DEFAULT '[]',
    momentum REAL NOT NULL, relevance REAL NOT NULL, competition REAL NOT NULL,
    score REAL NOT NULL, observed_at TEXT NOT NULL,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP, updated_at TEXT DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS trend_signals_score ON trend_signals(score DESC);
CREATE TABLE IF NOT EXISTS performance_events (
    id INTEGER PRIMARY KEY, fingerprint TEXT NOT NULL UNIQUE, platform TEXT NOT NULL,
    pillar TEXT NOT NULL, format TEXT NOT NULL, hour INTEGER NOT NULL,
    views REAL NOT NULL DEFAULT 0, engagements REAL NOT NULL DEFAULT 0,
    watch_minutes REAL NOT NULL DEFAULT 0, followers_gained REAL NOT NULL DEFAULT 0,
    ctr REAL NOT NULL DEFAULT 0, retention REAL NOT NULL DEFAULT 0,
    reward REAL NOT NULL, published_at TEXT NOT NULL,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS content_queue (
    id INTEGER PRIMARY KEY, fingerprint TEXT NOT NULL UNIQUE, platform TEXT NOT NULL,
    format TEXT NOT NULL, pillar TEXT NOT NULL, topic TEXT NOT NULL, title TEXT NOT NULL,
    caption_en TEXT NOT NULL, caption_ar TEXT NOT NULL,
    hashtags TEXT NOT NULL DEFAULT '[]', scheduled_at TEXT NOT NULL,
    timezone TEXT NOT NULL, score REAL NOT NULL, status TEXT NOT NULL DEFAULT 'draft',
    created_at TEXT DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS content_queue_due ON content_queue(status, scheduled_at);
"""


class Queue:
    def __init__(self, home: Path):
        home.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.path = home / "queue.sqlite3"
        with self.connect() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript(SCHEMA)
            # Dates of birth are never persisted: scrub the legacy web_inputs field.
            row = db.execute("SELECT value FROM profile WHERE key='web_inputs'").fetchone()
            if row:
                try:
                    inputs = json.loads(row[0])
                except ValueError:
                    inputs = None
                if isinstance(inputs, dict) and inputs.pop("birthdate", None) is not None:
                    db.execute("UPDATE profile SET value=? WHERE key='web_inputs'",
                               (json.dumps(inputs, ensure_ascii=False),))

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        try:
            db.execute("PRAGMA foreign_keys=ON")
            with db:
                yield db
        finally:
            db.close()

    def has(self, key: str) -> bool:
        with self.connect() as db:
            return bool(db.execute("SELECT 1 FROM inbox WHERE source_key=?", (key,)).fetchone())

    def add_account(self, platform: str, label: str, target: str) -> str:
        account_id = uuid.uuid4().hex[:12]
        with self.connect() as db:
            db.execute(
                "INSERT INTO accounts(account_id,platform,label,target) VALUES(?,?,?,?)",
                (account_id, platform, label, target),
            )
        return account_id

    def list_accounts(self) -> list[dict]:
        with self.connect() as db:
            rows = db.execute(
                "SELECT account_id,platform,label,target,created FROM accounts ORDER BY platform,label"
            ).fetchall()
        return [dict(row) for row in rows]

    def get_account(self, account_id: str) -> dict | None:
        with self.connect() as db:
            row = db.execute(
                "SELECT account_id,platform,label,target FROM accounts WHERE account_id=?",
                (account_id,),
            ).fetchone()
        return None if row is None else dict(row)

    def remove_account(self, account_id: str) -> bool:
        with self.connect() as db:
            return bool(db.execute("DELETE FROM accounts WHERE account_id=?", (account_id,)).rowcount)

    def has_account_target(self, platform: str, target: str) -> bool:
        with self.connect() as db:
            return bool(db.execute(
                "SELECT 1 FROM accounts WHERE platform=? AND target=?", (platform, target)
            ).fetchone())

    def record_intelligence(self, source: str, analysis: dict) -> None:
        detail = json.dumps(analysis, ensure_ascii=False)
        with self.connect() as db:
            db.execute(
                "INSERT INTO intelligence_events(source,state,confidence,detail) VALUES(?,?,?,?)",
                (source[:100], str(analysis.get("state", "unknown"))[:100],
                 float(analysis.get("confidence", 0)), detail[:10000]),
            )

    def intelligence_history(self, limit: int = 20) -> list[dict]:
        with self.connect() as db:
            rows = db.execute(
                "SELECT id,source,state,confidence,detail,created FROM intelligence_events "
                "ORDER BY id DESC LIMIT ?", (max(0, min(limit, 100)),)
            ).fetchall()
        result = []
        for row in rows:
            item = dict(row)
            try:
                item["analysis"] = json.loads(item.pop("detail"))
            except ValueError:
                item["analysis"] = {}
            result.append(item)
        return result

    def record(self, key: str, state: str, detail: str = "", *, jobs: list[dict] | None = None,
               live: bool = False, targets: dict[str, str] | None = None) -> bool:
        with self.connect() as db:
            ok = db.execute("INSERT OR IGNORE INTO inbox(source_key,state,detail) VALUES(?,?,?)",
                            (key, state, detail)).rowcount
            if ok:
                for job in jobs or []:
                    job = dict(job)
                    target = job.pop("_target", (targets or {}).get(job["platform"], ""))
                    job.pop("account", None)
                    db.execute("INSERT INTO jobs(source_key,payload,live,target) VALUES(?,?,?,?)",
                               (key, json.dumps(job, ensure_ascii=False), live, target))
            return bool(ok)

    def peek(self):
        with self.connect() as db:
            return db.execute("""SELECT * FROM jobs WHERE state='queued'
                                 AND NOT EXISTS (SELECT 1 FROM jobs WHERE state IN ('running','review'))
                                 ORDER BY id LIMIT 1""").fetchone()

    def claim(self, job_id: int) -> bool:
        with self.connect() as db:
            return bool(db.execute("""UPDATE jobs SET state='running' WHERE id=? AND state='queued'
                                      AND NOT EXISTS (SELECT 1 FROM jobs WHERE state IN ('running','review'))""",
                                   (job_id,)).rowcount)

    def finish(self, job_id: int, state: str, result: dict):
        with self.connect() as db:
            db.execute("UPDATE jobs SET state=?,result=? WHERE id=? AND state='running'",
                       (state, json.dumps(result, ensure_ascii=False), job_id))

    def dismiss(self, job_id: int) -> bool:
        with self.connect() as db:
            return bool(db.execute("UPDATE jobs SET state='dismissed' WHERE id=? AND state IN ('running','review')",
                                   (job_id,)).rowcount)

    def set_profile(self, key: str, value: str) -> None:
        with self.connect() as db:
            db.execute("INSERT INTO profile(key,value) VALUES(?,?) "
                       "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, value))

    def get_profile(self, key: str) -> str | None:
        with self.connect() as db:
            row = db.execute("SELECT value FROM profile WHERE key=?", (key,)).fetchone()
        return None if row is None else row["value"]

    def status(self, *, job_labels: bool = False) -> dict:
        with self.connect() as db:
            counts = dict(db.execute("SELECT state,count(*) FROM jobs GROUP BY state").fetchall())
            labels = ",json_extract(payload,'$.platform') AS platform,json_extract(payload,'$.title') AS title"
            rows = db.execute("SELECT id,source_key,state,target,result" + (labels if job_labels else "")
                              + " FROM jobs ORDER BY id DESC LIMIT 30")
            inbox = db.execute("SELECT * FROM inbox WHERE state!='ignored' ORDER BY rowid DESC LIMIT 20")
            return {"counts": counts, "jobs": [dict(row) for row in rows], "inbox": [dict(row) for row in inbox]}
