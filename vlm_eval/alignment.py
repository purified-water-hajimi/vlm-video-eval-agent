"""Register workbench clips for blind review and compare saved first votes with final scores."""

import json
import shutil
import sqlite3
from collections import defaultdict
from itertools import combinations
from pathlib import Path
from statistics import mean
from tempfile import TemporaryDirectory

from benchmark.common import database, dump, fingerprint, load_json, read_database

from .benchmark_link import clip_hash, prompt_text
from .calibration import MIN_FIT_SAMPLES, metrics
from .cases import RUBRIC, validate_cases, write_json
from .checklist import score_rules
from .questions import answer_key, question_rules
from .reports import load_run

VERSION = "workspace-alignment-v1"
DATABASE = "human.sqlite3"
MANIFEST = "experiment.json"


def first_score(row, case):
    audit = row.get("recheck") or {}
    votes = audit.get("questions", {})
    dimension = case["focus"]
    rules = question_rules(case, dimension)
    if not all(votes.get(answer_key(rule)) for rule in rules):
        return None
    answers = {rule["id"]: votes[answer_key(rule)][0] for rule in rules}
    return score_rules(dimension, rules, answers, row["media"]["duration_s"])["score"]


def collect_samples(run_paths):
    samples = {}
    protocols = set()
    for path in run_paths:
        run = load_run(path)
        settings = run.get("question_settings")
        if not settings:
            raise ValueError(f"对齐实验需要逐项问答记录：{path.name}")
        protocols.add(fingerprint([run["rubric_version"], run["judge_version"], settings]))
        model = run["generator"]
        if not isinstance(model, str) or not model.strip():
            raise ValueError("每个待测模型须有生成器名称")
        for row in run["rows"]:
            if row["status"] != "ok":
                continue
            case, = validate_cases([row["case"]])
            focus = case["focus"]
            final = row["scores"][focus]
            if final["status"] == "not_applicable":
                continue
            video = Path(row["video"]).resolve(strict=True)
            digest = clip_hash(video)
            if row.get("video_sha256") != digest:
                raise ValueError(f"{case['case_id']} 的当前视频与已评分视频不一致")
            task = fingerprint({"category": "general", **case})
            key = (model, task)
            if key in samples:
                raise ValueError(f"同一模型和题目只能放一条成片：{model} / {case['case_id']}")
            samples[key] = {"case": case, "model": model, "task": task, "sha256": digest, "video": video,
                            "group": fingerprint(prompt_text(case["prompt"])), "dimension": focus,
                            "judge": row.get("actual_model"), "first": first_score(row, case),
                            "final": final["score"]}
    if not samples:
        raise ValueError("没有可用于人工对齐的逐项问答结果")
    if len(protocols) != 1:
        raise ValueError("请选用相同评分规则和裁判配置的结果文件")
    return list(samples.values()), protocols.pop()


def review_prompt(sample):
    case = sample["case"]
    rules = question_rules(case, sample["dimension"])
    return {"id": sample["task"], "prompt": case["prompt"], "dimension": sample["dimension"],
            "checkpoints": {"must_include": [rule["check"] for rule in rules],
                            "must_avoid": ["证据不足时跳过，避免根据未看到或未听到的内容打分。"]}}


def keep_duplicates_together(samples):
    """A reused clip must not connect a fit prompt to a holdout prompt."""
    parents = {}
    video_groups = {}

    def root(group):
        while group in parents:
            group = parents[group]
        return group

    for sample in samples:
        group = root(sample["group"])
        other = root(video_groups.setdefault(sample["sha256"], group))
        if group != other:
            lower, higher = sorted((group, other))
            parents[higher] = lower
    for sample in samples:
        sample["group"] = root(sample["group"])


def prepare(folder, paths):
    samples, judge_protocol = collect_samples(paths)
    keep_duplicates_together(samples)
    groups = sorted({sample["group"] for sample in samples})
    splits = {group: "holdout" if index % 3 == 0 else "fit" for index, group in enumerate(groups)}
    dimensions = [key for key in RUBRIC if any(sample["dimension"] == key for sample in samples)]
    config = {"source": VERSION, "harness": None, "judge_protocol": judge_protocol,
              "review_dimensions": dimensions, "taskset": fingerprint(sorted({s["task"] for s in samples}))}
    protocol = fingerprint(config)
    folder = folder.resolve()
    if folder.exists():
        raise FileExistsError(f"实验目录已存在：{folder}")
    folder.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".alignment-", dir=folder.parent) as staging:
        stage = Path(staging) / "experiment"
        stage.mkdir()
        data = store_samples(stage, folder, samples, splits, config, protocol)
        if folder.exists():
            raise FileExistsError(f"实验目录已存在：{folder}")
        stage.rename(folder)
    return data


def store_samples(stage, folder, samples, splits, config, protocol):
    media = stage / "media"
    media.mkdir()
    usage = dump({"elapsed_seconds": None, "scoring_elapsed_seconds": None,
                  "tokens": {"input": None, "output": None, "thinking": None}})
    entries = []
    with database(stage / DATABASE, write=True) as db:
        for sample in samples:
            path = media / (sample["sha256"] + ".mp4")
            if not path.is_file():
                shutil.copyfile(sample["video"], path)
                if clip_hash(path) != sample["sha256"]:
                    raise ValueError("打包时源视频发生变化，请用新目录重新准备")
            stat = path.stat()
            db.execute("INSERT OR IGNORE INTO runs(model,protocol,config) VALUES(?,?,?)",
                       (sample["model"], protocol, dump(config)))
            run_id = db.execute("SELECT id FROM runs WHERE model=? AND protocol=?",
                                (sample["model"], protocol)).fetchone()["id"]
            ident = db.execute("""INSERT INTO videos
                (run_id,prompt_id,prompt,dimension,path,sha256,size,mtime_ns,usage)
                VALUES(?,?,?,?,?,?,?,?,?)""",
                (run_id, sample["task"], dump(review_prompt(sample)), sample["dimension"],
                 str(folder / "media" / path.name), sample["sha256"], stat.st_size, stat.st_mtime_ns, usage)).lastrowid
            score = sample["final"]
            db.execute("INSERT INTO scores VALUES(?,?,?,?,?,?)",
                       (ident, sample["dimension"], None if score is None else (score - 1) / 4,
                        "needs_review" if score is None else "scored", "workspace_qa",
                        dump({"source": "最终复核分从 1–5 线性映射到 0–1"})))
            entry = {key: value for key, value in sample.items() if key not in ("case", "video")}
            entries.append({**entry, "video_id": ident, "case_id": sample["case"]["case_id"],
                            "split": splits[sample["group"]]})
    data = {"version": VERSION, "protocol": protocol, "samples": entries}
    write_json(stage / MANIFEST, data)
    return data


def human_scores(path, protocol):
    with read_database(path) as db:
        rows = db.execute("""SELECT a.video_a, a.dimension, a.reviewer_key, h.score, v.sha256, v.prompt_id
            FROM assignments a JOIN reviews h ON h.assignment_id=a.id
            JOIN videos v ON v.id=a.video_a JOIN runs r ON r.id=v.run_id
            WHERE a.protocol=? AND r.protocol=? AND a.mode='single' AND h.outcome='score'""",
                          (protocol, protocol))
        result = defaultdict(dict)
        for row in rows:
            key = (row["video_a"], row["dimension"], row["sha256"], row["prompt_id"])
            result[key][row["reviewer_key"]] = row["score"]
        return result


def summarize_samples(samples, minimum):
    fit = [s for s in samples if s["split"] == "fit" and s["human"] is not None and s["final"] is not None]
    fit_groups = len({s["group"] for s in fit})
    bias = mean(s["human"] - s["final"] for s in fit) if fit_groups >= MIN_FIT_SAMPLES else None
    labeled = [s for s in samples if s["split"] == "holdout" and s["human"] is not None]
    common = [s for s in labeled if s["first"] is not None and s["final"] is not None]
    humans = [s["human"] for s in common]
    final = [s["final"] for s in common]
    rater_gaps = [s["rater_mae"] for s in labeled]
    return {"holdout_total": sum(s["split"] == "holdout" for s in samples),
            "min_reviewers": minimum, "labeled_n": len(labeled),
            "first_covered_n": sum(s["first"] is not None for s in labeled),
            "final_covered_n": sum(s["final"] is not None for s in labeled), "paired_n": len(common),
            "human_pair_mae": round(mean(rater_gaps), 4) if rater_gaps else None, "fit_groups": fit_groups,
            "first": metrics([s["first"] for s in common], humans), "final": metrics(final, humans),
            "bias": round(bias, 4) if bias is not None else None,
            "calibrated": metrics([min(5, max(1, score + bias)) for score in final] if bias is not None else [], humans)}


def report(folder, *, min_reviewers=2):
    if min_reviewers < 2:
        raise ValueError("一致性实验至少需要两位独立评审员")
    manifest = load_json(folder / MANIFEST)
    if manifest["version"] != VERSION:
        raise ValueError("不支持的对齐实验版本")
    try:
        ratings = human_scores(folder / DATABASE, manifest["protocol"])
    except sqlite3.Error as exc:
        raise ValueError("无法读取实验盲评库，请检查 human.sqlite3") from exc
    samples = []
    for sample in manifest["samples"]:
        key = (sample["video_id"], sample["dimension"], sample["sha256"], sample["task"])
        votes = list(ratings.get(key, {}).values())
        enough = len(votes) >= min_reviewers
        samples.append({**sample, "reviewers": len(votes), "human": mean(votes) if enough else None,
                        "rater_mae": mean(abs(a - b) for a, b in combinations(votes, 2)) if enough else None})
    grouped = defaultdict(list)
    for sample in samples:
        grouped[sample["judge"], sample["dimension"]].append(sample)
    groups = [{"judge": judge, "dimension": dim, **summarize_samples(items, min_reviewers)}
              for (judge, dim), items in grouped.items()]
    status = ("ready" if any(g["paired_n"] for g in groups) else
              "insufficient_pairs" if any(g["labeled_n"] for g in groups) else "awaiting_reviews")
    return {"version": VERSION, "status": status,
            "min_reviewers": min_reviewers, "groups": groups, "samples": samples}


def prepare_command(args):
    data = prepare(args.folder, args.runs)
    print(f"已登记 {len(data['samples'])} 条待盲评成片。数据库 {args.folder / DATABASE}")
    return 0


def report_command(args):
    data = report(args.folder, min_reviewers=args.min_reviewers)
    with args.output.open("x", encoding="utf-8") as handle:
        handle.write(json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + "\n")
    print(f"已写出对齐报告 {args.output}，状态 {data['status']}")
    return 0


def add_cli(commands):
    alignment = commands.add_parser("alignment", help="用 Benchmark 盲评核对同一视频的首判与复核")
    actions = alignment.add_subparsers(dest="action", required=True)
    setup = actions.add_parser("prepare", help="冻结成片和划分，生成独立盲评数据库")
    setup.add_argument("folder", type=Path)
    setup.add_argument("runs", type=Path, nargs="+")
    setup.set_defaults(handler=prepare_command)
    results = actions.add_parser("report", help="读取真实盲评记录并报告留出集上的配对结果")
    results.add_argument("folder", type=Path)
    results.add_argument("output", type=Path)
    results.add_argument("--min-reviewers", type=int, default=2)
    results.set_defaults(handler=report_command)
