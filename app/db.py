"""SQLite 数据层：题目、判定（版本化）、成绩单（不可变快照）。

版号规则：
- 同一 (problem_id, examinee) 下，版号按**实际入库顺序**（rowid）从 1 连续递增；
- 首次建判定与改判都在写事务（BEGIN IMMEDIATE）内取号，并发改判各得一个新号；
- `(problem_id, examinee, version)` 上有唯一索引兜底；
- 旧库在启动时按入库顺序重排一次（判定 id 不变），随后建唯一索引；整个过程
  在一个事务内完成，任一步失败则版号与索引一起回滚，不会留下改了一半的编号。
"""

import json
import os
import sqlite3
import threading
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

DEFAULT_DB = Path(__file__).resolve().parent.parent / "data" / "review.db"
DB_PATH = os.environ.get("DB_PATH", str(DEFAULT_DB))

_lock = threading.Lock()
_conn = None

# 唯一索引不在 SCHEMA 里：旧库可能已有重号，必须先纠正版号再建索引。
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
    version       INTEGER NOT NULL,     -- 同一 (problem_id, examinee) 下按入库顺序递增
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
    judgment_version INTEGER NOT NULL,  -- 发出时的版号，此后永不回写
    total_max        REAL NOT NULL,
    total_score      REAL NOT NULL,
    detail           TEXT NOT NULL,     -- JSON 快照：判定内容 + 逐步扣分依据
    created_at       TEXT NOT NULL
);
"""

UNIQUE_INDEX = "uq_judgments_problem_examinee_version"


def now_iso():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def get_conn():
    global _conn
    if _conn is None:
        path = Path(DB_PATH)
        path.parent.mkdir(parents=True, exist_ok=True)
        _conn = sqlite3.connect(
            str(path),
            check_same_thread=False,
            isolation_level=None,  # 显式事务，DDL 也能随数据一起回滚
            timeout=30,
        )
        _conn.row_factory = sqlite3.Row
        _conn.execute("PRAGMA foreign_keys = ON")
    return _conn


@contextmanager
def _tx(conn=None):
    """BEGIN IMMEDIATE 显式事务；异常时整体回滚，不留半截改动。"""
    conn = conn or get_conn()
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
        conn.execute("COMMIT")
    except BaseException:
        try:
            conn.execute("ROLLBACK")
        except sqlite3.Error:
            pass
        raise


def _index_columns(conn, name):
    quoted = "'" + name.replace("'", "''") + "'"
    return [r[2] for r in conn.execute(f"PRAGMA index_info({quoted})")]


def _unique_version_indexes(conn):
    """返回 (problem_id, examinee, version) 上的全部唯一索引名。"""
    names = []
    for row in conn.execute("PRAGMA index_list('judgments')").fetchall():
        if row[2] and _index_columns(conn, row[1]) == [
            "problem_id",
            "examinee",
            "version",
        ]:
            names.append(row[1])
    return names


def _migrate_versions(conn):
    """旧库版号纠正：按 rowid（实际入库顺序）分组重排为 1..N，再建唯一索引。

    整套操作在一个写事务里（先删旧唯一索引、再重排、最后建新索引）；任何一步失败
    都整体回滚，旧库保持原样，重试可继续，不会出现"改了一半"的版号。
    """
    with _tx(conn) as c:
        rows = c.execute(
            "SELECT id, problem_id, examinee, version FROM judgments ORDER BY rowid"
        ).fetchall()
        groups = {}
        for r in rows:
            groups.setdefault((r["problem_id"], r["examinee"]), []).append(r)

        needs_fix = any(
            row["version"] != i
            for g in groups.values()
            for i, row in enumerate(g, 1)
        )
        if not needs_fix:
            if not _unique_version_indexes(c):
                c.execute(
                    f"CREATE UNIQUE INDEX {UNIQUE_INDEX} "
                    "ON judgments(problem_id, examinee, version)"
                )
            return

        # 先去掉同列唯一索引，避免重排过程中中间态撞上旧号。
        for name in _unique_version_indexes(c):
            quoted = name.replace('"', '""')
            c.execute(f'DROP INDEX "{quoted}"')
        for g in groups.values():
            for i, row in enumerate(g, 1):
                if row["version"] != i:
                    c.execute(
                        "UPDATE judgments SET version=? WHERE id=?",
                        (i, row["id"]),
                    )
        # 重排后（临时态）建唯一索引；若失败，DROP + UPDATE + CREATE 一并回滚。
        c.execute(
            f"CREATE UNIQUE INDEX {UNIQUE_INDEX} "
            "ON judgments(problem_id, examinee, version)"
        )


def init_db():
    with _lock:
        conn = get_conn()
        conn.executescript(SCHEMA)
        _migrate_versions(conn)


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
    with _lock, _tx() as c:
        c.execute(
            "INSERT INTO problems(id, name, payload, created_at) VALUES (?,?,?,?)",
            (pid, name, json.dumps(payload, ensure_ascii=False), now_iso()),
        )
    return pid


def get_problem(pid):
    with _lock:
        row = get_conn().execute("SELECT * FROM problems WHERE id=?", (pid,)).fetchone()
    if row is None:
        return None
    d = dict(row)
    d["payload"] = json.loads(d["payload"])
    return d


# ---------------- 判定 ----------------

def _insert_judgment_row(c, problem_id, examinee, version, entries, refs_override, note):
    jid = uuid.uuid4().hex[:12]
    c.execute(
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
    return jid


def create_initial_judgment(problem_id, examinee, entries, refs_override, note):
    """首次建判定：同事务内确认不存在并写入 v1，重复建只收一份。

    返回判定 id；该 (题目, 考生) 已有判定时返回 None。
    """
    with _lock, _tx() as c:
        exists = c.execute(
            "SELECT 1 FROM judgments WHERE problem_id=? AND examinee=? LIMIT 1",
            (problem_id, examinee),
        ).fetchone()
        if exists:
            return None
        return _insert_judgment_row(
            c, problem_id, examinee, 1, entries, refs_override, note
        )


def append_judgment(problem_id, examinee, entries, refs_override, note):
    """改判：写事务内按当前最大版号 +1 取号，按入库顺序接续。"""
    with _lock, _tx() as c:
        row = c.execute(
            "SELECT COALESCE(MAX(version), 0) AS v FROM judgments "
            "WHERE problem_id=? AND examinee=?",
            (problem_id, examinee),
        ).fetchone()
        version = int(row["v"]) + 1
        jid = _insert_judgment_row(
            c, problem_id, examinee, version, entries, refs_override, note
        )
    return jid, version


def _judgment_from_row(row):
    d = dict(row)
    d["entries"] = json.loads(d["entries"])
    d["refs_override"] = (
        json.loads(d["refs_override"]) if d["refs_override"] is not None else None
    )
    return d


def get_judgment(jid):
    with _lock:
        row = get_conn().execute("SELECT * FROM judgments WHERE id=?", (jid,)).fetchone()
    return _judgment_from_row(row) if row else None


def list_judgments(problem_id, examinee):
    with _lock:
        rows = get_conn().execute(
            "SELECT * FROM judgments WHERE problem_id=? AND examinee=? "
            "ORDER BY version DESC",
            (problem_id, examinee),
        ).fetchall()
    return [_judgment_from_row(r) for r in rows]


def latest_version(problem_id, examinee):
    with _lock:
        row = get_conn().execute(
            "SELECT MAX(version) AS v FROM judgments WHERE problem_id=? AND examinee=?",
            (problem_id, examinee),
        ).fetchone()
    return row["v"] or 0


# ---------------- 成绩单 ----------------

def insert_report(judgment, version, result, detail):
    """发分：按一整份判定出单。单号 RPT-000001 形式，同事务生成。

    `version` 是发出时的版号（新单用纠正后的版号），落库后永不回写。
    """
    with _lock, _tx() as c:
        cur = c.execute(
            """INSERT INTO reports
               (report_no, judgment_id, problem_id, examinee, judgment_version,
                total_max, total_score, detail, created_at)
               VALUES (NULL,?,?,?,?,?,?,?,?)""",
            (
                judgment["id"],
                judgment["problem_id"],
                judgment["examinee"],
                version,
                result["total_max"],
                result["total_score"],
                json.dumps(detail, ensure_ascii=False),
                now_iso(),
            ),
        )
        rid = cur.lastrowid
        report_no = f"RPT-{rid:06d}"
        c.execute("UPDATE reports SET report_no=? WHERE id=?", (report_no, rid))
    return report_no


def _report_from_row(row):
    d = dict(row)
    d["detail"] = json.loads(d["detail"])
    return d


def get_report(report_no):
    with _lock:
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
    with _lock:
        rows = get_conn().execute(sql, args).fetchall()
    return [_report_from_row(r) for r in rows]


def corrected_report_versions(reports):
    """每张成绩单对应判定在纠正后的版号（读判定当前 version，不为旧单回写）。

    旧库启动迁移后，判定 version 已按实际入库顺序纠正；即使旧单当时记的是
    重复版号，这里也能给出该判定纠正后的准确版号。
    """
    with _lock:
        cached = {}
        out = []
        for r in reports:
            jid = r["judgment_id"]
            if jid not in cached:
                row = get_conn().execute(
                    "SELECT version FROM judgments WHERE id=?", (jid,)
                ).fetchone()
                if row is not None:
                    cached[jid] = row["version"]
                else:
                    # 判定行缺失（理论上被外键阻断）时退回旧单快照字段。
                    cached[jid] = r["detail"].get("judgment_version_corrected")
            out.append(cached[jid])
    return out
