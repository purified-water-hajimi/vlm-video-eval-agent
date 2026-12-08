"""Fit a per-dimension bias on one split and measure held-out alignment."""

import csv
import re
from collections import defaultdict
from statistics import correlation, mean

from .cases import RUBRIC

LABEL_FIELDS = ("case_id", "video_sha256", "dimension", "human_score", "split")
MIN_FIT_SAMPLES = 3


def export_labels(run, path):
    with path.open("x", encoding="utf-8-sig", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(LABEL_FIELDS)
        for row in run["rows"]:
            if row["status"] == "ok":
                for key, item in row["scores"].items():
                    if item["status"] != "not_applicable":
                        writer.writerow([row["case"]["case_id"], row["video_sha256"], key, "", ""])


def load_labels(path):
    seen = set()
    splits = {}
    labels = []
    with path.open(encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        if reader.fieldnames != list(LABEL_FIELDS):
            raise ValueError("人评表字段与导出模板不同")
        for row in reader:
            case_id, digest, key, score, split = (row[column] for column in LABEL_FIELDS)
            if score == "":
                continue
            if not case_id or not re.fullmatch(r"[a-f0-9]{64}", digest or "") \
                    or key not in RUBRIC or score not in ("1", "2", "3", "4", "5") \
                    or split not in ("fit", "holdout"):
                raise ValueError(f"无效人评记录，第 {reader.line_num} 行")
            identity = (case_id, digest, key)
            if identity in seen:
                raise ValueError(f"同一视频与维度重复标注：{case_id}/{key}")
            if splits.setdefault(case_id, split) != split:
                raise ValueError(f"同一用例不能跨拟合与留出集：{case_id}")
            seen.add(identity)
            labels.append((identity, int(score), split))
    if not labels:
        raise ValueError("人评表没有已填写的分数")
    return labels


def rank(values):
    result = [0.0] * len(values)
    indices = sorted(range(len(values)), key=values.__getitem__)
    i = 0
    while i < len(indices):
        j = i + 1
        while j < len(indices) and values[indices[j]] == values[indices[i]]:
            j += 1
        for index in indices[i:j]:
            result[index] = (i + j + 1) / 2
        i = j
    return result


def metrics(predictions, humans):
    if not predictions:
        return {"mae": None, "spearman": None}
    rho = None
    if len(predictions) >= 3 and len(set(predictions)) > 1 and len(set(humans)) > 1:
        rho = round(correlation(rank(predictions), rank(humans)), 4)
    return {"mae": round(mean(abs(p - h) for p, h in zip(predictions, humans)), 4),
            "spearman": rho}


def calibrate(run, labels):
    observed = {}
    for row in run["rows"]:
        if row["status"] == "ok":
            for key, item in row["scores"].items():
                identity = (row["case"]["case_id"], row["video_sha256"], key)
                observed[identity] = (item["score"], row["actual_model"])
    paired = defaultdict(list)
    unpaired = []
    models = set()
    for identity, human, split in labels:
        score, model = observed.get(identity, (None, None))
        if score is None:
            unpaired.append({"case_id": identity[0], "dimension": identity[2],
                             "reason": "视频哈希不匹配或此项没有裁判分数"})
            continue
        models.add(model)
        paired[identity[2], split].append((score, human))
    if len(models) > 1:
        raise ValueError("同一校准批次出现多个实际裁判版本")
    result = {"actual_model": next(iter(models), None), "judge": run["judge"],
              "rubric_version": run["rubric_version"], "judge_version": run["judge_version"],
              "recheck": run.get("recheck", False),
              "method": "per_dimension_mean_residual_clipped_to_1_5",
              "min_fit_samples": MIN_FIT_SAMPLES, "unpaired_labels": unpaired, "dimensions": {}}
    for key in RUBRIC:
        fit = paired[key, "fit"]
        holdout = paired[key, "holdout"]
        bias = mean(human - model for model, human in fit) if len(fit) >= MIN_FIT_SAMPLES else None
        scores = [model for model, _ in holdout]
        humans = [human for _, human in holdout]
        adjusted = [min(5, max(1, value + bias)) for value in scores] if bias is not None else []
        result["dimensions"][key] = {
            "fit_n": len(fit), "holdout_n": len(holdout), "bias": bias,
            "before": metrics(scores, humans), "after": metrics(adjusted, humans),
        }
    return result
