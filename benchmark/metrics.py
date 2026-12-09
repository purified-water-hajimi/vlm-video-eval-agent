"""Import versioned summaries calculated by an offline model runner."""

import math

from .common import exact_fields, load_json, nonempty

METRICS = {"dino": ("subject_consistency", "mean_cosine min_cosine"),
           "raft": ("motion_smoothness", "mean_motion mean_jitter"),
           "aesthetic": ("aesthetic_quality", "mean_score")}


def load_metrics(path, sha256, dims):
    raw = load_json(path)
    if (not exact_fields(raw, "format_version video_sha256 metrics")
            or type(raw["format_version"]) is not int or raw["format_version"] != 1
            or raw["video_sha256"] != sha256 or not isinstance(raw["metrics"], dict)
            or not raw["metrics"] or set(raw["metrics"]) - METRICS.keys()):
        raise ValueError("指标文件版本、视频哈希或模型类型无效")
    versions, scores = {}, {}
    for name, item in raw["metrics"].items():
        dim, fields = METRICS[name]
        if (dim not in dims or not exact_fields(item, "model version weights_sha256 sampling values")
                or not all(nonempty(item[key]) for key in ("model", "version", "sampling"))
                or not isinstance(item["weights_sha256"], str) or len(item["weights_sha256"]) != 64
                or any(c not in "0123456789abcdef" for c in item["weights_sha256"])
                or not exact_fields(item["values"], fields)):
            raise ValueError(f"{name} 指标元数据或维度无效")
        values = item["values"]
        lower = -1 if name == "dino" else 0
        if any(type(v) not in (int, float) or not lower <= v <= 1 for v in values.values()):
            raise ValueError(f"{name} 指标数值超出范围")
        if name == "dino":
            mean, worst = values["mean_cosine"], values["min_cosine"]
            if worst > mean:
                raise ValueError("DINO 最低相似度高于均值")
            score = (1 + .7 * mean + .3 * worst) / 2
        elif name == "raft":
            motion, jitter = values["mean_motion"], values["mean_jitter"]
            score = min(1, motion / .005) / (1 + jitter / max(motion, .005))
        else:
            score = values["mean_score"]
        versions[name] = {key: value for key, value in item.items() if key != "values"}
        scores[dim] = (score, f"{name}_external_v1", item)
    return versions, scores
