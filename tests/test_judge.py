import json
import unittest
from pathlib import Path
from unittest.mock import patch

from vlm_eval.judge import GeminiJudge, JudgeError, score_clip, validate_scores


def scores(dimensions):
    return {
        key: {"status": "scored", "score": 5, "reason": "结果符合预期", "tags": [],
              "evidence": [{"start_s": 0, "end_s": 1, "observation": "观察到主体持续出现"}]}
        for key in dimensions
    }


def response(result, version="fixture-1"):
    return {"candidates": [{"finishReason": "STOP", "content": {
        "parts": [{"text": json.dumps(result)}]}}], "modelVersion": version}


def pending():
    return {"status": "review", "score": None, "reason": "画面采样不够",
            "tags": [], "evidence": []}


class TestJudging(unittest.TestCase):
    def test_reject_timestamp_outside_video(self):
        result = scores(["motion"])
        result["motion"]["evidence"][0]["end_s"] = 2
        with self.assertRaisesRegex(JudgeError, "时间"):
            validate_scores(result, ["motion"], 1)

    def test_reject_low_score_without_tag(self):
        result = scores(["physics"])
        result["physics"]["score"] = 2
        with self.assertRaisesRegex(JudgeError, "缺陷标签"):
            validate_scores(result, ["physics"], 1)

    def test_absent_audio_depends_on_case_requirements(self):
        class Judge:
            def score(self, case, video, media, dimensions):
                self.dimensions = dimensions
                return scores(dimensions), "fixture", None

        judge = Judge()
        for focus, expected in (("motion", "not_applicable"), ("av_sync", "scored")):
            with self.subTest(focus=focus):
                result, _, _ = score_clip(
                    judge, {"focus": focus}, Path("fake.mp4"), {"duration_s": 1, "has_audio": False}
                )
                self.assertNotIn("av_sync", judge.dimensions)
                self.assertEqual(result["av_sync"]["status"], expected)
                if focus == "av_sync":
                    self.assertEqual(result["av_sync"]["tags"], ["missing_audio"])

    def test_invalid_provider_output_is_retried(self):
        valid = response(scores(["motion"]))
        judge = GeminiJudge("gemini-fixture", "fixture-key")
        with patch.object(Path, "read_bytes", return_value=b"mock video"), \
                patch.object(judge, "_request", side_effect=[{}, valid]) as request:
            result, version, audit = judge.score(
                {"focus": "motion", "prompt": "汽车移动", "check": "观察方向和速度"},
                Path("fake.mp4"), {"duration_s": 1}, ["motion"],
            )
        self.assertEqual(result, scores(["motion"]))
        self.assertEqual(version, "fixture-1")
        self.assertIsNone(audit)
        self.assertEqual(request.call_count, 2)
        media = request.call_args.args[0]["contents"][0]["parts"][0]
        self.assertEqual(media["videoMetadata"]["fps"], 4)

    def test_recheck_sends_only_unresolved_temporal_dimensions(self):
        first = {"identity": scores(["identity"])["identity"], "motion": pending(),
                 "aesthetics": pending()}
        judge = GeminiJudge("gemini-fixture", "fixture-key")
        with patch.object(Path, "read_bytes", return_value=b"mock video"), \
                patch.object(judge, "_request",
                             side_effect=[response(first), response(scores(["motion"]))]) as request:
            result, version, audit = judge.score(
                {"focus": "motion", "prompt": "汽车移动", "check": "观察轨迹"},
                Path("fake.mp4"), {"duration_s": 1}, list(first),
            )
        self.assertEqual(audit, {"dimensions": ["motion"], "fps": 8, "resolved": ["motion"]})
        self.assertEqual(result["motion"]["score"], 5)
        self.assertEqual(result["aesthetics"], pending())
        second_pass = request.call_args.args[0]
        self.assertEqual(second_pass["generationConfig"]["responseJsonSchema"]["required"], ["motion"])
        self.assertEqual(second_pass["contents"][0]["parts"][0]["videoMetadata"]["fps"], 8)

    def test_recheck_different_model_keeps_first_result(self):
        judge = GeminiJudge("gemini-fixture", "fixture-key")
        initial = {"motion": pending()}
        with patch.object(Path, "read_bytes", return_value=b"mock video"), \
                patch.object(judge, "_request", side_effect=[
                    response(initial), response(scores(["motion"]), version="fixture-2")
                ]):
            result, version, audit = judge.score(
                {"focus": "motion", "prompt": "汽车移动", "check": "观察轨迹"},
                Path("fake.mp4"), {"duration_s": 1}, ["motion"],
            )
        self.assertEqual(result, initial)
        self.assertEqual(version, "fixture-1")
        self.assertIn("模型版本", audit["error"])
