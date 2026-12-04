#!/usr/bin/env python3
"""自测：引用汇合 / 扣分出处去重 / 每步封顶 / 改判重发 / 旧单号复查 / 实际引用覆盖。

用法：
    python3 scripts/selftest.py                    # 进程内 TestClient（默认，临时库）
    python3 scripts/selftest.py http://localhost:8000   # 打已启动的服务（如 docker compose）
"""

import os
import sys
import tempfile
from pathlib import Path

BASE_URL = sys.argv[1] if len(sys.argv) > 1 else None

if BASE_URL is None:
    # 进程内模式：先指定临时库再加载 app
    os.environ["DB_PATH"] = str(Path(tempfile.mkdtemp()) / "selftest.db")
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
    from fastapi.testclient import TestClient

    from main import app

    client = TestClient(app)
    client.__enter__()
else:
    import httpx

    client = httpx.Client(base_url=BASE_URL, timeout=10)

PASS = 0


def check(name, cond, extra=""):
    global PASS
    assert cond, f"FAILED: {name} {extra}"
    PASS += 1
    print(f"  PASS {name}")


def post(path, body=None, expect=201):
    r = client.post(path, json=body) if body is not None else client.post(path)
    assert r.status_code == expect, f"POST {path} -> {r.status_code}: {r.text}"
    return r.json()


def get(path, expect=200):
    r = client.get(path)
    assert r.status_code == expect, f"GET {path} -> {r.status_code}: {r.text}"
    return r.json()


def step(result, seq):
    return next(s for s in result["steps"] if s["seq"] == seq)


def item(result, seq, code):
    return next(i for i in step(result, seq)["items"] if i["code"] == code)


# ============ 场景 A：引用汇合 + 同一出处只列一次 ============
print("场景A：引用汇合（步骤4 经步骤2、3 两条路都追到步骤1 的 X）")
pa = post(
    "/problems",
    {
        "name": "A-汇合题",
        "steps": [
            {"seq": 1, "max_score": 4},
            {"seq": 2, "max_score": 3},
            {"seq": 3, "max_score": 3},
            {"seq": 4, "max_score": 5},
        ],
        "refs": {"2": [1], "3": [1], "4": [2, 3]},
        "rules": {"X": 2, "Y": 1},
    },
)
pid_a = pa["id"]
res = post(
    f"/problems/{pid_a}/trial",
    {"entries": {"1": ["X"], "2": ["X"], "3": ["X", "Y"], "4": ["X"]}},
    expect=200,
)
check("A 步骤1 X 被扣 2 分", item(res, 1, "X")["outcome"] == "deducted" and item(res, 1, "X")["points"] == 2)
check("A 步骤2 X 免扣、出处=[1]", item(res, 2, "X")["outcome"] == "exempt" and item(res, 2, "X")["sources"] == [1])
check("A 步骤3 X 免扣、出处=[1]", item(res, 3, "X")["sources"] == [1])
check("A 步骤3 Y 追不到上游同码、本步扣 1 分", item(res, 3, "Y")["outcome"] == "deducted" and item(res, 3, "Y")["points"] == 1)
check(
    "A 步骤4 X 免扣、汇合后出处只列一次 [1]",
    item(res, 4, "X")["outcome"] == "exempt" and item(res, 4, "X")["sources"] == [1],
    str(item(res, 4, "X")),
)
check("A 步骤得分 2/3/2/5", [step(res, s)["score"] for s in (1, 2, 3, 4)] == [2, 3, 2, 5])
check("A 总分 12/15", res["total_score"] == 12 and res["total_max"] == 15)

# ============ 场景 B：独立双出处 + 每步封顶 ============
print("场景B：两条独立支路各自起源 X（出处=[1,2]），步骤1 扣分封顶")
pb = post(
    "/problems",
    {
        "name": "B-双出处封顶题",
        "steps": [
            {"seq": 1, "max_score": 1},
            {"seq": 2, "max_score": 2},
            {"seq": 3, "max_score": 3},
        ],
        "refs": {"3": [1, 2]},
        "rules": {"X": 2, "Z": 2},
    },
)
pid_b = pb["id"]
res = post(f"/problems/{pid_b}/trial", {"entries": {"1": ["X"], "2": ["X"], "3": ["X", "Z"]}}, expect=200)
check("B 步骤1 原始扣 2 但封顶为满分 1", step(res, 1)["raw_deduction"] == 2 and step(res, 1)["deduction"] == 1 and step(res, 1)["score"] == 0)
check("B 步骤2 X 扣 2 分得 0", step(res, 2)["deduction"] == 2 and step(res, 2)["score"] == 0)
check("B 步骤3 X 免扣、两个独立出处都列出", item(res, 3, "X")["sources"] == [1, 2], str(item(res, 3, "X")))
check("B 步骤3 Z 扣 2 分得 1", item(res, 3, "Z")["outcome"] == "deducted" and step(res, 3)["score"] == 1)
check("B 总分 1/6", res["total_score"] == 1 and res["total_max"] == 6)

# ============ 场景 C：改判重发 + 改判期间照查已发成绩 + 旧单号不变 ============
print("场景C：建判定 v1 -> 发分 R1 -> 改判 v2（期间 R1 照查）-> 发分 R2 -> R1 仍是当时结果")
j1 = post("/judgments", {"problem_id": pid_a, "examinee": "S001", "entries": {"1": ["X"]}, "note": "初判"})
check("C v1 试算总分 13（仅步骤1 扣 2）", j1["preview"]["total_score"] == 13)
r1 = post(f"/judgments/{j1['id']}/publish")
check("C R1 总分 13、judgment_version=1", r1["total_score"] == 13 and r1["judgment_version"] == 1)
r1_no = r1["report_no"]

j2 = post(f"/judgments/{j1['id']}/revise", {"entries": {"1": ["X"], "3": ["Y"]}, "note": "补登步骤3的Y"})
check("C 改判生成 v2", j2["version"] == 2)
check("C v2 试算总分 12", j2["preview"]["total_score"] == 12)

during = get(f"/reports/{r1_no}")
check("C 改判期间 R1 照查、仍是 13", during["total_score"] == 13)
check("C 改判期间 R1 依据未变（仅步骤1 扣 X）", item(during, 1, "X")["outcome"] == "deducted" and step(during, 3)["deduction"] == 0)

r2 = post(f"/judgments/{j2['id']}/publish")
check("C R2 单号不同", r2["report_no"] != r1_no)
check("C R2 总分 12、judgment_version=2", r2["total_score"] == 12 and r2["judgment_version"] == 2)
check("C R2 步骤3 Y 扣 1", item(r2, 3, "Y")["outcome"] == "deducted" and step(r2, 3)["deduction"] == 1)

r1_again = get(f"/reports/{r1_no}")
check("C 旧单号 R1 仍查到当时的分数", r1_again["total_score"] == 13)
check("C 旧单号 R1 依据逐字未变", r1_again == r1)
check("C R1 快照含当时判定内容", r1_again["entries"] == {"1": ["X"]} and r1_again["rules"] == {"X": 2, "Y": 1})

versions = get(f"/judgments?problem_id={pid_a}&examinee=S001")
check("C 判定历史有 v1/v2 两版", [v["version"] for v in versions] == [2, 1])
reports = get(f"/reports?problem_id={pid_a}&examinee=S001")
check("C 该考生共两单 R1<R2", [r["report_no"] for r in reports] == [r1_no, r2["report_no"]])

# ============ 场景 D：实际引用覆盖（refs_override）============
print("场景D：学生实际引用与默认结构不同（refs_override 去掉 2->1）")
jd = post(
    "/judgments",
    {
        "problem_id": pid_a,
        "examinee": "S002",
        "entries": {"1": ["X"], "2": ["X"]},
        "refs_override": {},
        "note": "该生步骤2未引用步骤1",
    },
)
check("D 覆盖后步骤2 的 X 追不到上游、本步扣 2", item(jd["preview"], 2, "X")["outcome"] == "deducted" and jd["preview"]["total_score"] == 11)

# ============ 场景 E：入参校验 ============
print("场景E：校验")
r = client.post(f"/problems/{pid_a}/trial", json={"entries": {"1": ["NOPE"]}})
check("E 未知错误码 -> 422", r.status_code == 422)
r = client.post(f"/problems/{pid_a}/trial", json={"entries": {"99": ["X"]}})
check("E 未知步骤 -> 422", r.status_code == 422)
r = client.post("/problems", json={"name": "bad", "steps": [{"seq": 1, "max_score": 2}, {"seq": 2, "max_score": 2}], "refs": {"1": [2]}, "rules": {"X": 1}})
check("E 引用后续步骤 -> 422", r.status_code == 422)
r = client.post("/judgments", json={"problem_id": pid_a, "examinee": "S001", "entries": {}})
check("E 重复建判定 -> 409", r.status_code == 409)
r = client.get("/reports/RPT-999999")
check("E 不存在单号 -> 404", r.status_code == 404)

print(f"\n全部通过：{PASS} 项断言")
