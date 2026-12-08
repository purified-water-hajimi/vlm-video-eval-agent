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
                return scores(dimensions), "fixture"

        judge = Judge()
        for focus, expected in (("motion", "not_applicable"), ("av_sync", "scored")):
            with self.subTest(focus=focus):
                result, _ = score_clip(
                    judge, {"focus": focus}, Path("fake.mp4"), {"duration_s": 1, "has_audio": False}
                )
                self.assertNotIn("av_sync", judge.dimensions)
                self.assertEqual(result["av_sync"]["status"], expected)
                if focus == "av_sync":
                    self.assertEqual(result["av_sync"]["tags"], ["missing_audio"])

    def test_invalid_provider_output_is_retried(self):
        import json

        valid = {"candidates": [{"finishReason": "STOP", "content": {
            "parts": [{"text": json.dumps(scores(["motion"]))}]}}], "modelVersion": "fixture-1"}
        judge = GeminiJudge("gemini-fixture", "fixture-key")
        with patch.object(Path, "read_bytes", return_value=b"mock video"), \
                patch.object(judge, "_request", side_effect=[{}, valid]) as request:
            result, version = judge.score(
                {"focus": "motion", "prompt": "汽车移动", "check": "观察方向和速度"},
                Path("fake.mp4"), {"duration_s": 1}, ["motion"],
            )
        self.assertEqual(result, scores(["motion"]))
        self.assertEqual(version, "fixture-1")
        self.assertEqual(request.call_count, 2)
        media = request.call_args.args[0]["contents"][0]["parts"][0]
        self.assertEqual(media["videoMetadata"]["fps"], 4)
