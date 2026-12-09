import importlib.util
import json
import shutil
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from vlm_eval.__main__ import evaluate
from vlm_eval.codex_animation import SCENE_SCHEMA, request_scene, validate_scene
from vlm_eval.gui import Workspace
from vlm_eval.reports import load_run


SCENE = {"duration_s": 2, "background": "#122266", "layers": [{
    "shape": "ellipse", "fill": "#EECC33", "geometry": [15, 80, 99, 164], "start": 0, "end": 2,
    "keyframes": [{"t": 0, "dx": 0, "dy": 0}, {"t": 2, "dx": 280, "dy": 0}],
}], "beeps": [{"t": 1, "hz": 600}]}
CASE = {"case_id": "yellow-dot", "focus": "motion", "prompt": "黄色圆点向右移动，在一秒时发出提示音",
        "check": "检查圆点向右移动", "expects_audio": True}


class CodexAnimationTests(unittest.TestCase):
    def test_schema_is_supplied_and_extraneous_fields_are_rejected(self):
        with patch("vlm_eval.codex_animation.run_codex", return_value=json.dumps(SCENE)) as request:
            self.assertEqual(request_scene("codex.exe", "gpt-test", CASE["prompt"]), SCENE)
        self.assertIn(CASE["prompt"], request.call_args.args[2])
        self.assertEqual(request.call_args.kwargs["output_schema"], SCENE_SCHEMA)
        layers = SCENE_SCHEMA["properties"]["layers"]
        self.assertEqual(layers["items"]["properties"]["geometry"]["maxItems"], 48)
        with self.assertRaisesRegex(ValueError, "字段"):
            validate_scene({**SCENE, "command": "untrusted text"})

    @unittest.skipUnless(importlib.util.find_spec("PIL") and shutil.which("ffmpeg") and shutil.which("ffprobe"),
                         "requires optional Pillow and FFmpeg")
    def test_workbench_renders_codex_plan_without_http_endpoint(self):
        with TemporaryDirectory() as folder, \
                patch("vlm_eval.codex_animation.installed_codex", return_value="codex.exe"), \
                patch("vlm_eval.codex_animation.logged_in", return_value=True), \
                patch("vlm_eval.codex_animation.run_codex", return_value=json.dumps(SCENE)):
            workspace = Workspace(Path(folder), evaluate)
            ident = workspace.generate_videos({"source": "codex-animation", "cases": [CASE],
                                               "auto_score": False, "animation_model": "gpt-test"})
            for _ in range(120):
                if workspace.active[ident]["status"] != "running":
                    break
                time.sleep(.05)
            self.assertEqual(workspace.active[ident]["status"], "done")
            result = load_run(workspace.result_path(ident))
            row = result["rows"][0]
            self.assertEqual(result["generator"], "Codex 动画 · gpt-test")
            self.assertEqual(row["status"], "ready")
            self.assertEqual(row["media"], {"duration_s": 2.0, "has_audio": True})
            self.assertTrue(Path(row["video"]).is_file())
