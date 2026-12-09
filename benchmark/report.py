"""Generate the ELO leaderboard, agreement analysis and protocol disclosure."""

import argparse
import json
import logging
import sqlite3
import time
from collections import Counter, defaultdict
from pathlib import Path
from statistics import correlation, fmean

from .activity import configure_logging
from .common import DEFAULT_DB, DIMENSIONS, REVIEW_DIMENSIONS, ROOT, RUN_SPLIT, SPLITS, dump, read_database

LABELS = {"overall": "整体", **REVIEW_DIMENSIONS}
DIMENSION_FAMILIES = {key: {"text_alignment": "文本", "motion_smoothness": "运动"}.get(key, "多模态")
                      for key in DIMENSIONS}
LOG = logging.getLogger("video_eval.benchmark.report")


def review_rows(db, split=None):
    return db.execute(f"""SELECT h.id, h.session_id, s.reviewer, a.mode, a.protocol, a.dimension,
        v.prompt_id, a.video_a, a.video_b, r.model AS model_a, rb.model AS model_b,
        h.outcome,h.score,h.comment,h.elapsed_seconds,h.submitted
        FROM reviews h JOIN assignments a ON a.id=h.assignment_id JOIN sessions s ON s.id=h.session_id
        JOIN videos v ON v.id=a.video_a JOIN runs r ON r.id=v.run_id
        LEFT JOIN videos other ON other.id=a.video_b LEFT JOIN runs rb ON rb.id=other.run_id
        WHERE (? IS NULL OR {RUN_SPLIT}=?) ORDER BY h.id""", (split, split))


def leaderboard_page(db, split, protocol, dimension, page, size):
    offset = (page - 1) * size
    rows = db.execute(f"""SELECT a.model, round(a.elo, 2) AS elo, a.votes,
        json_extract(r.config, '$.harness') AS harness
        FROM ratings a JOIN runs r ON r.protocol=a.protocol AND r.model=a.model
        WHERE {RUN_SPLIT}=? AND a.protocol=? AND a.dimension=?
        ORDER BY a.elo DESC, a.model LIMIT ? OFFSET ?""",
        (split, protocol, dimension, size + 1, offset)).fetchall()
    return {"rows": [{"rank": offset + i, **dict(row)} for i, row in enumerate(rows[:size], 1)],
            "page": page, "has_next": len(rows) > size}


def ranks(values):
    """Average the rank positions of tied values, as in vlm_eval.calibration."""
    groups = defaultdict(list)
    for index, value in enumerate(values):
        groups[value].append(index)
    result = [0.0] * len(values)
    position = 1
    for _, indices in sorted(groups.items()):
        middle = position + (len(indices) - 1) / 2
        for index in indices:
            result[index] = middle
        position += len(indices)
    return result


def spearman(points):
    x = [point["machine"] for point in points]
    y = [point["human"] for point in points]
    if len(points) < 3 or len(set(x)) < 2 or len(set(y)) < 2:
        return None
    return round(correlation(ranks(x), ranks(y)), 4)


def flatten(config):
    for key, value in config.items():
        if isinstance(value, dict):
            yield from ((f"{key}.{child}", item) for child, item in flatten(value))
        else:
            yield key, value


def costs(videos):
    usage = [json.loads(video["usage"]) for video in videos]
    fields = {key: [item.get(key) for item in usage]
              for key in ("elapsed_seconds", "decoding_elapsed_seconds", "scoring_elapsed_seconds")}
    fields.update({f"token.{key}": [item["tokens"][key] for item in usage] for key in ("input", "output", "thinking")})
    return {key: {"total": round(sum(known), 4) if (known := [v for v in values if v is not None]) else None,
                  "recorded": len(known), "videos": len(videos)} for key, values in fields.items()}


def report_data(db, split="public"):
    groups = {}
    videos = {}
    runs = defaultdict(list)
    for video in db.execute(f"""SELECT v.*, r.model, r.protocol FROM videos v JOIN runs r ON r.id=v.run_id
        WHERE (? IS NULL OR {RUN_SPLIT}=?)""", (split, split)):
        videos[video["id"]] = video
        runs[video["run_id"]].append(video)
    settings = {}
    for run in db.execute(f"SELECT * FROM runs r WHERE (? IS NULL OR {RUN_SPLIT}=?) ORDER BY protocol, model",
                          (split, split)):
        protocol = run["protocol"]
        config = json.loads(run["config"])
        settings[protocol] = dict(flatten(config))
        group = groups.setdefault(protocol, {"protocol": protocol, "config": config, "models": [], "elo": [],
            "distribution": {str(n): 0 for n in range(1, 6)}, "reviews": {"pair": 0, "single": 0, "skip": 0},
            "points": [], "correlations": [], "needs_review": [], "methods": {}, "warnings": []})
        registered = runs[run["id"]]
        prompts = {video["prompt_id"]: video["dimension"] for video in registered}
        group["models"].append({"model": run["model"], "harness": config["harness"], "videos": len(registered),
                                "prompts": sorted(prompts), "costs": costs(registered),
                                "dimensions": dict(Counter(prompts.values())),
                                "families": dict(Counter(DIMENSION_FAMILIES.get(dim, "工作台")
                                                         for dim in prompts.values()))})

    human = defaultdict(list)
    for row in review_rows(db, split):
        group = groups[row["protocol"]]
        outcome, mode = row["outcome"], row["mode"]
        group["reviews"]["skip" if outcome == "skip" else mode] += 1
        if outcome == "skip":
            continue
        if mode == "single":
            group["distribution"][str(row["score"])] += 1
            human[row["video_a"], row["dimension"], mode].append((row["score"] - 1) / 4)
        else:
            left = {"a": 1, "tie": 0.5, "b": 0}[outcome]
            human[row["video_a"], row["dimension"], mode].append(left)
            human[row["video_b"], row["dimension"], mode].append(1 - left)

    for row in db.execute("SELECT * FROM ratings ORDER BY dimension, elo DESC, model"):
        if row["protocol"] in groups:
            groups[row["protocol"]]["elo"].append({"dimension": row["dimension"], "model": row["model"],
                                                   "elo": round(row["elo"], 2), "votes": row["votes"]})
    method_by_model = defaultdict(set)
    for row in db.execute("SELECT * FROM scores ORDER BY video_id, dimension"):
        video = videos.get(row["video_id"])
        if video is None:
            continue
        group = groups[video["protocol"]]
        dim, method = row["dimension"], row["method"]
        sample = {"video_id": video["id"], "model": video["model"], "prompt_id": video["prompt_id"], "dimension": dim}
        if row["status"] != "scored" and (dim == video["dimension"] or row["status"].startswith("invalid_")):
            evidence = json.loads(row["evidence"])
            group["needs_review"].append({**sample, "status": row["status"], "method": method,
                                          "reason": evidence.get("error") or evidence.get("reason") or "判据或采样证据不足"})
        if row["score"] is None or row["status"] != "scored":
            continue
        group["methods"].setdefault(dim, {})
        group["methods"][dim][method] = group["methods"][dim].get(method, 0) + 1
        method_by_model[video["protocol"], dim, video["model"]].add(method)
        for mode in ("pair", "single"):
            votes = human.get((video["id"], dim, mode))
            if votes:
                value = fmean(votes)
                group["points"].append({**sample, "mode": mode, "machine": row["score"], "method": method,
                                        "human": value, "n_reviews": len(votes),
                                        "gap": abs(row["score"] - value)})

    alignment = []
    all_keys = sorted({key for config in settings.values() for key in config})
    for key in all_keys:
        values = {protocol: config.get(key) for protocol, config in settings.items()}
        if len(set(map(dump, values.values()))) > 1 or any(key not in config for config in settings.values()):
            status = "未对齐"
        elif key.startswith("thinking.") and None in values.values():
            status = "未知"
        else:
            status = "一致" if len(values) > 1 else "单一口径"
        alignment.append({"field": key, "status": status, "values": values})

    for group in groups.values():
        protocol = group["protocol"]
        coverage = {tuple(model["prompts"]) for model in group["models"]}
        if len(coverage) > 1:
            group["warnings"].append("模型的题目覆盖未对齐，ELO 只使用完成投票的同题配对。")
        for dim, methods in group["methods"].items():
            signatures = {tuple(sorted(method_by_model[protocol, dim, model["model"]])) for model in group["models"]}
            if len(signatures) > 1:
                group["warnings"].append(f"{REVIEW_DIMENSIONS[dim]}的机器判分覆盖或方法未对齐。")
            if len(methods) > 1:
                group["warnings"].append(f"{REVIEW_DIMENSIONS[dim]}使用多种机器判分方法，分维度相关系数按方法计算。")
        group["points"].sort(key=lambda item: item["gap"], reverse=True)
        for mode in ("pair", "single"):
            points = [point for point in group["points"] if point["mode"] == mode]
            group["correlations"].append({"mode": mode, "dimension": "overall", "method": "pooled",
                                          "n": len(points), "rho": spearman(points)})
            for dim in (group["config"].get("review_dimensions") or DIMENSIONS):
                subset = [point for point in points if point["dimension"] == dim]
                for method in sorted({point["method"] for point in subset}) or [None]:
                    matched = [point for point in subset if point["method"] == method]
                    group["correlations"].append({"mode": mode, "dimension": dim, "method": method,
                                                  "n": len(matched), "rho": spearman(matched)})
    warnings = []
    if any(row["status"] == "未对齐" for row in alignment):
        warnings.append("参数未对齐，各口径独立出榜和计算相关系数，禁止跨榜直接比较 ELO 或机器分。")
    if any(row["status"] == "未知" for row in alignment):
        warnings.append("存在未填写的思考预算参数，无法确认口径一致。")
    return {"split": split, "dimensions": LABELS, "groups": list(groups.values()),
            "alignment": alignment, "warnings": warnings}


def cell(value):
    return str(value).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace("|", "&#124;").replace("\n", " ")


def table(lines, header, rows):
    lines.extend(["| " + " | ".join(header) + " |", "| " + " | ".join(["---"] * len(header)) + " |"])
    lines.extend("| " + " | ".join(map(cell, row)) + " |" for row in rows)
    lines.append("")


def markdown(data):
    scope = {"public": "公开集", "private": "保留集"}.get(data.get("split"), "全部题集")
    lines = [f"# 视频生成 Benchmark 报告 · {scope}", ""]
    for warning in data["warnings"]:
        lines.extend([f"> **{warning}**", ""])
    if not data["groups"]:
        lines.extend(["暂无已导入视频。", ""])
    for number, group in enumerate(data["groups"], 1):
        config = group["config"]
        lines.extend([f"## 口径 {number} · {config.get('dataset', {}).get('split', '工作台')} · {group['protocol'][:12]}", ""])
        for warning in group["warnings"]:
            lines.extend([f"> **{warning}**", ""])
        counts = group["reviews"]
        lines.extend([f"成对投票 {counts['pair']}，单条打分 {counts['single']}，跳过 {counts['skip']}。", "", "### ELO 榜", ""])
        table(lines, ("维度", "模型 + harness", "ELO", "投票"),
              [(LABELS[row["dimension"]], f"{row['model']} / {config['harness'] or '未登记'}", row["elo"], row["votes"])
               for row in sorted(group["elo"], key=lambda row: row["dimension"] != "overall")] or [("暂无", "—", "—", "—")])
        lines.extend(["### 人机 Spearman", "", "每条视频的成对投票换算为平均得分，胜 1、平 0.5、负 0。单条分先将 1–5 映射到 0–1 再取均值。整体行合并同一口径内各维度，分维度行按机器方法统计。少于 3 个配对样本或任一列无变化时显示 `—`。", ""])
        table(lines, ("人评模式", "维度", "机器方法", "配对样本", "Spearman ρ"),
              [(row["mode"], LABELS[row["dimension"]], row["method"] or "—", row["n"],
                row["rho"] if row["rho"] is not None else "—") for row in group["correlations"]])
        lines.extend(["### 分歧最大的样本", ""])
        table(lines, ("视频 ID", "题号", "模型", "维度", "模式", "机器分", "人评分", "绝对差"),
              [(p["video_id"], p["prompt_id"], p["model"], LABELS[p["dimension"]], p["mode"],
                f"{p['machine']:.3f}", f"{p['human']:.3f}", f"{p['gap']:.3f}") for p in group["points"][:10]]
              or [("—",) * 8])
        lines.extend([f"### 待复审用例（{len(group['needs_review'])} 项）", ""])
        table(lines, ("视频 ID", "题号", "模型", "维度", "状态", "原因"),
              [(p["video_id"], p["prompt_id"], p["model"], LABELS[p["dimension"]], p["status"], p["reason"])
               for p in group["needs_review"]] or [("—",) * 6])
        lines.extend(["### 小字区", "", "<small>配置按落库快照展示。耗时和 token 合计仅汇总有记录的样本。</small>", ""])
        table(lines, ("字段", "登记值"), [(key, dump(value)) for key, value in flatten(config)])
        table(lines, ("模型", "视频数", "题数", "成本字段", "合计", "已记录视频数"),
              [(model["model"], model["videos"], len(model["prompts"]), key, dump(value["total"]), value["recorded"])
               for model in group["models"] for key, value in model["costs"].items()])
        table(lines, ("模型", "文本题数", "运动题数", "多模态题数", "工作台题数"),
              [(model["model"], *(model["families"].get(family, 0)
                                  for family in ("文本", "运动", "多模态", "工作台")))
               for model in group["models"]])
        table(lines, ("模型", "维度", "独立题数"), [(model["model"], LABELS[dim], count)
              for model in group["models"] for dim, count in sorted(model["dimensions"].items())])
        table(lines, ("维度", "机器口径", "有分样本"), [(LABELS[dim], method, count)
              for dim, methods in group["methods"].items() for method, count in methods.items()] or [("—",) * 3])
    lines.extend(["## 参数对齐检查表", ""])
    table(lines, ("字段", "对齐状态", "各口径值"), [(row["field"], row["status"],
          dump({key[:12]: value for key, value in row["values"].items()})) for row in data["alignment"]])
    lines.extend(["## 训练污染风险", "", "公开题与仓库中标记为 private 的演练题均可能被模型提前见过。真实保留题须来自未公开的独立题集。公开集与保留集各自出榜。ELO 从 1500 起算，K=32，受投票顺序、样本量和对阵覆盖影响。", ""])
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=DEFAULT_DB)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--split", choices=SPLITS, default="public")
    args = parser.parse_args()
    if args.output is None:
        args.output = ROOT / "runs" / ("report-private.md" if args.split == "private" else "report.md")
    configure_logging()
    started = time.perf_counter()
    LOG.info("start split=%s", args.split)
    try:
        with read_database(args.db) as db:
            content = markdown(report_data(db, args.split))
        args.output.parent.mkdir(parents=True, exist_ok=True)
        with args.output.open("x", encoding="utf-8") as handle:
            handle.write(content)
    except (OSError, sqlite3.Error) as exc:
        LOG.error("report failed elapsed=%.3fs reason=%s", time.perf_counter() - started, exc)
        parser.exit(2, f"报告生成失败：{exc}\n")
    LOG.info("complete split=%s elapsed=%.3fs", args.split, time.perf_counter() - started)
    print(args.output.resolve())


if __name__ == "__main__":
    main()
