"""Exercise the local blind review and its reports using generated clips."""

import csv
import io
import shutil
import unittest
from argparse import Namespace
from pathlib import Path
from tempfile import TemporaryDirectory

from benchmark.common import ROOT, database, load_prompts
from benchmark.report import markdown, report_data
from benchmark.score import dimensions, score
from vlm_eval.demo import render

try:
    from fastapi.testclient import TestClient
    from benchmark.human_eval.app import create_app
except ImportError:
    TestClient = None


@unittest.skipUnless(TestClient and shutil.which("ffmpeg") and shutil.which("ffprobe"),
                     "requires optional benchmark web and video dependencies")
class BenchmarkWorkbenchTests(unittest.TestCase):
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
            with TestClient(create_app(database_path, "fixture"), base_url="http://127.0.0.1") as client:
                self.assertEqual(client.get("/").status_code, 200)
                self.assertEqual(client.post("/api/session", json={"reviewer": "qa"}).status_code, 403)
                self.assertEqual(client.get("/api/admin").status_code, 403)
                self.assertEqual(client.post("/api/session", json={"reviewer": "qa"}, headers=headers).status_code, 200)
                pair = client.post("/api/next/pair", headers=headers).json()
                self.assertEqual(len(pair["videos"]), 2)
                self.assertNotIn("Demo-A", str(pair))
                self.assertEqual(client.post("/api/next/pair", headers=headers).json(), pair)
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
                export = client.get("/api/admin/reviews.csv", headers=admin_headers)
                records = list(csv.DictReader(io.StringIO(export.text.lstrip("\ufeff"))))
                self.assertEqual(len(records), 3)
                self.assertIn("'=fixture", [row["comment"] for row in records])
            with database(database_path) as db:
                self.assertIn("Spearman", markdown(report_data(db)))
                self.assertEqual([row[0] for row in db.execute(
                    "SELECT elo FROM ratings WHERE dimension='overall' ORDER BY elo")], [1484.0, 1516.0])
