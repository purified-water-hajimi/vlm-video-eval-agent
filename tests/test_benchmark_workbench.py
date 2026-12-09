"""Exercise the local blind review and its reports using generated clips."""

import csv
import io
import shutil
import unittest
from argparse import Namespace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from benchmark.common import ROOT, database, load_prompts
from benchmark.report import markdown, report_data
from benchmark.score import dimensions, score
from vlm_eval.alignment import prepare, report
from vlm_eval.benchmark_link import clip_hash, comparison
from vlm_eval.cases import write_json
from vlm_eval.demo import render
from vlm_eval.questions import answer_key, question_rules

try:
    from fastapi.testclient import TestClient
    from benchmark.human_eval.app import create_app
except ImportError:
    TestClient = None


@unittest.skipUnless(TestClient and shutil.which("ffmpeg") and shutil.which("ffprobe"),
                     "requires optional benchmark web and video dependencies")
class BenchmarkWorkbenchTests(unittest.TestCase):
    def test_workspace_samples_return_blind_ratings_and_paired_metrics(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            cases = [{"case_id": f"motion-{i}", "prompt": f"固定镜头测试运动 {i}", "focus": "motion",
                      "check": "检查运动是否连贯"} for i in range(3)]
            failure = {"verdict": "fail", "reason": "闪动", "tag": "jump",
                       "evidence": [{"start_s": .75, "end_s": .8, "observation": "主体突然移位"}]}
            rows = []
            for index, case in enumerate(cases):
                video = root / f"sample-{index}.mp4"
                render(video, [.75, 1.75, 2.75], index * .1)
                rows.append({"status": "ok", "case": case, "video": str(video), "video_sha256": clip_hash(video),
                             "media": {"duration_s": 4}, "actual_model": "fixture-judge",
                             "scores": {"motion": {"score": 4, "status": "scored"}},
                             "recheck": {"questions": {answer_key(rule): [failure]
                                                       for rule in question_rules(case, "motion")}}})
            run = root / "result.json"
            write_json(run, {"format_version": 1, "rubric_version": "1", "judge_version": "qa-1",
                             "question_settings": {"version": "qa-1"}, "generator": "fixture-video", "rows": rows})
            experiment = root / "experiment"
            manifest = prepare(experiment, [run])
            self.assertEqual(report(experiment)["status"], "awaiting_reviews")
            database_path = experiment / "human.sqlite3"
            headers = {"X-Benchmark-Workspace": "1"}
            for name, rating in (("reviewer-one", 3), ("reviewer-two", 5)):
                with TestClient(create_app(database_path, "fixture"), base_url="http://localhost") as client:
                    client.post("/api/session", headers=headers, json={"reviewer": name}).raise_for_status()
                    for _ in cases:
                        task = client.post("/api/next/single", headers=headers).json()
                        self.assertEqual(task["dimension"], "运动质量")
                        self.assertNotIn("fixture-video", str(task))
                        client.post("/api/review/" + task["assignment"], headers=headers,
                                    json={"outcome": "score", "score": rating}).raise_for_status()
            paired, = report(experiment)["groups"]
            self.assertEqual((paired["fit_groups"], paired["labeled_n"], paired["paired_n"]), (2, 1, 1))
            self.assertEqual((paired["first"]["mae"], paired["final"]["mae"], paired["human_pair_mae"]), (3, 0, 2))
            self.assertIsNone(paired["calibrated"]["mae"])
            self.assertEqual(len({sample["sha256"] for sample in manifest["samples"]}), 3)
            digest = rows[0]["video_sha256"]
            selected = [{"case_id": "matching", "sha256": digest, "prompt": cases[0]["prompt"]},
                        {"case_id": "different-prompt", "sha256": digest, "prompt": "另一条提示词"}]
            linked = comparison(database_path, selected)
            self.assertEqual(linked["matched"], 1)
            self.assertEqual(linked["cases"][0]["benchmark"][0]["single"], {"n": 2, "mean": 4})
            self.assertEqual(linked["cases"][1]["benchmark"], [])

    def test_scoring_blind_review_and_report(self):
        self.assertEqual(len(load_prompts(ROOT / "prompts.json")), 120)
        with TemporaryDirectory() as folder:
            workspace = Path(folder)
            database_path = workspace / "test.sqlite3"
            for model, delay in (("Demo-A", 0), ("Demo-B", .45)):
                video = workspace / f"{model}.mp4"
                render(video, [.75, 1.75, 2.75], delay)
                submission = score(Namespace(video=video, prompt_id="61", model=model, dims=dimensions("all"),
                                             db=database_path, config=ROOT / "run_config.json",
                                             prompts=ROOT / "prompts.json", judge_json=None))
                self.assertEqual(len(submission["scores"]), 6)
            headers = {"X-Benchmark-Workspace": "1", "Origin": "http://127.0.0.1"}
            app = create_app(database_path, "fixture")
            with TestClient(app, base_url="http://127.0.0.1") as client:
                self.assertEqual(client.get("/").status_code, 200)
                self.assertEqual(client.get("/leaderboard").status_code, 200)
                self.assertEqual(client.post("/api/session", json={"reviewer": "qa"}).status_code, 403)
                self.assertEqual(client.get("/api/admin").status_code, 403)
                self.assertEqual(client.post("/api/session", json={"reviewer": "qa"}, headers=headers).status_code, 200)
                pair = client.post("/api/next/pair", headers=headers).json()
                self.assertEqual(len(pair["videos"]), 2)
                self.assertNotIn("Demo-A", str(pair))
                self.assertEqual(client.post("/api/next/pair", headers=headers).json(), pair)
                with TestClient(app, base_url="http://127.0.0.1") as another:
                    self.assertEqual(another.get(pair["videos"][0]).status_code, 401)
                    self.assertEqual(another.post("/api/session", headers=headers, json={"reviewer": "QA"}).status_code, 409)
                    another.post("/api/session", headers=headers, json={"reviewer": "second"}).raise_for_status()
                    self.assertEqual(another.get(pair["videos"][0]).status_code, 404)
                    with patch.dict("benchmark.human_eval.app.REQUEST_LIMITS", {"next": 2}):
                        blocked = another.post("/api/next/pair", headers=headers)
                        self.assertEqual(blocked.status_code, 429)
                        self.assertGreater(int(blocked.headers["Retry-After"]), 0)
                clip = client.get(pair["videos"][0], headers={"Range": "bytes=0-9"})
                self.assertEqual((clip.status_code, len(clip.content)), (206, 10))
                vote = "/api/review/" + pair["assignment"]
                self.assertEqual(client.post(vote, headers=headers, json={"outcome": "a"}).status_code, 200)
                self.assertEqual(client.post(vote, headers=headers, json={"outcome": "tie"}).status_code, 409)
                item = client.post("/api/next/single", headers=headers).json()
                vote = "/api/review/" + item["assignment"]
                self.assertEqual(client.post(vote, headers=headers,
                                             json={"outcome": "score", "score": 4, "comment": "=fixture"}).status_code, 200)
                item = client.post("/api/next/single", headers=headers).json()
                self.assertEqual(client.post("/api/review/" + item["assignment"], headers=headers,
                                             json={"outcome": "skip"}).status_code, 200)
                self.assertIsNone(client.post("/api/next/single", headers=headers).json()["assignment"])
                admin_headers = {"X-Benchmark-Admin": "fixture"}
                data = client.get("/api/admin", headers=admin_headers).json()
                self.assertEqual(len(data["groups"][0]["models"]), 2)
                self.assertEqual({point["mode"] for point in data["groups"][0]["points"]}, {"pair", "single"})
                params = {"protocol": data["groups"][0]["protocol"], "dimension": "text_alignment", "size": 1}
                self.assertEqual(client.get("/api/admin/leaderboard", params=params).status_code, 403)
                page = client.get("/api/admin/leaderboard", params=params, headers=admin_headers).json()
                self.assertTrue(page["has_next"])
                self.assertEqual((page["rows"][0]["rank"], page["rows"][0]["elo"]), (1, 1516))
                export = client.get("/api/admin/reviews.csv", headers=admin_headers)
                records = list(csv.DictReader(io.StringIO(export.text.lstrip("\ufeff"))))
                self.assertEqual(len(records), 3)
                self.assertIn("'=fixture", [row["comment"] for row in records])
                with database(database_path, write=True) as db:
                    db.execute("UPDATE session_access SET expires=0 WHERE reviewer_key='qa'")
                self.assertEqual(client.post("/api/next/pair", headers=headers).status_code, 401)
            with database(database_path) as db:
                self.assertIn("Spearman", markdown(report_data(db)))
                self.assertEqual([row[0] for row in db.execute(
                    "SELECT elo FROM ratings WHERE dimension='overall' ORDER BY elo")], [1484.0, 1516.0])
