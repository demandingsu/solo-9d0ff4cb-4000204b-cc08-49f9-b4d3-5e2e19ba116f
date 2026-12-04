# 计算题扣分复核服务

学生带着前一步算错的数继续做题时，同一处错误只在上游扣一次。本服务用 FastAPI + SQLite
实现扣分复核：录题、建判定、改错误码、试算、发布成绩单；成绩单出单后不可变，旧单号永久可查。

## 启动

```bash
docker compose up --build
# 打开 http://localhost:8000/docs 即可试算和发分
```

本地无 Docker 时：

```bash
pip install -r requirements.txt
cd app && uvicorn main:app --port 8000
```

SQLite 库文件默认在 `./data/review.db`（compose 已挂载该目录），可用环境变量 `DB_PATH` 改。

## 扣分规则（app/compute.py）

- 一道题录入：各步满分 `steps`、默认引用关系 `refs`（步骤 → 实际引用的前序步骤）、
  扣分规则 `rules`（错误码 → 扣分值）。引用只能指向前序步骤，天然无环。
- 一份判定录入：考生标识 + 各步错误码 `entries`；可选 `refs_override` 覆盖默认引用
  （学生实际引用与标准结构不同的时候用）。
- 逐步判定每个错误码：
  - 沿引用（可传递）**找不到**上游同码错误 → 在本步按码扣分；
  - **找得到** → 本步免扣这笔，并列出能追到的各个**扣分出处**——即上游中同码且自身
    未被豁免的步骤（这笔分真正被扣的地方）。引用汇合时多条路径追到同一出处只列一次；
    两条独立支路各自起源同码错误时，两个出处都列出。
- 每步合计扣分封顶该步满分；总分 = Σ(步骤满分 − 步骤扣分)。

## 接口（/docs 可全部试算、发分）

| 方法/路径 | 说明 |
| --- | --- |
| `POST /problems` | 录题（满分/引用/扣分规则） |
| `GET /problems/{id}` | 看题 |
| `POST /problems/{id}/trial` | 试算，不落库 |
| `POST /judgments` | 建判定 v1（录各步错误码） |
| `POST /judgments/{id}/revise` | 改判：改错误码，生成新版本（引用沿用 v1） |
| `GET /judgments?problem_id=&examinee=` | 改判历史（各版本） |
| `POST /judgments/{id}/trial` | 按该版判定试算 |
| `POST /judgments/{id}/publish` | 发分出单：按当时生效的一整份判定快照 |
| `GET /reports/{report_no}` | 凭单号查成绩（含逐步扣分依据，旧单号照查） |
| `GET /reports?problem_id=&examinee=` | 成绩单列表 |

判定按 `(题目, 考生)` 版本化，改判只新增版本不改旧版；发分把该版判定的 entries、
生效引用、扣分规则和计算结果整体快照进 `reports.detail`，之后改判、再发分都不影响旧单。

## 数据模型（SQLite）

- `problems(id, name, payload JSON, created_at)` — 题目结构。
- `judgments(id, problem_id, examinee, version, entries JSON, refs_override JSON?, note, created_at)` — 版本化判定。
- `reports(id, report_no UNIQUE, judgment_id, problem_id, examinee, judgment_version, total_max, total_score, detail JSON, created_at)` — 不可变成绩单，单号 `RPT-000001` 递增。

## 实测结果

`python3 scripts/selftest.py`（进程内 TestClient）与
`python3 scripts/selftest.py http://127.0.0.1:8619`（打 uvicorn 实起服务）均 **32 项断言全过**：

- **场景A 引用汇合**：步骤4 引用步骤2、3，二者又引用步骤1；1/2/3 步都有错码 X、
  步骤3 另有 Y。结果：步骤1 扣 X=2；步骤2、3 的 X 免扣、出处=[1]；步骤3 的 Y 本步扣 1；
  步骤4 的 X 免扣且两条路径汇合后出处只列一次 `[1]`。逐步得分 2/3/2/5，总分 12/15。
- **场景B 独立双出处 + 封顶**：步骤1（满分1）、步骤2 各自独立带 X（扣2），步骤3 引用
  1、2 带 X、Z。结果：步骤1 原始扣 2 封顶为 1；步骤3 的 X 免扣、出处=[1,2]；总分 1/6。
- **场景C 改判重发**：v1(entries={1:[X]}) 发分 RPT-000001=13；改判 v2 补登步骤3 的 Y，
  试算 12；**改判期间 GET RPT-000001 仍是 13 且依据未变**；v2 发分 RPT-000002=12；
  之后旧单号 RPT-000001 响应与发布时逐字一致，快照内含当时判定 entries/rules；
  判定历史返回 v1/v2 两版，考生共两单。
- **场景D 实际引用覆盖**：`refs_override={}` 后步骤2 的 X 追不到上游，本步扣 2。
- **场景E 校验**：未知错误码/未知步骤/引用后续步骤 → 422；重复建判定 → 409；
  不存在单号 → 404。

实起 uvicorn 后另核对了 `/docs` 返回 200、`/health` 正常，SQLite 中
`reports` 表落库 `('RPT-000001', v1, 13.0)`、`('RPT-000002', v2, 12.0)`。

## 交付前核对

- `git status` 仅新增：`app/`（compute/db/models/main）、`scripts/selftest.py`、
  `Dockerfile`、`docker-compose.yml`、`requirements.txt`、`.gitignore`、`.dockerignore`、
  `README.md`；未改动任何已有文件；未提交（留待确认）。
- 自测产生的 `__pycache__`、临时库均已清理/在 `/tmp`，仓库内无杂物。

## 未完成项 / 说明

- 本环境无 Docker，`docker compose up` 未实际跑过；Dockerfile/compose 为标准写法，
  本地已用同一入口（`uvicorn main:app`）实测通过，建议有 Docker 的机器上再验一次。
- 无鉴权：复核员身份、操作审计未做，公网部署需自行加网关/认证。
- 题目录入后不可改（改动会影响已发成绩的语义）；如需改题请新建题目。
- 改判只能改错误码，引用覆盖沿首次判定；若要改"实际引用"，目前需换考生标识重建判定。
- 单库单连接 + 写锁，适合单实例；高并发/多实例需换外部数据库。
- 列表接口未分页。
