"""Command line entry point for the evaluation pipeline."""

import argparse
import hashlib
import logging
import os
import time
from pathlib import Path

from benchmark.activity import configure_logging

from .calibration import calibrate, export_labels, load_labels
from .cases import CHECKLIST_VERSION, RUBRIC_VERSION, load_cases, write_json
from .judge import JUDGE_VERSION, probe, score_clip
from .providers import make_judge, verify_vision
from .questions import QuestionJudge
from .reports import compare, load_run, summarize, write_report

LOG = logging.getLogger("video_eval.vlm_eval")


def evaluate(cases, videos, judge, generator, progress=None):
    rows = []
    for case in cases:
        started = time.perf_counter()
        LOG.info("start video evaluation")
        video = videos / f"{case['case_id']}.mp4"
        row = {"case": case, "video": str(video.resolve())}
        try:
            media = probe(video)
            row["video_sha256"] = hashlib.sha256(video.read_bytes()).hexdigest()
            scores, actual_model, recheck = score_clip(judge, case, video, media)
            row.update(status="ok", media=media, scores=scores, actual_model=actual_model)
            if recheck is not None:
                row["recheck"] = recheck
        except (OSError, ValueError) as exc:
            row.update(status="error", error=str(exc))
            LOG.warning("video evaluation failed elapsed=%.3fs reason=%s", time.perf_counter() - started, exc)
        else:
            LOG.info("complete video evaluation elapsed=%.3fs", time.perf_counter() - started)
        rows.append(row)
        if progress:
            progress(len(rows), len(cases))
    version = CHECKLIST_VERSION if any(case.get("criteria") for case in cases) else RUBRIC_VERSION
    result = {"format_version": 1, "rubric_version": version,
            "judge_version": JUDGE_VERSION, "judge": judge.name,
            "recheck": getattr(judge, "recheck", False),
            "generator": generator, "rows": rows}
    if hasattr(judge, "provider"):
        result.update(provider=judge.provider, backend=judge.backend,
                      audio_supported=getattr(judge, "audio_supported", True))
    if getattr(judge, "question_settings", None):
        result["question_settings"] = judge.question_settings
        result["judge_version"] = judge.question_settings["version"]
    return result


def run_live(args):
    cases = load_cases(args.cases)
    if args.output.exists():
        raise ValueError(f"结果文件已存在：{args.output}")
    env_names = [args.api_key_env] if args.api_key_env else {
        "gemini": ["GEMINI_API_KEY", "GOOGLE_API_KEY"],
        "chat-frames": ["OPENAI_API_KEY"],
        "chat-video": ["DASHSCOPE_API_KEY", "OPENAI_API_KEY"],
        "codex-cli": [],
    }[args.provider]
    key = next((os.environ[name] for name in env_names if os.environ.get(name)), "")
    judge = make_judge(args.provider, args.model, key, base_url=args.base_url,
                       recheck=not args.no_recheck, audio=args.audio)
    if args.questions or args.review_model or args.text_model or args.all_votes:
        def alternate(model):
            return make_judge(args.provider, model, key, base_url=args.base_url,
                              audio=args.audio) if model else None

        judge = QuestionJudge(judge, alternate(args.review_model), alternate(args.text_model), all_votes=args.all_votes)
    verify_vision(judge)
    result = evaluate(cases, args.videos, judge, args.generator)
    write_json(args.output, result)
    failed = sum(row["status"] != "ok" for row in result["rows"])
    print(f"{len(result['rows']) - failed}/{len(result['rows'])} 个视频返回评测结果 → {args.output}")
    return 2 if failed else 0


def report_run(args):
    write_report(args.output, summarize(load_run(args.run), args.threshold))
    print(f"评测报告 → {args.output}")
    return 0


def compare_runs(args):
    lines, drops = compare(load_run(args.baseline), load_run(args.candidate), args.min_drop)
    write_report(args.output, lines)
    print(f"{drops} 个回归项 → {args.output}")
    return 3 if drops and args.fail_on_regression else 0


def create_label_template(args):
    export_labels(load_run(args.run), args.output)
    print(f"人评模板 → {args.output}")
    return 0


def calibrate_run(args):
    write_json(args.output, calibrate(load_run(args.run), load_labels(args.labels)))
    print(f"人评校准结果 → {args.output}")
    return 0


def demo_run(args):
    from .demo import run_demo

    regressions = run_demo(args.output, evaluate)
    print(f"本地闪光/提示音实验检测到 {regressions} 个预设回归 → {args.output}")
    return 0


def benchmark_run(args):
    from .benchmark import build_suite

    measured = build_suite(args.output, evaluate)
    for key, item in measured.items():
        print(f"{key}: 月牙 {item['moon_s']:.2f}s / 星星 {item['star_s']:.2f}s "
              f"/ 音画偏差 {item['offset_ms']}ms")
    return 0


def gui_run(args):
    from .gui import serve

    serve(args.storage, args.port, evaluate, launch=not args.no_browser, benchmark_db=args.benchmark_db)
    return 0


def main():
    from .alignment import add_cli

    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    live = commands.add_parser("evaluate", help="用所选模型评测已有视频")
    live.add_argument("cases", type=Path)
    live.add_argument("videos", type=Path)
    live.add_argument("output", type=Path)
    live.add_argument("--model", required=True)
    live.add_argument("--provider", choices=("gemini", "chat-frames", "chat-video", "codex-cli"),
                      default="gemini")
    live.add_argument("--base-url", default="")
    live.add_argument("--api-key-env", help="读取 API Key 的环境变量名称")
    live.add_argument("--audio", action="store_true", help="兼容视频接口的模型支持音频理解")
    live.add_argument("--generator", required=True, help="被评测的视频生成器或版本标签")
    live.add_argument("--no-recheck", action="store_true", help="关闭高帧率复核")
    live.add_argument("--questions", action="store_true", help="使用重点采样、逐项问答与选择性三轮复核")
    live.add_argument("--all-votes", action="store_true", help="以问答模式评测，每条判据都运行三次")
    live.add_argument("--review-model", help="问答分歧时复判，同一服务的视觉模型 ID")
    live.add_argument("--text-model", help="根据视觉观察描述复核指令遵循，同一服务的文本模型 ID")
    live.set_defaults(handler=run_live)

    report = commands.add_parser("report", help="按维度和标签汇总 badcase")
    report.add_argument("run", type=Path)
    report.add_argument("output", type=Path)
    report.add_argument("--threshold", type=int, choices=range(1, 6), default=2)
    report.set_defaults(handler=report_run)

    regression = commands.add_parser("compare", help="配对比较基线与候选两次评测")
    regression.add_argument("baseline", type=Path)
    regression.add_argument("candidate", type=Path)
    regression.add_argument("output", type=Path)
    regression.add_argument("--min-drop", type=int, choices=range(1, 5), default=1)
    regression.add_argument("--fail-on-regression", action="store_true")
    regression.set_defaults(handler=compare_runs)

    labels = commands.add_parser("export-labels", help="导出不含裁判分数的人评模板")
    labels.add_argument("run", type=Path)
    labels.add_argument("output", type=Path)
    labels.set_defaults(handler=create_label_template)

    calibration = commands.add_parser("calibrate", help="拟合维度偏差并报告留出集对齐情况")
    calibration.add_argument("run", type=Path)
    calibration.add_argument("labels", type=Path)
    calibration.add_argument("output", type=Path)
    calibration.set_defaults(handler=calibrate_run)

    demo = commands.add_parser("demo", help="生成可控视频并运行离线音画同步实验")
    demo.add_argument("output", type=Path)
    demo.set_defaults(handler=demo_run)

    challenge = commands.add_parser("challenge", help="生成月球邮局短片和独立测量报告")
    challenge.add_argument("output", type=Path, nargs="?", default=Path("runs/workspace/challenge-cartoon"))
    challenge.set_defaults(handler=benchmark_run)

    gui = commands.add_parser("gui", help="启动本地黑白评测工作台")
    gui.add_argument("--port", type=int, default=8765)
    gui.add_argument("--storage", type=Path, default=Path("runs/workspace"))
    gui.add_argument("--no-browser", action="store_true")
    gui.add_argument("--benchmark-db", type=Path, help="用于人评对照的 Benchmark 数据库")
    gui.set_defaults(handler=gui_run)

    add_cli(commands)
    args = parser.parse_args()
    configure_logging()
    started = time.perf_counter()
    LOG.info("start command=%s", args.handler.__name__)
    try:
        result = args.handler(args)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        LOG.error("command failed elapsed=%.3fs reason=%s", time.perf_counter() - started, exc)
        parser.exit(2, f"{exc}\n")
    LOG.info("complete command=%s elapsed=%.3fs", args.handler.__name__, time.perf_counter() - started)
    return result


if __name__ == "__main__":
    raise SystemExit(main())
