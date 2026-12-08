"""Cover auditable scoring rules and backward-compatible model responses."""

import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from vlm_eval.benchmark import CASE
from vlm_eval.cases import validate_cases
from vlm_eval.checklist import rules_for, score_rules
from vlm_eval.gui import Workspace, builtin_cases
from vlm_eval.judge import GeminiJudge, prompt_for, score_clip
from vlm_eval.reports import summarize

EVIDENCE = [{"start_s": 1.0, "end_s": 2.0, "observation": "观察接触后印记出现"}]


def answer(verdict="pass", tag=None):
    return {"verdict": verdict, "tag": tag, "reason": "有对应的观察或复审理由",
            "evidence": [] if verdict == "review" else EVIDENCE}


class ChecklistTests(unittest.TestCase):
    def setUp(self):
        self.rules = rules_for(CASE, "instruction")

    def test_key_failure_caps_score_and_survives_in_report_fields(self):
        result = score_rules("instruction", self.rules,
                             {"order": answer("fail", "wrong_order"), "marks": answer()}, 3)
        self.assertEqual(result["score"], 2)
        self.assertTrue(result["critical_failure"])
        self.assertEqual(result["tags"], ["wrong_order"])
        self.assertEqual(result["coverage"], {"rated": 5, "total": 5})

    def test_partial_pass_is_weighted(self):
        result = score_rules("instruction", self.rules,
                             {"order": answer(), "marks": answer("partial", "missing_requirement")}, 3)
        self.assertEqual(result["score"], 4)
        self.assertFalse(result["critical_failure"])

    def test_insufficient_evidence_keeps_dimension_unscored(self):
        result = score_rules("instruction", self.rules,
                             {"order": answer("review"), "marks": answer()}, 3)
        self.assertIsNone(result["score"])
        self.assertEqual(result["coverage"], {"rated": 2, "total": 5})
        self.assertEqual(result["checks"][1]["verdict"], "pass")

    def test_confirmed_critical_defect_is_reported_when_dimension_has_a_pending_item(self):
        result = score_rules("instruction", self.rules,
                             {"order": answer("fail", "wrong_order"), "marks": answer("review")}, 3)
        other = {"status": "not_applicable", "score": None}
        scores = {key: other for key in ("identity", "motion", "physics", "aesthetics", "av_sync")}
        report = summarize({"rows": [{"status": "ok", "case": CASE,
                                      "scores": {**scores, "instruction": result}}],
                            "generator": "fixture", "judge": "fixture",
                            "rubric_version": "2", "judge_version": "2"}, 2)
        self.assertIsNone(result["score"])
        self.assertTrue(result["critical_failure"])
        self.assertIn("wrong_order（1）", "\n".join(report))

    def test_rule_validation_rejects_duplicate_or_boolean_weight(self):
        for bad in (self.rules * 2, [{**self.rules[0], "weight": True}]):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                validate_cases([{**CASE, "criteria": bad}])

    def test_cartoon_category_selects_special_case_and_informs_scoring(self):
        cartoons = builtin_cases("cartoon")
        self.assertEqual(cartoons[0]["case_id"], "moon-post-octopus")
        self.assertEqual(len(cartoons[0]["criteria"]), 12)
        self.assertTrue(all(case["category"] == "cartoon" for case in cartoons))
        guide = prompt_for(CASE, {"duration_s": 6.5}, ["aesthetics"], "测试画面")
        self.assertIn("画风分类 卡通风", guide)
        self.assertIn("允许有意的夸张和弹性", guide)

    def test_selected_category_is_saved_in_uploaded_case_metadata(self):
        with TemporaryDirectory() as folder:
            space = Workspace(Path(folder), None)
            general = builtin_cases("general")[0]
            ident = space.prepare([general], "demo-version", "cartoon")
            with (Path(folder) / ident / "cases.json").open(encoding="utf-8") as handle:
                stored = json.load(handle)[0]
            self.assertEqual(stored["category"], "cartoon")
            self.assertEqual(stored["prompt"], general["prompt"])

    def test_model_returns_findings_while_code_owns_score(self):
        raw = {"instruction": {"order": answer("fail", "wrong_order"), "marks": answer()}}
        response = {"candidates": [{"finishReason": "STOP", "content": {
            "parts": [{"text": json.dumps(raw, ensure_ascii=False)}]}}], "modelVersion": "fixture"}
        judge = GeminiJudge("gemini-fixture", "dummy")
        with patch.object(Path, "read_bytes", return_value=b"mock video"), \
                patch.object(judge, "_request", return_value=response) as request:
            result, model, audit = judge.score(CASE, Path("case.mp4"), {"duration_s": 3}, ["instruction"])
        self.assertEqual(result["instruction"]["score"], 2)
        schema = request.call_args.args[0]["generationConfig"]["responseJsonSchema"]
        self.assertEqual(schema["properties"]["instruction"]["required"], ["order", "marks"])
        self.assertEqual(model, "fixture")
        self.assertIsNone(audit)

    def test_frames_only_cannot_score_audio_and_missing_audio_is_objective(self):
        class OfflineFrames:
            audio_supported = False

            def score(self, case, video, media, dimensions):
                return {k: {"status": "review", "score": None, "reason": "mock",
                            "tags": [], "evidence": []} for k in dimensions}, "fixture", None

        review, _, _ = score_clip(OfflineFrames(), CASE, Path("unused"), {"duration_s": 3, "has_audio": True})
        self.assertEqual(review["av_sync"]["coverage"]["rated"], 0)
        self.assertIsNone(review["av_sync"]["score"])
        missing, _, _ = score_clip(OfflineFrames(), CASE, Path("unused"), {"duration_s": 3, "has_audio": False})
        self.assertEqual(missing["av_sync"]["tags"], ["missing_audio"])
        self.assertEqual(missing["av_sync"]["score"], 1)
