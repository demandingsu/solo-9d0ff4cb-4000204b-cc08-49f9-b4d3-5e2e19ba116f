"""版号一致性与旧库修复自测（独立于 scripts/selftest.py）。

覆盖：
1. 旧库重号：手工造一个版号重复/错序的库，启动迁移后按入库顺序重排 1..N，判定 id 不变；
2. 旧单保留：老库发出的成绩单保留发出时版号/分数/依据，详情另列纠正后的版号；
3. 迁移失败：中途出错时版号与索引整体回滚，不留半改；
4. 首次建判定只收一份；并发改判各得一个新号、按入库顺序接续；
5. 查判定历史 / 发新单都用纠正后的版号。

用法：python3 scripts/selftest_versions.py
"""

import json
import os
import sqlite3
import sys
import tempfile
import threading
from pathlib import Path

TMP = Path(tempfile.mkdtemp(prefix="version-selftest-"))
os.environ["DB_PATH"] = str(TMP / "review.db")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))

import db  # noqa: E402

PASS = 0


def check(name, cond, extra=""):
    global PASS
    assert cond, f"FAILED: {name} {extra}"
    PASS += 1
    print(f"  PASS {name}")


def make_legacy_db(path, judgments, reports=None):
    """造一个"旧库"：没有唯一索引，版号按传入值原样写入（可重复/错序）。"""
    conn = sqlite3.connect(str(path))
    conn.executescript(
        """
        CREATE TABLE problems (id TEXT PRIMARY KEY, name TEXT NOT NULL,
            payload TEXT NOT NULL, created_at TEXT NOT NULL);
        CREATE TABLE judgments (id TEXT PRIMARY KEY, problem_id TEXT NOT NULL,
            examinee TEXT NOT NULL, version INTEGER NOT NULL, entries TEXT NOT NULL,
            refs_override TEXT, note TEXT, created_at TEXT NOT NULL);
        CREATE INDEX idx_judgments_pe ON judgments(problem_id, examinee);
        CREATE TABLE reports (id INTEGER PRIMARY KEY AUTOINCREMENT,
            report_no TEXT UNIQUE, judgment_id TEXT NOT NULL, problem_id TEXT NOT NULL,
            examinee TEXT NOT NULL, judgment_version INTEGER NOT NULL,
            total_max REAL NOT NULL, total_score REAL NOT NULL,
            detail TEXT NOT NULL, created_at TEXT NOT NULL);
        """
    )
    conn.execute(
        "INSERT INTO problems VALUES (?,?,?,?)",
        ("p1", "旧题", json.dumps({"steps": [{"seq": 1, "max_score": 4}],
                                    "refs": {}, "rules": {"X": 2}}), "2024-01-01"),
    )
    for jid, ver, entries in judgments:
        conn.execute(
            "INSERT INTO judgments VALUES (?,?,?,?,?,?,?,?)",
            (jid, "p1", "S1", ver, json.dumps(entries), None, "old", "2024-01-01"),
        )
    for no, jid, ver, score, detail in reports or []:
        conn.execute(
            "INSERT INTO reports (report_no, judgment_id, problem_id, examinee,"
            " judgment_version, total_max, total_score, detail, created_at)"
            " VALUES (?,?,?,?,?,?,?,?,?)",
            (no, jid, "p1", "S1", ver, 4.0, score, json.dumps(detail), "2024-01-02"),
        )
    conn.commit()
    conn.close()


def open_rows():
    conn = sqlite3.connect(os.environ["DB_PATH"])
    conn.row_factory = sqlite3.Row
    j = [dict(r) for r in conn.execute("SELECT * FROM judgments ORDER BY rowid")]
    r = [dict(x) for x in conn.execute("SELECT * FROM reports ORDER BY id")]
    conn.close()
    return j, r


# ============ 1. 旧库重号 -> 按入库顺序连续编号，id 不变 ============
print("场景1：旧库重号（S1 版号为 2,1,2），启动时纠正")
legacy = TMP / "legacy.db"
make_legacy_db(
    legacy,
    [("j_a", 2, {"1": ["X"]}), ("j_b", 1, {"1": ["X"]}), ("j_c", 2, {"1": ["X"]})],
    [("RPT-000001", "j_a", 2, 4.0, {"entries": {"1": ["X"]}, "total_score": 4}),
     ("RPT-000002", "j_c", 2, 4.0, {"entries": {"1": ["X"]}, "total_score": 4})],
)
db.DB_PATH = os.environ["DB_PATH"] = str(legacy)
db.reset_for_tests()
db.init_db()
rows, _ = open_rows()
check("1 判定 id 全部保留", sorted(r["id"] for r in rows) == ["j_a", "j_b", "j_c"])
check("1 版号按入库顺序 1,2,3", [r["version"] for r in rows] == [1, 2, 3])
check("1 纠正后版号与 id 一一对应", [(r["id"], r["version"]) for r in rows] ==
      [("j_a", 1), ("j_b", 2), ("j_c", 3)])
hist = db.list_judgments("p1", "S1")
check("1 判定历史按纠正后版号倒序", [x["version"] for x in hist] == [3, 2, 1])
check("1 唯一索引已建", bool(db._unique_version_indexes(db.get_conn())))

# ============ 2. 旧成绩单保留发出时版号/分数/依据，详情另列纠正后版号 ============
print("场景2：旧成绩单照查，发出时内容不变")
rpt1 = db.get_report("RPT-000001")
check("2 旧单 j_a 发出时版号仍存 2", rpt1["judgment_version"] == 2)
check("2 旧单快照分数未变", rpt1["detail"]["total_score"] == 4)
check("2 旧单快照 entries 未变", rpt1["detail"]["entries"] == {"1": ["X"]})
check("2 旧单纠正后版号=1（按入库顺序）", db.corrected_report_versions([rpt1]) == [1])
rpt2 = db.get_report("RPT-000002")
check("2 另一张旧单纠正后版号=3", db.corrected_report_versions([rpt2]) == [3])

# 旧库上继续改判：接着纠正后的最大号（3）走。
db.insert_problem("x", {"steps": [{"seq": 1, "max_score": 1}], "refs": {}, "rules": {}})
jid, ver = db.append_judgment("p1", "S1", {"1": ["X"]}, None, "旧库后改判")
check("2 旧库改判接续纠正后版号=4", ver == 4)
check("2 新判定 id 可查、纠正版号=4", db.get_judgment(jid)["version"] == 4)

# ============ 3. 迁移失败 -> 整体回滚，不留半改 ============
print("场景3：迁移中途失败，版号与索引整体回滚")
failed = TMP / "failed.db"
make_legacy_db(
    failed,
    [("k_a", 1, {}), ("k_b", 1, {}), ("k_c", 1, {}), ("k_d", 1, {})],
)
db.DB_PATH = os.environ["DB_PATH"] = str(failed)
db.reset_for_tests()

# 用一个会中途抛错的连接子类模拟失败：前两条版号已在事务内改过，
# 第 3 条抛错，验证整体回滚（与 db._tx 的真实事务路径一致）。
class FlakyConn(sqlite3.Connection):
    calls = 0

    def execute(self, sql, *args, **kwargs):
        if sql.lstrip().upper().startswith("UPDATE JUDGMENTS SET VERSION"):
            type(self).calls += 1
            if type(self).calls == 3:
                raise RuntimeError("simulated failure")
        return super().execute(sql, *args, **kwargs)


real_connect = sqlite3.connect
real_get_conn = db.get_conn


def flaky_get_conn():
    if db._conn is None:
        c = real_connect(
            db.DB_PATH,
            check_same_thread=False,
            isolation_level=None,
            timeout=30,
            factory=FlakyConn,
        )
        c.row_factory = sqlite3.Row
        c.execute("PRAGMA foreign_keys = ON")
        db._conn = c
    return db._conn


db.get_conn = flaky_get_conn
try:
    try:
        db.init_db()
    except RuntimeError as e:
        check("3 迁移抛错被捕获", str(e) == "simulated failure")
finally:
    db.reset_for_tests()
    db.get_conn = real_get_conn

rows, _ = open_rows()
check("3 失败后版号原样（仍全是 1）", [r["version"] for r in rows] == [1, 1, 1, 1])
check("3 失败后未建唯一索引", not db._unique_version_indexes(real_get_conn()))
db.init_db()
check("3 重试后一次性纠正 1,2,3,4", [r["version"] for r in open_rows()[0]] == [1, 2, 3, 4])

# 索引存在后，外部再塞重号会被数据库拒绝（证明兜底索引生效）。
try:
    conn = sqlite3.connect(str(failed))
    conn.execute(
        "INSERT INTO judgments VALUES ('dup','p1','S1',3,'{}',NULL,NULL,'x')"
    )
    conn.commit()
    check("3 重复版号入库被拒", False)
except sqlite3.IntegrityError:
    check("3 重复版号入库被拒", True)
finally:
    conn.close()

# ============ 4/5. 应用层：首次只收一份、并发改判各得新号、历史与发单用纠正版号 ============
print("场景4：首次建判定只收一份；并发改判按入库顺序接续")
fresh = TMP / "fresh.db"
db.DB_PATH = os.environ["DB_PATH"] = str(fresh)
db.reset_for_tests()
db.init_db()

from fastapi.testclient import TestClient  # noqa: E402

from main import app  # noqa: E402

client = TestClient(app)
client.__enter__()

p = client.post(
    "/problems",
    json={"name": "并发题", "steps": [{"seq": 1, "max_score": 4}],
          "refs": {}, "rules": {"X": 2, "Y": 1}},
).json()
pid = p["id"]

# 首次建判定：并发 8 个请求，只能成功 1 个。
results = []


def create_once():
    r = client.post("/judgments", json={"problem_id": pid, "examinee": "S9", "entries": {}})
    results.append(r.status_code)


threads = [threading.Thread(target=create_once) for _ in range(8)]
[t.start() for t in threads]
[t.join() for t in threads]
check("4 并发首次建判定只成功一份", results.count(201) == 1 and results.count(409) == 7,
      str(sorted(results)))
base = client.get(f"/judgments?problem_id={pid}&examinee=S9").json()
check("4 首次判定版号=1", len(base) == 1 and base[0]["version"] == 1)

# 并发改判：8 条各自得 2..9，不重号。
rev_results = []


def revise_once(i):
    r = client.post(f"/judgments/{base[0]['id']}/revise",
                    json={"entries": {"1": ["X"]}, "note": f"并发{i}"})
    rev_results.append(r.json()["version"])


threads = [threading.Thread(target=revise_once, args=(i,)) for i in range(8)]
[t.start() for t in threads]
[t.join() for t in threads]
check("4 并发改判 8 个版号互不相同且连续 2..9",
      sorted(rev_results) == list(range(2, 10)), str(sorted(rev_results)))

hist = client.get(f"/judgments?problem_id={pid}&examinee=S9").json()
check("4 判定历史共 9 版、版号 9..1 连续",
      [v["version"] for v in hist] == list(range(9, 0, -1)))
check("4 历史无重号", len({v["id"] for v in hist}) == 9)

# 发新单用纠正后的版号。
jv9 = next(v for v in hist if v["version"] == 9)
r = client.post(f"/judgments/{jv9['id']}/publish").json()
check("5 新单版号=9", r["judgment_version"] == 9)
check("5 新单详情纠正版号=9", r["judgment_version_corrected"] == 9)
check("5 新单分数沿用该版判定", r["total_score"] == 2)  # 4 分题唯一一步错 X 扣 2

# 已有旧库修复后，再用应用层查旧单：发出时 2，纠正后 1。
db.DB_PATH = os.environ["DB_PATH"] = str(legacy)
db.reset_for_tests()
db.init_db()
client2 = TestClient(app)
client2.__enter__()
r = client2.get("/reports/RPT-000001").json()
check("5 旧单查询保留发出时版号=2、分数=4、依据未变",
      r["judgment_version"] == 2 and r["total_score"] == 4
      and r["entries"] == {"1": ["X"]})
check("5 旧单详情另列纠正后版号=1", r["judgment_version_corrected"] == 1)
r = client2.get("/reports/RPT-000002").json()
check("5 旧单 2 纠正后版号=3", r["judgment_version_corrected"] == 3)
lr = client2.get("/reports?problem_id=p1&examinee=S1").json()
check("5 成绩单列表同时给发出时与纠正后版号",
      [(x["report_no"], x["judgment_version"], x["judgment_version_corrected"]) for x in lr]
      == [("RPT-000001", 2, 1), ("RPT-000002", 2, 3)])

print(f"\n全部通过：{PASS} 项断言（临时库：{TMP}）")
