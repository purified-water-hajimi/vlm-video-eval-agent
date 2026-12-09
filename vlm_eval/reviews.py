"""Persist independent human reviews for a specific clip and case."""

import hashlib
import json
import math
from pathlib import Path
from tempfile import TemporaryDirectory

from .cases import RUBRIC, write_json
from .checklist import LABELS
from .questions import question_rules


def review_path(root, case, clip, media_hash=None):
    media_hash = media_hash or hashlib.sha256(clip.read_bytes()).hexdigest()
    rubric = json.dumps({"category": "general", **case}, sort_keys=True, ensure_ascii=False)
    fingerprint = hashlib.sha256((media_hash + rubric).encode("utf-8")).hexdigest()
    return root / "human-reviews" / f"{fingerprint}.json"


def load_review(path):
    if path.is_file():
        return json.loads(path.read_text(encoding="utf-8"))
    return {"fingerprint": path.stem, "revision": 0, "verdict": "", "scores": {}, "checks": {},
            "note": "", "evidence_s": None}


def save_review(path, case, data, *, questions=False, duration=None):
    previous = load_review(path)
    revision = data.get("revision")
    if data.get("fingerprint") != path.stem or type(revision) is not int or revision != previous["revision"]:
        raise ValueError("视频、判据或人工记录已变化，请重新打开后再保存")
    verdict, scores, checks = data.get("verdict"), data.get("scores"), data.get("checks")
    note, evidence_s = data.get("note"), data.get("evidence_s")
    rules = [rule for key in RUBRIC for rule in question_rules(case, key)] if questions else case.get("criteria", [])
    allowed_checks = {rule["id"] for rule in rules}
    if (not isinstance(verdict, str) or (verdict and verdict not in LABELS)
            or not isinstance(scores, dict)
            or any(key not in RUBRIC or type(value) is not int or not 1 <= value <= 5
                   for key, value in scores.items())
            or not isinstance(checks, dict)
            or any(key not in allowed_checks or not isinstance(value, str) or value not in LABELS
                   for key, value in checks.items())
            or not isinstance(note, str) or len(note) > 2000):
        raise ValueError("人工标注里的评分、判定或备注无效")
    if evidence_s is not None and (type(evidence_s) not in (int, float) or duration is None
                                   or not 0 <= evidence_s <= duration or not math.isfinite(evidence_s)):
        raise ValueError("人工证据时间点须在视频时长内")
    retained = {key: value for key, value in previous["checks"].items() if key not in allowed_checks}
    review = {"fingerprint": path.stem, "revision": previous["revision"] + 1, "verdict": verdict,
              "scores": scores, "checks": {**retained, **checks}, "note": note.strip(), "evidence_s": evidence_s}
    path.parent.mkdir(exist_ok=True)
    with TemporaryDirectory(prefix=".review-", dir=path.parent) as folder:
        draft = Path(folder) / path.name
        write_json(draft, review)
        draft.replace(path)
    return review
