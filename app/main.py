"""计算题扣分复核服务。

流程：录题（满分/引用/扣分规则） -> 建判定（各步错误码） -> 改错误码/试算
-> 发布成绩单（按当时生效的一整份判定出单，旧单号永久可查）。
"""

from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import RedirectResponse

import compute
import db
from models import JudgmentCreate, ProblemCreate, ReviseIn, TrialIn


@asynccontextmanager
async def lifespan(app):
    db.init_db()
    yield


app = FastAPI(
    title="计算题扣分复核",
    version="1.0.0",
    description=(
        "沿步骤引用追同码错误：追得到则本步免扣并列出扣分出处（同一出处只列一次），"
        "追不到则本步扣分；每步最多扣满该步分值。判定版本化，成绩单出单后不可变。"
    ),
    lifespan=lifespan,
)


@app.get("/", include_in_schema=False)
def root():
    return RedirectResponse("/docs")


# ---------------- 题目 ----------------

@app.post("/problems", status_code=201, summary="录入题目（各步满分/引用/扣分规则）")
def create_problem(body: ProblemCreate):
    payload = {
        "steps": [s.model_dump() for s in body.steps],
        "refs": {str(k): v for k, v in body.refs.items()},
        "rules": body.rules,
    }
    err = compute.validate_problem(payload)
    if err:
        raise HTTPException(422, err)
    pid = db.insert_problem(body.name, payload)
    return {"id": pid, "name": body.name, **payload}


@app.get("/problems/{problem_id}", summary="查看题目")
def get_problem(problem_id: str):
    p = db.get_problem(problem_id)
    if not p:
        raise HTTPException(404, "题目不存在")
    return {"id": p["id"], "name": p["name"], "created_at": p["created_at"], **p["payload"]}


@app.post("/problems/{problem_id}/trial", summary="试算（不落库）")
def trial(problem_id: str, body: TrialIn):
    p = db.get_problem(problem_id)
    if not p:
        raise HTTPException(404, "题目不存在")
    err = compute.validate_entries(p["payload"], body.entries, body.refs_override)
    if err:
        raise HTTPException(422, err)
    return compute.compute(p["payload"], body.entries, body.refs_override)


# ---------------- 判定 ----------------

def _judgment_view(j, with_preview=True):
    # 版号已在启动时按实际入库顺序纠正（旧库重号重排、判定 id 不变），
    # 历史、详情、发单一律用库内纠正后的 version。
    out = {
        "id": j["id"],
        "problem_id": j["problem_id"],
        "examinee": j["examinee"],
        "version": j["version"],
        "entries": j["entries"],
        "refs_override": j["refs_override"],
        "note": j["note"],
        "created_at": j["created_at"],
    }
    if with_preview:
        p = db.get_problem(j["problem_id"])
        out["preview"] = compute.compute(p["payload"], j["entries"], j["refs_override"])
    return out


@app.post("/judgments", status_code=201, summary="建立判定 v1（录入各步错误码；首次只收一份）")
def create_judgment(body: JudgmentCreate):
    p = db.get_problem(body.problem_id)
    if not p:
        raise HTTPException(404, "题目不存在")
    err = compute.validate_entries(p["payload"], body.entries, body.refs_override)
    if err:
        raise HTTPException(422, err)
    jid = db.create_initial_judgment(
        body.problem_id, body.examinee, body.entries, body.refs_override, body.note
    )
    if jid is None:
        raise HTTPException(409, "该考生此题已有判定，请用 /judgments/{id}/revise 改判")
    return _judgment_view(db.get_judgment(jid))


@app.get("/judgments/{judgment_id}", summary="查看某版判定（含试算预览）")
def get_judgment(judgment_id: str):
    j = db.get_judgment(judgment_id)
    if not j:
        raise HTTPException(404, "判定不存在")
    return _judgment_view(j)


@app.get("/judgments", summary="列出某考生某题的判定版本（改判历史）")
def list_judgments(problem_id: str = Query(...), examinee: str = Query(...)):
    return [_judgment_view(j, with_preview=False) for j in db.list_judgments(problem_id, examinee)]


@app.post("/judgments/{judgment_id}/revise", status_code=201, summary="改判：改错误码，生成新版本")
def revise_judgment(judgment_id: str, body: ReviseIn):
    old = db.get_judgment(judgment_id)
    if not old:
        raise HTTPException(404, "判定不存在")
    p = db.get_problem(old["problem_id"])
    err = compute.validate_entries(p["payload"], body.entries, old["refs_override"])
    if err:
        raise HTTPException(422, err)
    # 版号在写事务内按当前最大号 +1，并发改判各得一个新号、按入库顺序接续。
    jid, _version = db.append_judgment(
        old["problem_id"],
        old["examinee"],
        body.entries,
        old["refs_override"],
        body.note,
    )
    return _judgment_view(db.get_judgment(jid))


@app.post("/judgments/{judgment_id}/trial", summary="按该版判定试算（不落库）")
def trial_judgment(judgment_id: str):
    j = db.get_judgment(judgment_id)
    if not j:
        raise HTTPException(404, "判定不存在")
    p = db.get_problem(j["problem_id"])
    return compute.compute(p["payload"], j["entries"], j["refs_override"])


@app.post("/judgments/{judgment_id}/publish", status_code=201, summary="发布成绩单（出单）")
def publish_judgment(judgment_id: str):
    j = db.get_judgment(judgment_id)
    if not j:
        raise HTTPException(404, "判定不存在")
    p = db.get_problem(j["problem_id"])
    result = compute.compute(p["payload"], j["entries"], j["refs_override"])
    detail = {
        "entries": j["entries"],
        "refs_effective": j["refs_override"]
        if j["refs_override"] is not None
        else p["payload"].get("refs", {}),
        "rules": p["payload"].get("rules", {}),
        **result,
    }
    # 发新单用纠正后的版号（= 判定库内按实际入库顺序的 version）。
    report_no = db.insert_report(j, j["version"], result, detail)
    return get_report(report_no)


# ---------------- 成绩单 ----------------

@app.get("/reports/{report_no}", summary="按单号查成绩单（旧单号仍查得到当时的分数和依据）")
def get_report(report_no: str):
    r = db.get_report(report_no)
    if not r:
        raise HTTPException(404, "成绩单不存在")
    # 旧单原样：发出时的版号、分数、扣分依据都在快照里，不回写；
    # 另列该判定纠正后的版号，方便按当前历史对号。
    corrected = db.corrected_report_versions([r])[0]
    return {
        "report_no": r["report_no"],
        "problem_id": r["problem_id"],
        "examinee": r["examinee"],
        "judgment_id": r["judgment_id"],
        # 发出时的版号（旧库旧单为当时原值）。
        "judgment_version": r["judgment_version"],
        # 对应判定纠正后的版号（新单两者相等）。
        "judgment_version_corrected": corrected,
        # 快照字段（当时的分数与逐步扣分依据等）原样展开。
        **r["detail"],
    }


@app.get("/reports", summary="列出成绩单（可按题目/考生过滤）")
def list_reports(problem_id: str = None, examinee: str = None):
    rows = db.list_reports(problem_id, examinee)
    corrected = db.corrected_report_versions(rows)
    return [
        {
            "report_no": r["report_no"],
            "problem_id": r["problem_id"],
            "examinee": r["examinee"],
            # 发出时的版号（旧库原值）。
            "judgment_version": r["judgment_version"],
            # 对应判定纠正后的版号。
            "judgment_version_corrected": c,
            "total_max": r["total_max"],
            "total_score": r["total_score"],
            "published_at": r["created_at"],
        }
        for r, c in zip(rows, corrected)
    ]


@app.get("/reports", summary="列出成绩单（可按题目/考生过滤）")
def list_reports(problem_id: str = None, examinee: str = None):
    rows = db.list_reports(problem_id, examinee)
    return [
        {
            "report_no": r["report_no"],
            "problem_id": r["problem_id"],
            "examinee": r["examinee"],
            "judgment_version": r["judgment_version"],
            "total_max": r["total_max"],
            "total_score": r["total_score"],
            "published_at": r["created_at"],
        }
        for r in rows
    ]


@app.get("/health", include_in_schema=False)
def health():
    return {"status": "ok"}
