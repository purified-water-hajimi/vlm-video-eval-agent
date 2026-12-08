"""Deterministic score aggregation for case-specific video criteria."""

from .cases import RUBRIC

VERDICTS = ("pass", "partial", "fail", "review")
VALUES = {"pass": 2, "partial": 1, "fail": 0}
LABELS = {"pass": "通过", "partial": "部分通过", "fail": "失败", "review": "待复审"}


def rules_for(case, dimension):
    return [rule for rule in case.get("criteria", ()) if rule["dimension"] == dimension]


def span_schema():
    return {
        "type": "object",
        "properties": {"start_s": {"type": "number"}, "end_s": {"type": "number"},
                       "observation": {"type": "string"}},
        "required": ["start_s", "end_s", "observation"],
    }


def schema_for(dimension, rules):
    fields = {
        "verdict": {"type": "string", "enum": list(VERDICTS)},
        "reason": {"type": "string"},
        "tag": {"type": ["string", "null"], "enum": [*RUBRIC[dimension][2], "other", None]},
        "evidence": {"type": "array", "maxItems": 2, "items": span_schema()},
    }
    decision = {"type": "object", "properties": fields, "required": list(fields)}
    items = {rule["id"]: decision for rule in rules}
    return {"type": "object", "properties": items, "required": list(items)}


def validate_evidence(evidence, duration, *, limit):
    if not isinstance(evidence, list) or len(evidence) > limit:
        raise ValueError("证据列表无效")
    # The call text rounds duration to milliseconds. Accept that endpoint when rounded up.
    upper = round(duration, 3)
    for span in evidence:
        if not isinstance(span, dict) or set(span) != {"start_s", "end_s", "observation"}:
            raise ValueError("证据须包含起止秒数和观察")
        start, end = span["start_s"], span["end_s"]
        if (type(start) not in (int, float) or type(end) not in (int, float)
                or not 0 <= start <= end <= max(upper, duration)):
            raise ValueError("证据时间超出视频区间")
        if not isinstance(span["observation"], str) or not span["observation"].strip():
            raise ValueError("证据须有具体观察")


def score_rules(dimension, rules, answers, duration):
    if not isinstance(answers, dict) or set(answers) != {rule["id"] for rule in rules}:
        raise ValueError(f"{dimension}：必须逐条返回所有判据")
    checks = []
    for rule in rules:
        item = answers[rule["id"]]
        if not isinstance(item, dict) or set(item) != {"verdict", "reason", "tag", "evidence"}:
            raise ValueError(f"{rule['id']}：判据结果字段无效")
        verdict, reason, tag, evidence = (item[key] for key in (
            "verdict", "reason", "tag", "evidence"))
        if verdict not in VERDICTS or not isinstance(reason, str) or not reason.strip():
            raise ValueError(f"{rule['id']}：判定或依据无效")
        validate_evidence(evidence, duration, limit=2)
        if verdict == "review":
            valid = tag is None and not evidence
        elif verdict in ("fail", "partial"):
            valid = bool(evidence) and tag in (*RUBRIC[dimension][2], "other")
        else:
            valid = bool(evidence) and tag is None
        if not valid:
            raise ValueError(f"{rule['id']}：判定须提供适用的时间证据和缺陷标签")
        checks.append({**rule, **item})

    critical_failure = any(c["critical"] and c["verdict"] == "fail" for c in checks)
    coverage = sum(c["weight"] for c in checks if c["verdict"] != "review")
    reviews = [c for c in checks if c["verdict"] == "review"]
    if reviews:
        reasons = "；".join(f"{c['id']}：{c['reason']}" for c in reviews)
        return {"status": "review", "score": None, "reason": reasons, "tags": [],
                "evidence": [], "checks": checks, "coverage": {"rated": coverage,
                "total": sum(c["weight"] for c in checks)}, "critical_failure": critical_failure}
    earned = sum(c["weight"] * VALUES[c["verdict"]] for c in checks)
    score = 1 + (4 * earned + coverage) // (2 * coverage)
    if critical_failure:
        score = min(score, 2)
    salient = [c for c in checks if c["verdict"] != "pass"] or checks
    reasons = "；".join(f"{c['id']} {LABELS[c['verdict']]}：{c['reason']}" for c in salient)
    tags = list(dict.fromkeys(c["tag"] for c in salient if c["tag"]))[:3]
    evidence = [span for c in salient for span in c["evidence"]][:4]
    return {"status": "scored", "score": score, "reason": reasons, "tags": tags,
            "evidence": evidence, "checks": checks, "coverage": {"rated": coverage,
            "total": coverage}, "critical_failure": critical_failure}
