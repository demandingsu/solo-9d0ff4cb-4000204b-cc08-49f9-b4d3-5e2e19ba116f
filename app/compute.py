"""扣分计算引擎（纯函数，不依赖 FastAPI / 数据库）。

规则：
- 每步带若干错误码；每种码在该题规则中对应一个扣分值。
- 沿本步的"实际引用"向前（可传递）能找到同码错误 -> 本步免扣这笔，
  并列出能追到的各个扣分出处（= 上游中真正被扣这笔的步骤，即同码且自身未被豁免的步骤），
  同一出处只列一次（引用汇合时多条路径追到同一出处只算一个）。
- 找不到上游同码错误 -> 在本步按码扣分。
- 每步合计扣分最多扣满该步分值（封顶）。
"""


def _to_int_map(d):
    return {int(k): v for k, v in (d or {}).items()}


def validate_problem(payload):
    """校验题目结构，返回错误信息字符串或 None。"""
    steps = payload.get("steps") or []
    if not steps:
        return "steps 不能为空"
    seqs = [s["seq"] for s in steps]
    if len(set(seqs)) != len(seqs):
        return "步骤序号 seq 重复"
    known = set(seqs)
    for s in steps:
        if float(s["max_score"]) < 0:
            return f"步骤 {s['seq']} 的满分不能为负"
    refs = _to_int_map(payload.get("refs"))
    for seq, ups in refs.items():
        if seq not in known:
            return f"引用关系中存在未知步骤 {seq}"
        if len(set(ups)) != len(ups):
            return f"步骤 {seq} 的引用列表有重复"
        for u in ups:
            if u not in known:
                return f"步骤 {seq} 引用了未知步骤 {u}"
            if u >= seq:
                return f"步骤 {seq} 只能引用前序步骤，不能引用 {u}"
    for code, pts in (payload.get("rules") or {}).items():
        if not code:
            return "错误码不能为空字符串"
        if float(pts) < 0:
            return f"错误码 {code} 的扣分值不能为负"
    return None


def validate_entries(problem, entries, refs_override=None):
    """校验一份判定（各步错误码 + 可选的引用覆盖），返回错误信息或 None。"""
    known = {s["seq"] for s in problem["steps"]}
    rules = problem.get("rules") or {}
    for seq, codes in (entries or {}).items():
        if int(seq) not in known:
            return f"判定中存在未知步骤 {seq}"
        for c in codes:
            if c not in rules:
                return f"未知错误码 {c!r}（未在该题扣分规则中登记）"
    if refs_override is not None:
        return validate_problem(
            {"steps": problem["steps"], "refs": refs_override, "rules": rules}
        )
    return None


def compute(problem, entries, refs_override=None):
    """按一份完整判定计算逐步扣分与总分。

    problem: {"steps": [{"seq","max_score"}], "refs": {seq: [上游seq]}, "rules": {码: 扣分值}}
    entries: {seq: [错误码]}
    refs_override: 可选，覆盖题目默认引用关系（学生"实际引用"与标准结构不同时用）。
    """
    steps = sorted(problem["steps"], key=lambda s: s["seq"])
    raw_refs = refs_override if refs_override is not None else problem.get("refs")
    refs = {int(k): set(int(u) for u in v) for k, v in _to_int_map(raw_refs).items()}
    rules = {c: float(p) for c, p in (problem.get("rules") or {}).items()}
    codes = {int(k): set(v) for k, v in _to_int_map(entries).items()}

    upstream_cache = {}

    def upstream(seq):
        """seq 沿引用可传递到达的全部上游步骤（不含自身）。"""
        if seq not in upstream_cache:
            seen = set()
            stack = list(refs.get(seq, ()))
            while stack:
                x = stack.pop()
                if x in seen:
                    continue
                seen.add(x)
                stack.extend(refs.get(x, ()))
            upstream_cache[seq] = seen
        return upstream_cache[seq]

    upcodes_cache = {}

    def upstream_codes(seq):
        if seq not in upcodes_cache:
            uc = set()
            for t in upstream(seq):
                uc |= codes.get(t, set())
            upcodes_cache[seq] = uc
        return upcodes_cache[seq]

    out_steps = []
    total = total_max = 0.0
    for st in steps:
        seq = st["seq"]
        mx = float(st["max_score"])
        items = []
        raw = 0.0
        for c in sorted(codes.get(seq, set())):
            pts = rules[c]
            if c in upstream_codes(seq):
                # 免扣；扣分出处 = 上游中同码且自身未被豁免的步骤（去重）
                srcs = sorted(
                    t
                    for t in upstream(seq)
                    if c in codes.get(t, set()) and c not in upstream_codes(t)
                )
                items.append(
                    {
                        "code": c,
                        "outcome": "exempt",
                        "points": 0.0,
                        "rule_points": pts,
                        "sources": srcs,
                    }
                )
            else:
                raw += pts
                items.append(
                    {
                        "code": c,
                        "outcome": "deducted",
                        "points": pts,
                        "rule_points": pts,
                        "sources": [],
                    }
                )
        ded = min(raw, mx)  # 每步最多扣满该步分值
        score = mx - ded
        total += score
        total_max += mx
        out_steps.append(
            {
                "seq": seq,
                "max_score": mx,
                "items": items,
                "raw_deduction": round(raw, 6),
                "deduction": round(ded, 6),
                "score": round(score, 6),
            }
        )
    return {
        "total_max": round(total_max, 6),
        "total_score": round(total, 6),
        "steps": out_steps,
    }
