"""Command line entry point for the evaluation pipeline."""

import argparse
import hashlib
import os
from pathlib import Path

from .cases import RUBRIC_VERSION, load_cases, write_json
from .judge import JUDGE_VERSION, GeminiJudge, JudgeError, probe, score_clip


def evaluate(cases, videos, judge, generator):
    rows = []
    for case in cases:
        video = videos / f"{case['case_id']}.mp4"
        row = {"case": case, "video": str(video.resolve())}
        try:
            media = probe(video)
            row["video_sha256"] = hashlib.sha256(video.read_bytes()).hexdigest()
            scores, actual_model = score_clip(judge, case, video, media)
            row.update(status="ok", media=media, scores=scores, actual_model=actual_model)
        except (OSError, ValueError) as exc:
            row.update(status="error", error=str(exc))
        rows.append(row)
    return {"format_version": 1, "rubric_version": RUBRIC_VERSION,
            "judge_version": JUDGE_VERSION, "judge": judge.name,
            "generator": generator, "rows": rows}


def run_live(args):
    cases = load_cases(args.cases)
    if args.output.exists():
        raise ValueError(f"结果文件已存在：{args.output}")
    api_key = os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")
    if not api_key:
        raise JudgeError("请通过环境变量 GEMINI_API_KEY 提供 Gemini API 凭据")
    result = evaluate(cases, args.videos, GeminiJudge(args.model, api_key), args.generator)
    write_json(args.output, result)
    failed = sum(row["status"] != "ok" for row in result["rows"])
    print(f"{len(result['rows']) - failed}/{len(result['rows'])} 个视频返回评测结果 → {args.output}")
    return 2 if failed else 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    live = commands.add_parser("evaluate", help="用 Gemini 评测已有视频")
    live.add_argument("cases", type=Path)
    live.add_argument("videos", type=Path)
    live.add_argument("output", type=Path)
    live.add_argument("--model", required=True)
    live.add_argument("--generator", required=True, help="被评测的视频生成器或版本标签")
    live.set_defaults(handler=run_live)
    args = parser.parse_args()
    try:
        return args.handler(args)
    except (OSError, ValueError) as exc:
        parser.exit(2, f"{exc}\n")


if __name__ == "__main__":
    raise SystemExit(main())
