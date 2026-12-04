"""SQLite 数据层：题目、判定（版本化）、成绩单（不可变快照）。"""

import json
import os
import sqlite3
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path

DEFAULT_DB = Path(__file__).resolve().parent.parent / "data" / "review.db"
DB_PATH = os.environ.get("DB_PATH", str(DEFAULT_DB))

_lock = threading.Lock()
_conn = None

SCHEMA = """
CREATE TABLE IF NOT EXISTS problems (
    id          TEXT PRIMARY KEY,
    name        TEXT NOT NULL,
    payload     TEXT NOT NULL,          -- JSON: steps / refs / rules
    created_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS judgments (
    id            TEXT PRIMARY KEY,
    problem_id    TEXT NOT NULL REFERENCES problems(id),
    examinee      TEXT NOT NULL,
    version       INTEGER NOT NULL,     -- 同一 (problem_id, examinee) 下递增
    entries       TEXT NOT NULL,        -- JSON: {seq: [错误码]}
    refs_override TEXT,                 -- JSON 或 NULL：覆盖题目默认引用
    note          TEXT,
    created_at    TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_judgments_pe ON judgments(problem_id, examinee);

CREATE TABLE IF NOT EXISTS reports (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    report_no        TEXT UNIQUE,       -- 单号，发布后不变
    judgment_id      TEXT NOT NULL REFERENCES judgments(id),
    problem_id       TEXT NOT NULL,
    examinee         TEXT NOT NULL,
    judgment_version INTEGER NOT NULL,
    total_max        REAL NOT NULL,
    total_score      REAL NOT NULL,
    detail           TEXT NOT NULL,     -- JSON 快照：判定内容 + 逐步扣分依据
    created_at       TEXT NOT NULL
);
"""


def now_iso():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def get_conn():
    global _conn
    if _conn is None:
        path = Path(DB_PATH)
        path.parent.mkdir(parents=True, exist_ok=True)
        _conn = sqlite3.connect(str(path), check_same_thread=False)
        _conn.row_factory = sqlite3.Row
        _conn.execute("PRAGMA foreign_keys = ON")
    return _conn


def init_db():
    with _lock:
        get_conn().executescript(SCHEMA)
        get_conn().commit()


def reset_for_tests():
    """仅自测用：关闭并丢弃连接。"""
    global _conn
    with _lock:
        if _conn is not None:
            _conn.close()
            _conn = None


# ---------------- 题目 ----------------

def insert_problem(name, payload):
    pid = uuid.uuid4().hex[:12]
    with _lock:
        get_conn().execute(
            "INSERT INTO problems(id, name, payload, created_at) VALUES (?,?,?,?)",
            (pid, name, json.dumps(payload, ensure_ascii=False), now_iso()),
        )
        get_conn().commit()
    return pid


def get_problem(pid):
    row = get_conn().execute("SELECT * FROM problems WHERE id=?", (pid,)).fetchone()
    if row is None:
        return None
    d = dict(row)
    d["payload"] = json.loads(d["payload"])
    return d


# ---------------- 判定 ----------------

def insert_judgment(problem_id, examinee, version, entries, refs_override, note):
    jid = uuid.uuid4().hex[:12]
    with _lock:
        get_conn().execute(
            """INSERT INTO judgments
               (id, problem_id, examinee, version, entries, refs_override, note, created_at)
               VALUES (?,?,?,?,?,?,?,?)""",
            (
                jid,
                problem_id,
                examinee,
                version,
                json.dumps(entries, ensure_ascii=False),
                json.dumps(refs_override, ensure_ascii=False)
                if refs_override is not None
                else None,
                note,
                now_iso(),
            ),
        )
        get_conn().commit()
    return jid


def _judgment_from_row(row):
    d = dict(row)
    d["entries"] = json.loads(d["entries"])
    d["refs_override"] = (
        json.loads(d["refs_override"]) if d["refs_override"] is not None else None
    )
    return d


def get_judgment(jid):
    row = get_conn().execute("SELECT * FROM judgments WHERE id=?", (jid,)).fetchone()
    return _judgment_from_row(row) if row else None


def list_judgments(problem_id, examinee):
    rows = get_conn().execute(
        "SELECT * FROM judgments WHERE problem_id=? AND examinee=? ORDER BY version DESC",
        (problem_id, examinee),
    ).fetchall()
    return [_judgment_from_row(r) for r in rows]


def latest_version(problem_id, examinee):
    row = get_conn().execute(
        "SELECT MAX(version) AS v FROM judgments WHERE problem_id=? AND examinee=?",
        (problem_id, examinee),
    ).fetchone()
    return row["v"] or 0


# ---------------- 成绩单 ----------------

def insert_report(judgment, result, detail):
    """发分：按一整份判定出单。单号 RPT-000001 形式，同事务生成。"""
    with _lock:
        cur = get_conn().execute(
            """INSERT INTO reports
               (report_no, judgment_id, problem_id, examinee, judgment_version,
                total_max, total_score, detail, created_at)
               VALUES (NULL,?,?,?,?,?,?,?,?)""",
            (
                judgment["id"],
                judgment["problem_id"],
                judgment["examinee"],
                judgment["version"],
                result["total_max"],
                result["total_score"],
                json.dumps(detail, ensure_ascii=False),
                now_iso(),
            ),
        )
        rid = cur.lastrowid
        report_no = f"RPT-{rid:06d}"
        get_conn().execute(
            "UPDATE reports SET report_no=? WHERE id=?", (report_no, rid)
        )
        get_conn().commit()
    return report_no


def _report_from_row(row):
    d = dict(row)
    d["detail"] = json.loads(d["detail"])
    return d


def get_report(report_no):
    row = get_conn().execute(
        "SELECT * FROM reports WHERE report_no=?", (report_no,)
    ).fetchone()
    return _report_from_row(row) if row else None


def list_reports(problem_id=None, examinee=None):
    sql = "SELECT * FROM reports WHERE 1=1"
    args = []
    if problem_id:
        sql += " AND problem_id=?"
        args.append(problem_id)
    if examinee:
        sql += " AND examinee=?"
        args.append(examinee)
    sql += " ORDER BY id"
    rows = get_conn().execute(sql, args).fetchall()
    return [_report_from_row(r) for r in rows]
