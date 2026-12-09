"""Look up Benchmark observations for the same video and generation prompt."""

import hashlib
import json
import sqlite3
from collections import defaultdict
from statistics import mean

from benchmark.common import REVIEW_DIMENSIONS, read_database


def prompt_text(prompt):
    return prompt.replace("\r\n", "\n").strip()


def clip_hash(path):
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def comparison(path, cases):
    """A case supplies its ID, prompt, hash and workspace scores. No source records are edited."""
    report = {"database_available": path.is_file(), "cases": cases, "matched": 0}
    for case in cases:
        case["benchmark"] = []
    if not report["database_available"] or not (hashes := sorted({case["sha256"] for case in cases if case["sha256"]})):
        return report
    try:
        with read_database(path) as db:
            placeholders = ",".join("?" for _ in hashes)
            videos = db.execute(f"""SELECT v.id, v.sha256, v.prompt_id, v.prompt, v.dimension, r.model, r.protocol
                FROM videos v JOIN runs r ON r.id=v.run_id
                WHERE v.sha256 IN ({placeholders}) ORDER BY r.model, v.id""", hashes).fetchall()
            indexed = defaultdict(list)
            for video in videos:
                prompt = json.loads(video["prompt"])
                indexed[video["sha256"], prompt_text(prompt["prompt"])].append(video)
            for case in cases:
                matches = indexed.get((case["sha256"], prompt_text(case["prompt"])), ())
                case["benchmark"] = [observations(db, video) for video in matches]
                report["matched"] += bool(matches)
    except (sqlite3.Error, KeyError, ValueError) as exc:
        raise ValueError("无法读取 Benchmark 数据库，请检查文件或运行一次 Benchmark 初始化") from exc
    return report


def observations(db, video):
    ident = video["id"]
    scores = [{"dimension": REVIEW_DIMENSIONS.get(row["dimension"], row["dimension"]),
               "score": row["score"], "status": row["status"], "method": row["method"]}
              for row in db.execute("SELECT * FROM scores WHERE video_id=? ORDER BY dimension", (ident,))]
    single = []
    preference = []
    for row in db.execute("""SELECT a.mode, a.video_a, h.outcome, h.score
        FROM assignments a JOIN reviews h ON h.assignment_id=a.id
        WHERE (a.video_a=? OR a.video_b=?) AND h.outcome<>'skip'""", (ident, ident)):
        if row["mode"] == "single":
            single.append(row["score"])
        else:
            vote = {"a": 1, "tie": .5, "b": 0}[row["outcome"]]
            preference.append(vote if row["video_a"] == ident else 1 - vote)
    return {"video_id": ident, "model": video["model"], "prompt_id": video["prompt_id"],
            "protocol": video["protocol"], "dimension": REVIEW_DIMENSIONS.get(video["dimension"], video["dimension"]),
            "scores": scores, "single": {"n": len(single), "mean": round(mean(single), 3) if single else None},
            "pair": {"n": len(preference), "mean": round(mean(preference), 3) if preference else None}}
