"""Shared configuration and storage for the CLI, human evaluation and report."""

import hashlib
import json
import math
import sqlite3
from contextlib import closing, contextmanager
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DEFAULT_DB = ROOT / "runs" / "benchmark.sqlite3"
DIMENSIONS = {
    "subject_consistency": "主体一致性",
    "motion_smoothness": "运动平滑度",
    "aesthetic_quality": "美学质量",
    "text_alignment": "文本对齐",
    "multiple_objects": "多物体生成",
    "multiview_consistency": "多视角一致性",
}
REVIEW_DIMENSIONS = {
    **DIMENSIONS, "instruction": "指令遵循", "identity": "主体一致", "motion": "运动质量",
    "physics": "物理合理性", "aesthetics": "画面美学", "av_sync": "音画同步",
}
CHECKS = ("must_include", "must_avoid")
SPLITS = ("public", "private")
# Older alignment experiments use a separate database with no dataset field.
RUN_SPLIT = "COALESCE(json_extract(r.config, '$.dataset.split'), 'public')"


def unique_fields(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"JSON 字段重复：{key}")
        result[key] = value
    return result


def load_json(path):
    return json.loads(path.read_text(encoding="utf-8-sig"), object_pairs_hook=unique_fields)


def dump(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False)


def fingerprint(value):
    return hashlib.sha256(dump(value).encode()).hexdigest()


def nonempty(value):
    return isinstance(value, str) and bool(value.strip())


def load_prompts(path):
    records = load_json(path)
    if not isinstance(records, list) or not records:
        raise ValueError("题集须为非空 JSON 数组")
    prompts = {}
    for item in records:
        if (not isinstance(item, dict) or not nonempty(item.get("id"))
                or not nonempty(item.get("prompt")) or not nonempty(item.get("dimension"))
                or item["dimension"] not in DIMENSIONS or item.get("difficulty") not in ("easy", "medium", "hard")
                or type(item.get("public")) is not bool or not isinstance(item.get("checkpoints"), dict)
                or item["id"] in prompts):
            raise ValueError(f"题目字段无效或 ID 重复：{item}")
        checks = item["checkpoints"]
        if set(checks) != set(CHECKS) or any(not isinstance(items, list) or not items
                or not all(nonempty(value) for value in items) or len(set(items)) != len(items)
                for items in checks.values()):
            raise ValueError(f"题目 {item['id']} 的双清单无效")
        prompts[item["id"]] = item
    return prompts


def exact_fields(value, fields):
    return isinstance(value, dict) and set(value) == set(fields.split())


def load_config(path, prompt, prompts):
    config = load_json(path)
    if not exact_fields(config, "few_shot pass_at_k thinking tool_permissions scoring_model scoring_prompt_version prompt_version dataset harness elapsed_seconds tokens"):
        raise ValueError("run_config 字段须与模板一致")
    few, sampling, thinking = (config[key] for key in ("few_shot", "pass_at_k", "thinking"))
    model, dataset, tokens = (config[key] for key in ("scoring_model", "dataset", "tokens"))
    elapsed = config["elapsed_seconds"]
    if not (exact_fields(few, "count template") and type(few["count"]) is int and few["count"] >= 0
            and (nonempty(few["template"]) or (few["count"] == 0 and few["template"] is None))
            and exact_fields(sampling, "k samples selection") and type(sampling["k"]) is int
            and type(sampling["samples"]) is int and 1 <= sampling["k"] <= sampling["samples"]
            and nonempty(sampling["selection"]) and exact_fields(thinking, "effort max_tokens")
            and (thinking["effort"] is None or nonempty(thinking["effort"]))
            and (thinking["max_tokens"] is None or type(thinking["max_tokens"]) is int and thinking["max_tokens"] >= 0)
            and isinstance(config["tool_permissions"], list) and all(map(nonempty, config["tool_permissions"]))
            and exact_fields(model, "name version") and all(map(nonempty, model.values()))
            and nonempty(config["scoring_prompt_version"]) and nonempty(config["prompt_version"])
            and exact_fields(dataset, "split source") and nonempty(dataset["source"])
            and (config["harness"] is None or nonempty(config["harness"]))
            and (elapsed is None or type(elapsed) in (int, float) and 0 <= elapsed < math.inf)
            and exact_fields(tokens, "input output thinking")
            and all(v is None or type(v) is int and v >= 0 for v in tokens.values())):
        raise ValueError("run_config 字段类型或取值无效")
    split = "public" if prompt["public"] else "private"
    if dataset["split"] not in ("auto", split):
        raise ValueError("run_config 的题集划分与 prompt 不符")
    settings = {key: value for key, value in config.items() if key not in ("elapsed_seconds", "tokens")}
    settings["tool_permissions"] = sorted(set(settings["tool_permissions"]))
    selected = [item for item in prompts.values() if item["public"] == prompt["public"]]
    settings["dataset"] = {**dataset, "split": split,
                           "sha256": fingerprint(sorted(selected, key=lambda item: item["id"]))}
    usage = {"elapsed_seconds": elapsed, "tokens": tokens}
    return settings, usage


SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
    id INTEGER PRIMARY KEY, model TEXT NOT NULL, protocol TEXT NOT NULL, config TEXT NOT NULL,
    UNIQUE(model, protocol)
);
CREATE TABLE IF NOT EXISTS videos (
    id INTEGER PRIMARY KEY, run_id INTEGER NOT NULL REFERENCES runs(id), prompt_id TEXT NOT NULL,
    prompt TEXT NOT NULL, dimension TEXT NOT NULL, path TEXT NOT NULL, sha256 TEXT NOT NULL,
    size INTEGER NOT NULL, mtime_ns INTEGER NOT NULL, usage TEXT NOT NULL,
    UNIQUE(run_id, prompt_id, sha256)
);
CREATE TABLE IF NOT EXISTS scores (
    video_id INTEGER NOT NULL REFERENCES videos(id), dimension TEXT NOT NULL, score REAL,
    status TEXT NOT NULL, method TEXT NOT NULL, evidence TEXT NOT NULL,
    PRIMARY KEY(video_id, dimension)
);
CREATE TABLE IF NOT EXISTS sessions (
    id TEXT PRIMARY KEY, reviewer TEXT NOT NULL, reviewer_key TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS session_access (
    reviewer_key TEXT NOT NULL, split TEXT NOT NULL, session_id TEXT NOT NULL REFERENCES sessions(id),
    expires REAL NOT NULL, PRIMARY KEY(reviewer_key, split)
);
CREATE TABLE IF NOT EXISTS assignments (
    id TEXT PRIMARY KEY, session_id TEXT NOT NULL REFERENCES sessions(id), reviewer_key TEXT NOT NULL,
    mode TEXT NOT NULL, protocol TEXT NOT NULL, dimension TEXT NOT NULL, item_key TEXT NOT NULL,
    video_a INTEGER NOT NULL REFERENCES videos(id), video_b INTEGER REFERENCES videos(id),
    started REAL NOT NULL, UNIQUE(reviewer_key, mode, item_key)
);
CREATE TABLE IF NOT EXISTS reviews (
    id INTEGER PRIMARY KEY, assignment_id TEXT NOT NULL UNIQUE REFERENCES assignments(id),
    outcome TEXT NOT NULL, score INTEGER, comment TEXT NOT NULL, ip TEXT NOT NULL,
    elapsed_seconds REAL NOT NULL, submitted REAL NOT NULL, session_id TEXT NOT NULL REFERENCES sessions(id)
);
CREATE INDEX IF NOT EXISTS reviews_ip_time ON reviews(ip, submitted);
CREATE TABLE IF NOT EXISTS ratings (
    protocol TEXT NOT NULL, dimension TEXT NOT NULL, model TEXT NOT NULL,
    elo REAL NOT NULL, votes INTEGER NOT NULL, PRIMARY KEY(protocol, dimension, model)
);
"""


@contextmanager
def database(path, *, write=False):
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path, timeout=15)) as db, db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys = ON")
        db.executescript(SCHEMA)
        db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
        yield db


@contextmanager
def read_database(path):
    """Read an existing database without creating or migrating it."""
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=5)) as db, db:
        db.row_factory = sqlite3.Row
        db.execute("BEGIN")
        yield db
