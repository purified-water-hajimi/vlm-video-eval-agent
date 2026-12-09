"""Badcase grouping and paired regression across evaluation runs."""

import html
import json
from collections import defaultdict
from statistics import mean

from .cases import CATEGORIES, RUBRIC
from .checklist import LABELS


def load_run(path):
    run = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(run, dict) or run.get("format_version") != 1:
        raise ValueError(f"不支持的评测结果：{path.name}")
    if not isinstance(run.get("rows"), list):
        raise ValueError("评测结果缺少 rows 数组")
    keys = set()
    for row in run["rows"]:
        case_id = row["case"]["case_id"]
        if case_id in keys:
            raise ValueError(f"评测结果包含重复用例：{case_id}")
        keys.add(case_id)
    return run


def cell(value):
    return html.escape(str(value)).replace("|", "&#124;").replace("\n", " ").replace("\r", " ")


def write_report(path, lines):
    with path.open("x", encoding="utf-8", newline="\n") as handle:
        handle.write("\n".join(lines) + "\n")


def summarize(run, threshold):
    rows = run["rows"]
    categories = sorted({row["case"].get("category", "general") for row in rows})
    lines = [
        "# 视频评测报告", "",
        f"生成器版本：{cell(run['generator'])}　裁判：{cell(run['judge'])}　"
        f"画风：{'、'.join(CATEGORIES[k][0] for k in categories)}　"
        f"用例：{len(rows)}　评分规则版本：{cell(run['rubric_version'])}　"
        f"裁判流程版本：{cell(run['judge_version'])}", "",
        "| 维度 | 已评分 | 待复审 | 不适用 | 均分 |",
        "| --- | ---: | ---: | ---: | ---: |",
    ]
    groups = defaultdict(list)
    review = []
    errors = []
    questions = bool(run.get("question_settings"))
    for dimension, (title, _, _) in RUBRIC.items():
        items = [(row["case"]["case_id"], row["scores"][dimension])
                 for row in rows if row["status"] == "ok"]
        values = [item["score"] for _, item in items if item["status"] == "scored"]
        for case_id, item in items:
            if item["status"] == "review":
                review.append((case_id, title, item["reason"]))
            if questions and item.get("checks"):
                failed = defaultdict(list)
                for check in item["checks"]:
                    if check["verdict"] == "fail":
                        failed[check["tag"]].append(check)
                for tag, checks in failed.items():
                    groups[dimension, tag].append((case_id, {**item,
                        "reason": "；".join(check["reason"] for check in checks),
                        "evidence": [span for check in checks for span in check["evidence"]]}))
            elif item["status"] == "scored" and item["score"] <= threshold:
                for tag in item["tags"] or ["unclassified"]:
                    groups[dimension, tag].append((case_id, item))
            elif item.get("critical_failure"):
                by_tag = defaultdict(list)
                for rule in item["checks"]:
                    if rule["critical"] and rule["verdict"] == "fail":
                        by_tag[rule["tag"]].append(rule)
                for tag, rules in by_tag.items():
                    detail = {**item, "reason": "；".join(rule["reason"] for rule in rules),
                              "evidence": [span for rule in rules for span in rule["evidence"]]}
                    groups[dimension, tag].append((case_id, detail))
        score = f"{mean(values):.2f}" if values else "—"
        lines.append(
            f"| {title} | {len(values)} | {sum(i['status'] == 'review' for _, i in items)} | "
            f"{sum(i['status'] == 'not_applicable' for _, i in items)} | {score} |"
        )
    for row in rows:
        if row["status"] == "error":
            errors.append((row["case"]["case_id"], row["error"]))

    group_label = "确认的逐项缺陷或低分" if questions else f"≤ {threshold} 分或已证实的关键失败"
    lines += ["", f"## Badcase 分组（{group_label}）", "",
              f"{len({case_id for entries in groups.values() for case_id, _ in entries})} 个用例，"
              f"{len(groups)} 个缺陷组，{sum(map(len, groups.values()))} 条标签命中。"
              "同一用例可以进入多个组。"]
    for (dimension, tag), entries in sorted(groups.items(), key=lambda x: (-len(x[1]), x[0])):
        lines += ["", f"### {RUBRIC[dimension][0]} / {cell(tag)}（{len(entries)}）", ""]
        for case_id, item in sorted(entries, key=lambda x: (x[1]["score"] or 6, x[0])):
            evidence = "；".join(
                f"{e['start_s']:.2f}–{e['end_s']:.2f}s {cell(e['observation'])}"
                for e in item["evidence"]
            )
            score = f"{item['score']}/5" if item["score"] is not None else "维度待复审"
            lines.append(f"- {cell(case_id)} · {score} · {cell(item['reason'])} · {evidence}")
    check_rows = [
        (row["case"]["case_id"], dimension, item)
        for row in rows if row["status"] == "ok"
        for dimension, item in row["scores"].items() if item.get("checks")
    ]
    if check_rows:
        lines += ["", "## 专项判据明细", ""]
        for case_id, dimension, item in check_rows:
            coverage = item["coverage"]
            limit = " · 有关键项失败" if item["critical_failure"] else ""
            lines += [f"### {cell(case_id)} · {RUBRIC[dimension][0]} · 已判定权重 "
                      f"{coverage['rated']}/{coverage['total']}{limit}", ""]
            for check in item["checks"]:
                critical = " · 关键项" if check["critical"] else ""
                timecodes = "；".join(f"{span['start_s']:.2f}–{span['end_s']:.2f}s "
                                    f"{cell(span['observation'])}" for span in check["evidence"])
                lines.append(f"- {cell(check['id'])} · {LABELS[check['verdict']]} · "
                             f"权重 {check['weight']}{critical} · {cell(check['reason'])}"
                             + (f" · {timecodes}" if timecodes else ""))
            lines.append("")
    traces = [(row["case"]["case_id"], row["recheck"]) for row in rows
              if (row.get("recheck") or {}).get("protocol")]
    if traces:
        lines += ["", "## 问答及复核记录", ""]
        answers = {"pass": "是", "fail": "否", "review": "证据不足"}
        for case_id, trace in traces:
            lines += [f"### {cell(case_id)}", ""]
            for step in trace["rounds"]:
                result = f" · {cell(step['error'])}" if step.get("error") else ""
                sampling = step.get("sampling", {})
                frames = sampling.get("frames", [])
                timing = "，".join(f"{frame['s']:.3f}s {frame['kind']}" for frame in frames)
                if sampling.get("fps"):
                    timing = f"原生视频 {sampling['fps']}fps"
                lines.append(f"- {cell(step['stage'])} · {cell(step.get('actual_model', step['model']))}"
                             + (f" · {timing}" if timing else "") + result)
            for key, votes in trace["questions"].items():
                if len(votes) > 1:
                    lines.append(f"- {cell(key)} · {' / '.join(answers[vote['verdict']] for vote in votes)}")
            if trace.get("description_error"):
                lines.append(f"- 观察描述失败 · {cell(trace['description_error'])}")
    lines += ["", f"## 待复审（{len(review)}）", ""]
    lines += [f"- {cell(case_id)} · {title} · {cell(reason)}" for case_id, title, reason in review]
    lines += ["", f"## 处理失败（{len(errors)}）", ""]
    lines += [f"- {cell(case_id)} · {cell(error)}" for case_id, error in errors]
    if waiting := [row["case"]["case_id"] for row in rows if row["status"] == "ready"]:
        lines += ["", f"## 已生成视频、待评分（{len(waiting)}）", ""]
        if run.get("evaluation_error"):
            lines.append(f"评分未启动 · {cell(run['evaluation_error'])}")
        lines += [f"- {cell(case_id)}.mp4" for case_id in waiting]
    return lines


def align_checks(run, human_checks):
    counts = defaultdict(lambda: {"agree": 0, "false_pass": 0, "false_fail": 0, "undecided": 0})
    for row in run["rows"]:
        items = [(key, check) for key, item in row.get("scores", {}).items() for check in item.get("checks", [])]
        if not items:
            continue
        labels = human_checks(row)
        for dimension, check in items:
            human, machine = labels.get(check["id"]), check["verdict"]
            if human not in ("pass", "fail"):
                continue
            bucket = counts[dimension]
            if machine == human:
                bucket["agree"] += 1
            elif machine == "pass":
                bucket["false_pass"] += 1
            elif machine == "fail":
                bucket["false_fail"] += 1
            else:
                bucket["undecided"] += 1
    if not counts:
        return []
    lines = ["", "## 判据与人工标注的一致性", "", "仅统计已标注通过或不通过的人工判据。", "",
             "| 维度 | 一致 | 漏判缺陷 | 错判缺陷 | 机器未明确判定 |", "| --- | ---: | ---: | ---: | ---: |"]
    for dimension, stats in counts.items():
        lines.append(f"| {RUBRIC[dimension][0]} | " + " | ".join(str(value) for value in stats.values()) + " |")
    return lines


def compare(baseline, candidate, min_drop):
    if not all(run.get("evaluated", True) for run in (baseline, candidate)):
        raise ValueError("请比较已经完成评分的记录")
    for key in ("rubric_version", "judge_version", "judge", "recheck", "provider", "backend",
                "audio_supported", "question_settings"):
        if baseline.get(key) != candidate.get(key):
            raise ValueError(f"两次评测的 {key} 不同，无法直接比较")
    before = {r["case"]["case_id"]: r for r in baseline["rows"]}
    after = {r["case"]["case_id"]: r for r in candidate["rows"]}
    differences = defaultdict(list)
    drops = []
    skipped = []
    coverage = []
    for case_id in sorted(before.keys() | after.keys()):
        old, new = before.get(case_id), after.get(case_id)
        if not old or not new:
            skipped.append((case_id, "其中一个版本缺少用例"))
            continue
        old_case, new_case = old["case"], new["case"]
        if old_case.get("category", "general") != new_case.get("category", "general"):
            skipped.append((case_id, "画风分类已变化"))
            continue
        if ({"category": "general", **old_case} != {"category": "general", **new_case}):
            skipped.append((case_id, "用例判据或提示词已变化"))
            continue
        if old["status"] != "ok" or new["status"] != "ok":
            skipped.append((case_id, "至少一版评测失败"))
            continue
        if old["actual_model"] != new["actual_model"]:
            skipped.append((case_id, "实际裁判模型版本不同"))
            continue
        for key, (title, _, _) in RUBRIC.items():
            b, c = old["scores"][key], new["scores"][key]
            if b["status"] != c["status"]:
                coverage.append((case_id, title, b["status"], c["status"]))
            if b["score"] is None or c["score"] is None:
                continue
            delta = c["score"] - b["score"]
            differences[key].append(delta)
            if delta <= -min_drop:
                drops.append((delta, case_id, title, b["score"], c["score"], c["reason"]))

    lines = ["# 版本回归报告", "",
             f"基线：{cell(baseline['generator'])} → 候选：{cell(candidate['generator'])}。"
             f"仅对同一用例、同一实际裁判版本的有效分数配对。下降至少 {min_drop} 分计为回归。", "",
             "| 维度 | 有效配对 | 候选减基线均值 |", "| --- | ---: | ---: |"]
    for key, (title, _, _) in RUBRIC.items():
        values = differences.get(key, [])
        score = f"{mean(values):+.2f}" if values else "—"
        lines.append(f"| {title} | {len(values)} | {score} |")
    lines += ["", f"## 回归项（{len(drops)}）", ""]
    for _, case_id, title, old, new, reason in sorted(drops):
        lines.append(f"- {cell(case_id)} · {title} · {old} → {new} · {cell(reason)}")
    lines += ["", f"## 评分覆盖变化（{len(coverage)}）", ""]
    for case_id, title, old, new in coverage:
        lines.append(f"- {cell(case_id)} · {title} · {old} → {new}")
    lines += ["", f"## 未配对用例（{len(skipped)}）", ""]
    lines += [f"- {cell(case_id)} · {reason}" for case_id, reason in skipped]
    return lines, len(drops)
