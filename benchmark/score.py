"""Score a generated clip without loading or downloading ML weights."""

import argparse
import hashlib
import json
import logging
import math
import os
import sqlite3
import statistics
import subprocess
import sys
import time
from pathlib import Path

from .activity import configure_logging
from .common import (CHECKS, DEFAULT_DB, DIMENSIONS, ROOT, database, dump, exact_fields,
                     fingerprint, load_config, load_json, load_prompts, nonempty)
from .metrics import load_metrics

LOG = logging.getLogger("video_eval.benchmark.score")
WIDTH, HEIGHT, FPS, LIMIT = 96, 54, 8, 120
LONG_CLIP_SECONDS = 60
SEMANTIC = {"text_alignment", "multiple_objects", "multiview_consistency"}
COLOR_CHECKS = {
    "must_include": ["0.5–1.5 秒全屏为红色", "2.5–3.5 秒全屏为蓝色"],
    "must_avoid": ["任一采样帧出现占画面 5% 以上的绿色"],
}
COLOR_THRESHOLDS = ((160, 80), (96, 60), (160, 80))


def ffmpeg_call(program, args):
    try:
        return subprocess.run([program, *args], capture_output=True, check=True, timeout=90).stdout
    except FileNotFoundError as exc:
        raise RuntimeError(f"找不到 {program}，请将它加入 PATH") from exc
    except subprocess.TimeoutExpired as exc:
        raise ValueError(f"{program} 处理超时") from exc
    except subprocess.CalledProcessError as exc:
        raise ValueError(exc.stderr.decode(errors="replace").strip()[:600] or "视频解析失败") from exc


def extract(path):
    raw = ffmpeg_call("ffprobe", ["-v", "error", "-protocol_whitelist", "file", "-show_entries",
                                 "format=duration:stream=duration", "-select_streams", "V:0",
                                 "-of", "json", str(path)])
    media = json.loads(raw)
    streams = media.get("streams", [])
    if not streams:
        raise ValueError("找不到视频流")
    duration = float(streams[0].get("duration", media.get("format", {}).get("duration", "nan")))
    if not math.isfinite(duration) or not 0 < duration <= LIMIT:
        raise ValueError(f"视频流时长须在 0 到 {LIMIT} 秒之间")
    # Keep one continuous decode and fps timeline. Split seeks can change VFR samples.
    decoder_options = []
    if duration > LONG_CLIP_SECONDS:
        decoder_options = ["-threads", str(min(8, os.cpu_count() or 1))]
    raw = ffmpeg_call("ffmpeg", ["-v", "error", "-xerror", "-nostdin", "-protocol_whitelist", "file",
                               *decoder_options, "-i", str(path), "-map", "0:V:0", "-an", "-sn", "-dn",
                               "-vf", f"fps={FPS}:start_time=0,scale={WIDTH}:{HEIGHT}:flags=area",
                               "-frames:v", str(FPS * (LIMIT if decoder_options else LONG_CLIP_SECONDS)),
                               "-pix_fmt", "rgb24", "-threads", "1",
                               "-f", "rawvideo", "pipe:1"])
    size = WIDTH * HEIGHT * 3
    if not raw or len(raw) % size:
        raise ValueError("未解出完整采样帧")
    return duration, [raw[i:i + size] for i in range(0, len(raw), size)]


def result(score, method, evidence, status="scored"):
    return {"score": None if score is None else round(score, 4), "method": method,
            "status": status, "evidence": evidence}


def gray(frame):
    return bytes((77 * r + 150 * g + 29 * b) >> 8 for r, g, b in zip(frame[::3], frame[1::3], frame[2::3]))


def mad(a, b):
    return statistics.fmean(abs(x - y) for x, y in zip(a, b)) / 255


def objective(frames, dims, batches=None):
    evidence = {"sample_fps": FPS, "frames": len(frames), "size": [WIDTH, HEIGHT]}
    scores = {}
    if "subject_consistency" in dims:
        if len(frames) < 2:
            scores["subject_consistency"] = result(None, "first_frame_mad", evidence, "needs_review")
        else:
            differences = batches.differences(frames, first=True) if batches else [
                mad(frames[0], frame) for frame in frames[1:]]
            similarities = [1 - difference for difference in differences]
            average, worst = statistics.fmean(similarities), min(similarities)
            scores["subject_consistency"] = result(0.7 * average + 0.3 * worst, "first_frame_mad", {
                **evidence, "mean_similarity": average, "min_similarity": worst,
                "worst_time_s": (similarities.index(worst) + 1) / FPS})
    if "motion_smoothness" in dims:
        changes = batches.differences(frames) if batches else [mad(a, b) for a, b in zip(frames, frames[1:])]
        if len(changes) < 2:
            scores["motion_smoothness"] = result(None, "frame_delta_jitter", evidence, "needs_review")
        else:
            activity = statistics.fmean(changes)
            jitter = statistics.fmean(abs(a - b) for a, b in zip(changes, changes[1:]))
            score = min(1, activity / 0.005) / (1 + jitter / max(activity, 0.005))
            scores["motion_smoothness"] = result(score, "frame_delta_jitter", {
                **evidence, "mean_frame_delta": activity, "mean_delta_jitter": jitter})
    if "aesthetic_quality" in dims:
        sampled = frames[::FPS]
        light = statistics.fmean(statistics.fmean(frame) for frame in sampled) / 255
        edge = statistics.fmean(statistics.fmean(
            abs(frame[i] - frame[i - 1]) + abs(frame[i] - frame[i - WIDTH])
            for i in range(WIDTH + 1, len(frame)) if i % WIDTH
        ) / 510 for frame in sampled)
        scores["aesthetic_quality"] = result(0.5 * (1 - 2 * abs(light - 0.5)) + 0.5 * min(1, edge / 0.08),
                                             "luma_edge_proxy", {**evidence, "luma": light, "edge_strength": edge})
    return scores


def checklist_result(checks, method):
    items = [item for key in CHECKS for item in checks[key]]
    if any(item["observed"] is None for item in items):
        return result(None, method, checks, "needs_review")
    passed = sum(item["observed"] == (key == "must_include") for key in CHECKS for item in checks[key])
    return result(passed / len(items), method, checks)


def color_fractions(frames):
    fractions = []
    (r_min, r_margin), (g_min, g_margin), (b_min, b_margin) = COLOR_THRESHOLDS
    for frame in frames:
        counts = [0, 0, 0]
        for r, g, b in zip(frame[::3], frame[1::3], frame[2::3]):
            counts[0] += r >= r_min and r - max(g, b) >= r_margin
            counts[1] += g >= g_min and g - max(r, b) >= g_margin
            counts[2] += b >= b_min and b - max(r, g) >= b_margin
        fractions.append([value / (WIDTH * HEIGHT) for value in counts])
    return fractions


def color_check(frames, batches=None):
    fractions = batches.color_fractions(frames, COLOR_THRESHOLDS) if batches else color_fractions(frames)
    include = []
    for index, (start, end, channel) in enumerate(((0.5, 1.5, 0), (2.5, 3.5, 2))):
        window = fractions[int(start * FPS):int(end * FPS) + 1]
        expected = int((end - start) * FPS) + 1
        coverage = min((frame[channel] for frame in window), default=0)
        include.append({"check": COLOR_CHECKS["must_include"][index],
                        "observed": len(window) == expected and coverage >= 0.95,
                        "time_s": [start, end], "min_coverage": coverage, "sampled_frames": len(window)})
    green = [row[1] for row in fractions]
    peak = max(green)
    return checklist_result({"must_include": include, "must_avoid": [{"check": COLOR_CHECKS["must_avoid"][0],
        "observed": peak >= 0.05, "time_s": green.index(peak) / FPS, "peak_coverage": peak}]}, "color_sequence_v1")


def judged(path, prompt, config, sha256, duration):
    method = "vlm_checklist_v1"
    try:
        raw = load_json(path)
        if (not exact_fields(raw, "prompt_id video_sha256 dimension scoring_model scoring_prompt_version checkpoints")
                or raw["prompt_id"] != prompt["id"] or raw["video_sha256"] != sha256
                or raw["dimension"] != prompt["dimension"] or raw["scoring_model"] != config["scoring_model"]
                or raw["scoring_prompt_version"] != config["scoring_prompt_version"]):
            raise ValueError("裁判结果的题号、视频哈希、维度、模型或版本不匹配")
        checks = raw["checkpoints"]
        if not exact_fields(checks, "must_include must_avoid"):
            raise ValueError("裁判结果须包含两张清单")
        for key in CHECKS:
            items = checks[key]
            expected = prompt["checkpoints"][key]
            if not isinstance(items, list) or len(items) != len(expected):
                raise ValueError(f"{key} 条数与原题不匹配")
            for item, check in zip(items, expected):
                if (not exact_fields(item, "check observed time_s note") or item["check"] != check
                        or not nonempty(item["note"])):
                    raise ValueError(f"{key} 判据文字或证据无效")
                observed, when = item["observed"], item["time_s"]
                if not ((observed is None and when is None) or (type(observed) is bool
                        and type(when) in (int, float) and 0 <= when <= duration)):
                    raise ValueError(f"{key} 的 observed 或 time_s 无效")
        return checklist_result(checks, method)
    except (ValueError, OSError) as exc:
        return result(0, method, {"error": str(exc)}, "invalid_format")


def dimensions(value):
    if value == "all":
        return list(DIMENSIONS)
    requested = [part.strip() for part in value.split(",")]
    if any(part not in DIMENSIONS for part in requested):
        raise argparse.ArgumentTypeError(f"维度请用 all 或逗号分隔的 {', '.join(DIMENSIONS)}")
    return list(dict.fromkeys(requested))


def score(args):
    started = time.perf_counter()
    LOG.info("start prompt=%s", args.prompt_id)
    prompts = load_prompts(args.prompts)
    prompt = prompts.get(args.prompt_id)
    if prompt is None:
        raise ValueError(f"未知题目 {args.prompt_id}")
    settings, usage = load_config(args.config, prompt, prompts)
    control = prompt["dimension"] == "text_alignment" and prompt["checkpoints"] == COLOR_CHECKS
    if args.judge_json and (control or prompt["dimension"] not in SEMANTIC or prompt["dimension"] not in args.dims
                           or settings["scoring_model"]["name"] == "offline-pixels"):
        raise ValueError("--judge-json 仅用于已选的语义专项，且配置须填写实际裁判模型")
    path = args.video.resolve(strict=True)
    if not path.is_file():
        raise ValueError("--video 须指向本地视频文件")
    stat = path.stat()
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    sha256 = digest.hexdigest()
    version = ffmpeg_call("ffmpeg", ["-version"]).decode(errors="replace").splitlines()[0].split()[:3]
    settings["scorer"] = {"version": "1", "ffmpeg": " ".join(version), "fps": FPS, "size": [WIDTH, HEIGHT]}
    metrics = {}
    if metrics_path := getattr(args, "metrics_json", None):
        settings["scorer"]["external_metrics"], metrics = load_metrics(metrics_path, sha256, args.dims)
    protocol = fingerprint(settings)
    decode_started = time.perf_counter()
    try:
        duration, frames = extract(path)
    except ValueError as exc:
        usage["decoding_elapsed_seconds"] = round(time.perf_counter() - decode_started, 4)
        scores = {dim: result(0, "video_decode", {"error": str(exc)}, "invalid_video") for dim in args.dims}
    else:
        usage["decoding_elapsed_seconds"] = round(time.perf_counter() - decode_started, 4)
        LOG.info("decoded frames=%s duration=%.3fs elapsed=%.3fs", len(frames), duration,
                 usage["decoding_elapsed_seconds"])
        pixel_dims = set(args.dims) - SEMANTIC - metrics.keys()
        batches = None
        if duration > LONG_CLIP_SECONDS and (pixel_dims or control):
            try:
                from . import pixel_batches as batches
            except ImportError:
                LOG.info("NumPy unavailable; using scalar pixel scoring")
        if pixel_dims:
            grayscale = batches.grayscale(frames) if batches else [gray(frame) for frame in frames]
            scores = objective(grayscale, pixel_dims, batches)
        else:
            scores = {}
        scores.update({dim: result(*item) for dim, item in metrics.items()})
        for dim in set(args.dims) & SEMANTIC:
            if dim == prompt["dimension"] and control:
                scores[dim] = color_check(frames, batches)
            elif dim == prompt["dimension"] and args.judge_json:
                scores[dim] = judged(args.judge_json, prompt, settings, sha256, duration)
            else:
                reason = "需要结构化裁判结果或人工评审" if dim == prompt["dimension"] else "题目的专项双清单属于其他维度"
                scores[dim] = result(None, "human_review", {"reason": reason}, "needs_review")
    if (path.stat().st_size, path.stat().st_mtime_ns) != (stat.st_size, stat.st_mtime_ns):
        raise ValueError("评分期间视频文件发生变化")
    usage["scoring_elapsed_seconds"] = round(time.perf_counter() - started, 4)
    model = args.model.strip()
    if not model:
        raise ValueError("模型名不能为空")
    with database(args.db, write=True) as db:
        db.execute("INSERT INTO runs(model, protocol, config) VALUES(?, ?, ?) ON CONFLICT DO NOTHING",
                   (model, protocol, dump(settings)))
        run_id = db.execute("SELECT id FROM runs WHERE model=? AND protocol=?", (model, protocol)).fetchone()[0]
        previous = db.execute("SELECT usage FROM videos WHERE run_id=? AND prompt_id=? AND sha256=?",
                              (run_id, prompt["id"], sha256)).fetchone()
        if previous:
            recorded = json.loads(previous["usage"])
            if usage["elapsed_seconds"] is None:
                usage["elapsed_seconds"] = recorded["elapsed_seconds"]
            for key, value in usage["tokens"].items():
                if value is None:
                    usage["tokens"][key] = recorded["tokens"][key]
        video_id = db.execute("""INSERT INTO videos(run_id,prompt_id,prompt,dimension,path,sha256,size,mtime_ns,usage)
            VALUES(?,?,?,?,?,?,?,?,?) ON CONFLICT(run_id,prompt_id,sha256) DO UPDATE SET
            path=excluded.path,size=excluded.size,mtime_ns=excluded.mtime_ns,usage=excluded.usage RETURNING id""",
            (run_id, prompt["id"], dump(prompt), prompt["dimension"], str(path), sha256, stat.st_size,
             stat.st_mtime_ns, dump(usage))).fetchone()[0]
        db.executemany("""INSERT INTO scores(video_id,dimension,score,status,method,evidence) VALUES(?,?,?,?,?,?)
            ON CONFLICT(video_id,dimension) DO UPDATE SET score=excluded.score,status=excluded.status,
            method=excluded.method,evidence=excluded.evidence
            WHERE excluded.status != 'needs_review' OR scores.status = 'needs_review'""",
            [(video_id, dim, row["score"], row["status"], row["method"], dump(row["evidence"]))
             for dim, row in scores.items()])
        stored = {row["dimension"]: {"score": row["score"], "status": row["status"], "method": row["method"],
                                    "evidence": json.loads(row["evidence"])} for row in db.execute(
                  "SELECT * FROM scores WHERE video_id=?", (video_id,)) if row["dimension"] in args.dims}
    for dimension, row in scores.items():
        if row["status"].startswith("invalid_"):
            LOG.warning("invalid sample video_id=%s dimension=%s reason=%s",
                        video_id, dimension, row["evidence"].get("error"))
    LOG.info("complete video_id=%s elapsed=%.3fs", video_id, time.perf_counter() - started)
    return {"run_id": run_id, "video_id": video_id, "model": model, "protocol": protocol, "prompt_id": prompt["id"],
            "video_sha256": sha256, "config": settings, "usage": usage, "scores": stored}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--video", type=Path, required=True)
    parser.add_argument("--prompt-id", required=True)
    parser.add_argument("--model", default="local")
    parser.add_argument("--dims", type=dimensions, default="all")
    parser.add_argument("--db", type=Path, default=DEFAULT_DB)
    parser.add_argument("--config", type=Path, default=ROOT / "run_config.json")
    parser.add_argument("--prompts", type=Path, default=ROOT / "prompts.json")
    parser.add_argument("--judge-json", type=Path)
    parser.add_argument("--metrics-json", type=Path)
    args = parser.parse_args()
    configure_logging()
    try:
        output = score(args)
    except (OSError, RuntimeError, ValueError, sqlite3.Error) as exc:
        LOG.error("score failed: %s", exc)
        parser.exit(2, f"评分失败：{exc}\n")
    print(json.dumps(output, ensure_ascii=True, indent=2, allow_nan=False))
    return 2 if any(row["status"].startswith("invalid_") for row in output["scores"].values()) else 0


if __name__ == "__main__":
    sys.exit(main())
