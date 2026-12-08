import tempfile
import unittest
from pathlib import Path

from vlm_eval.calibration import calibrate, load_labels, metrics
from vlm_eval.cases import RUBRIC
from vlm_eval.reports import compare, summarize


def run(values):
    rows = []
    for idx, score in enumerate(values):
        item = {"status": "scored", "score": score, "reason": "轨迹中断", "tags": ["jump"],
                "evidence": [{"start_s": 1.0, "end_s": 1.2, "observation": "位置突变"}]}
        empty = {"status": "not_applicable", "score": None, "reason": "不适用",
                 "tags": [], "evidence": []}
        rows.append({"case": {"case_id": f"clip-{idx}"}, "status": "ok", "actual_model": "judge-1",
                     "video_sha256": f"{idx:064x}",
                     "scores": {key: item if key == "motion" else empty for key in RUBRIC}})
    return {"rows": rows, "rubric_version": "1", "judge_version": "1", "judge": "judge",
            "generator": "fixture"}


class TestReports(unittest.TestCase):
    def test_report_groups_by_tag_and_displays_time(self):
        report = "\n".join(summarize(run([2, 1, 4]), 2))
        self.assertIn("运动质量 / jump（2）", report)
        self.assertIn("1.00–1.20s", report)

    def test_regression_excludes_changed_prompt_and_model(self):
        before, after = run([5, 5, 5]), run([2, 2, 2])
        after["rows"][1]["case"]["prompt"] = "变更提示词"
        after["rows"][2]["actual_model"] = "judge-2"
        lines, count = compare(before, after, 1)
        self.assertEqual(count, 1)
        report = "\n".join(lines)
        self.assertIn("用例判据或提示词已变化", report)
        self.assertIn("实际裁判模型版本不同", report)

    def test_fit_bias_uses_only_fit_split(self):
        baseline = run([1, 2, 3, 1, 2, 3])
        labels = [
            ((row["case"]["case_id"], row["video_sha256"], "motion"),
             human, "fit" if idx < 3 else "holdout")
            for idx, (row, human) in enumerate(zip(baseline["rows"], [2, 3, 4, 3, 4, 5]))
        ]
        result = calibrate(baseline, labels)["dimensions"]["motion"]
        self.assertEqual(result["bias"], 1)
        self.assertEqual(result["before"], {"mae": 2, "spearman": 1})
        self.assertEqual(result["after"], {"mae": 1, "spearman": 1})

    def test_split_is_by_case_even_for_different_media(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            labels = Path(tmpdir) / "labels.csv"
            labels.write_text(
                "case_id,video_sha256,dimension,human_score,split\n"
                f"clip,{0:064x},motion,2,fit\nclip,{1:064x},motion,4,holdout\n", encoding="utf-8"
            )
            with self.assertRaisesRegex(ValueError, "不能跨"):
                load_labels(labels)

    def test_spearman_is_null_for_constant_rank(self):
        self.assertEqual(metrics([2, 2, 2], [1, 2, 3])["spearman"], None)
