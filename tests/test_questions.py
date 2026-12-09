import json
import shutil
import subprocess
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from vlm_eval.providers import make_judge
from vlm_eval.questions import QuestionJudge, grounded_votes
from vlm_eval.sampling import sampled_images, scan_changes, select_frames

CASE = {"case_id": "test-motion", "focus": "motion", "prompt": "小车沿直线移动", "check": "小车全程向右"}
SPAN = {"start_s": 1, "end_s": 1.1, "observation": "小车向右移动"}


def gemini_model(name):
    return make_judge("gemini", name, base_url="http://127.0.0.1:5544")


def gemini_response(data, version):
    return {"candidates": [{"finishReason": "STOP", "content": {"parts": [{"text": json.dumps(data)}]}}],
            "modelVersion": version}


def reply(payload, version, outcomes):
    keys = payload["generationConfig"]["responseJsonSchema"]["required"]
    result = {}
    for key in keys:
        answer = outcomes.get(key, "yes")
        result[key] = {"answer": answer, "reason": "可观察证据", "tag": "jump" if answer == "no" else None,
                       "evidence": [] if answer == "unknown" else [SPAN]}
    return gemini_response(result, version)


class QuestionsTests(unittest.TestCase):
    def test_split_votes_call_second_model_only_for_disputed_question(self):
        primary = gemini_model("primary")
        reviewer = gemini_model("reviewer")
        key = "motion/qa_motion_case_focus"
        with patch.object(Path, "read_bytes", return_value=b"mp4"), \
             patch.object(primary, "_request", side_effect=[
                 gemini_response({name: {"answer": "no" if name == key else "yes", "reason": "观察",
                                         "tag": "jump" if name == key else None, "evidence": [SPAN]}
                     for name in ("motion/qa_motion_1", "motion/qa_motion_2", key)}, "primary-v1"),
                 gemini_response({key: {"answer": "yes", "reason": "观察", "tag": None,
                                        "evidence": [SPAN]}}, "primary-v1"),
             ]) as initial, \
             patch.object(reviewer, "_request", side_effect=lambda data: reply(data, "reviewer-v1", {})) as second:
            result, version, audit = QuestionJudge(primary, reviewer).score(
                CASE, Path("video.mp4"), {"duration_s": 6}, ["motion"])
        self.assertEqual(version, "primary-v1")
        self.assertEqual(initial.call_count, 2)
        self.assertEqual(second.call_count, 1)
        self.assertEqual(audit["rounds"][-1]["question_ids"], [key])
        self.assertEqual(result["motion"]["status"], "review")
        self.assertFalse(result["motion"]["critical_failure"])
        self.assertEqual([item["verdict"] for item in audit["questions"][key]], ["fail", "pass", "pass"])

    def test_three_negative_votes_need_corresponding_evidence(self):
        failure = {"verdict": "fail", "reason": "可复核异常", "tag": "jump", "evidence": [SPAN]}
        self.assertEqual(grounded_votes([failure] * 3), failure)
        elsewhere = {**failure, "evidence": [{**SPAN, "start_s": 4, "end_s": 4.3}]}
        self.assertEqual(grounded_votes([failure, failure, elsewhere])["verdict"], "review")

    def test_all_votes_checks_initial_passes_twice_more(self):
        primary = gemini_model("primary")
        with patch.object(Path, "read_bytes", return_value=b"mp4"), \
             patch.object(primary, "_request", side_effect=lambda data: reply(data, "vision-v1", {})) as requests:
            result, _, audit = QuestionJudge(primary, all_votes=True).score(
                CASE, Path("video.mp4"), {"duration_s": 6}, ["motion"])
        self.assertEqual(requests.call_count, 3)
        self.assertEqual(result["motion"]["score"], 5)
        self.assertTrue(all(len(items) == 3 for items in audit["questions"].values()))

    def test_text_interpretation_uses_only_timestamped_description(self):
        primary = gemini_model("primary")
        interpreter = gemini_model("text-model")
        with patch.object(Path, "read_bytes", return_value=b"mp4"), \
             patch.object(primary, "_request", return_value=gemini_response({"observations": [SPAN]}, "vision-v1")), \
             patch.object(interpreter, "_request", side_effect=lambda data: reply(data, "text-v1", {})) as text:
            result, version, audit = QuestionJudge(primary, interpreter=interpreter).score(
                CASE, Path("video.mp4"), {"duration_s": 6}, ["instruction"])
        parts = text.call_args.args[0]["contents"][0]["parts"]
        self.assertEqual(len(parts), 1)
        self.assertIn(SPAN["observation"], parts[0]["text"])
        self.assertEqual(result["instruction"]["score"], 5)
        self.assertEqual(version, "vision-v1")
        self.assertEqual([step["stage"] for step in audit["rounds"]], ["describe", "text_judge"])

    @unittest.skipUnless(shutil.which("ffmpeg"), "requires FFmpeg")
    def test_detects_local_flash_that_uniform_two_fps_misses(self):
        with TemporaryDirectory() as folder:
            video = Path(folder) / "flash.mp4"
            subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=gray:s=320x180:r=24:d=6",
                            "-vf", "drawbox=x=146:y=82:w=26:h=22:color=white:t=fill:enable='between(t,2.18,2.29)'",
                            "-c:v", "libx264", "-threads", "1", str(video)], check=True, capture_output=True)
            changes = scan_changes(video)
            _, timeline = sampled_images(video, select_frames(changes))
        self.assertFalse(any(2.18 <= index / 2 <= 2.29 for index in range(12)))
        self.assertTrue(any(2.18 <= item["s"] <= 2.29 and item["kind"] == "变化点" for item in timeline), timeline)
        self.assertLessEqual(len(timeline), 12)
        self.assertEqual([item["s"] for item in timeline], sorted(item["s"] for item in timeline))
