"""Statistical, pagination and evidence contracts that do not require video decoding."""

import json
import random
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from benchmark.common import database, dump
from benchmark.report import leaderboard_page, report_data, spearman
from benchmark.score import HEIGHT, WIDTH, color_check, gray, judged, objective

try:
    from benchmark.human_eval.app import update_elo
except ImportError:
    update_elo = None


class BenchmarkUnitTests(unittest.TestCase):
    def setUp(self):
        self.folder = TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.root = Path(self.folder.name)

    def test_spearman_tied_and_degenerate_ranks(self):
        def points(x, y):
            return [dict(machine=a, human=b) for a, b in zip(x, y)]

        self.assertEqual(spearman(points([1, 1, 2], [2, 2, 1])), -1)
        self.assertEqual(spearman(points([3, 2, 4, 1], [3, 2, 4, 1])), 1)
        self.assertIsNone(spearman(points([1, 2], [1, 2])))
        self.assertIsNone(spearman(points([1, 1, 1], [1, 2, 3])))

    def test_numpy_batches_preserve_scalar_evidence_at_batch_boundaries(self):
        try:
            from benchmark import pixel_batches
        except ImportError:
            self.skipTest("NumPy is optional")
        random_bytes = random.Random(12)
        frames = [random_bytes.randbytes(3 * WIDTH * HEIGHT) for _ in range(pixel_batches.BATCH_SIZE + 2)]
        scalar = [gray(frame) for frame in frames]
        batched = pixel_batches.grayscale(frames)
        self.assertEqual(scalar, batched)
        dims = {"subject_consistency", "motion_smoothness", "aesthetic_quality"}
        self.assertEqual(objective(scalar, dims), objective(batched, dims, pixel_batches))
        self.assertEqual(color_check(frames), color_check(frames, pixel_batches))

    def test_parameter_warnings_and_scope(self):
        with database(self.root / "bench.sqlite3", write=True) as db:
            for model, tool, split in (("A", [], "public"), ("B", ["camera"], "public"),
                                       ("C", ["secret"], "private")):
                db.execute("INSERT INTO runs(model,protocol,config) VALUES(?,?,?)",
                           (model, model, dump({"harness": None, "dataset": {"split": split},
                                                "thinking": {"effort": None}, "tool_permissions": tool})))
            report = report_data(db, "public")
        by_field = {row["field"]: row for row in report["alignment"]}
        self.assertEqual(by_field["tool_permissions"]["status"], "未对齐")
        self.assertEqual(by_field["thinking.effort"]["status"], "未知")
        self.assertEqual(set(by_field["tool_permissions"]["values"]), {"A", "B"})
        self.assertIn("参数未对齐", report["warnings"][0])

    def test_pagination_is_stable_and_filters_by_dimension_and_split(self):
        with database(self.root / "bench.sqlite3", write=True) as db:
            for protocol, split in (("p", "public"), ("q", "private")):
                db.executemany("INSERT INTO runs(model,protocol,config) VALUES(?,?,?)",
                               [(model, protocol, dump({"dataset": {"split": split}, "harness": "fixture"}))
                                for model in ("A", "B", "C", "Hidden")])
            db.executemany("INSERT INTO ratings VALUES(?,?,?,?,?)", [
                ("p", "overall", "B", 1500, 1), ("p", "overall", "A", 1500, 2),
                ("p", "overall", "C", 1400, 3), ("p", "motion", "C", 1600, 3),
                ("q", "overall", "Hidden", 1600, 3)])
            first = leaderboard_page(db, "public", "p", "overall", 1, 2)
            second = leaderboard_page(db, "public", "p", "overall", 2, 2)
            self.assertEqual([row["model"] for row in first["rows"]], ["A", "B"])
            self.assertTrue(first["has_next"])
            self.assertEqual([row["model"] for row in second["rows"]], ["C"])
            self.assertFalse(second["has_next"])
            self.assertEqual(leaderboard_page(db, "public", "q", "overall", 1, 2)["rows"], [])
            motion, = leaderboard_page(db, "public", "p", "motion", 1, 2)["rows"]
            self.assertEqual((motion["model"], motion["elo"], motion["harness"]), ("C", 1600, "fixture"))

    @unittest.skipUnless(update_elo, "requires optional web dependencies")
    def test_elo_uses_current_opponent_and_updates_both_dimensions(self):
        with database(self.root / "bench.sqlite3", write=True) as db:
            for model in ("A", "B"):
                run_id = db.execute("INSERT INTO runs(model,protocol,config) VALUES(?,?,?)",
                                    (model, "p", "{}")).lastrowid
                db.execute("""INSERT INTO videos(run_id,prompt_id,prompt,dimension,path,sha256,size,mtime_ns,usage)
                    VALUES(?,'p','{}','motion','fixture','hash',0,0,'{}')""", (run_id,))
            match = {"protocol": "p", "dimension": "motion", "video_a": 1, "video_b": 2}
            update_elo(db, match, "tie")
            update_elo(db, match, "a")
            update_elo(db, match, "a")
            for dimension in ("overall", "motion"):
                left, right = db.execute("SELECT elo,votes FROM ratings WHERE dimension=? ORDER BY model",
                                         (dimension,)).fetchall()
                self.assertEqual((left["votes"], right["votes"]), (3, 3))
                self.assertAlmostEqual(left["elo"] + right["elo"], 3000)
                self.assertGreater(left["elo"], 1516)
                self.assertLess(left["elo"], 1532)

    def test_double_checklist_polarity_and_validation(self):
        prompt = {"id": "p", "dimension": "multiple_objects",
                  "checkpoints": {"must_include": ["blue"], "must_avoid": ["green"]}}
        config = {"scoring_prompt_version": "1", "scoring_model": {"name": "judge", "version": "v"}}
        evidence = {"prompt_id": "p", "video_sha256": "hash", "dimension": prompt["dimension"], **config,
                    "checkpoints": {"must_include": [{"check": "blue", "observed": True, "time_s": 2, "note": "frame"}],
                                    "must_avoid": [{"check": "green", "observed": False, "time_s": 2, "note": "frame"}]}}
        path = self.root / "evidence.json"

        def run():
            path.write_text(json.dumps(evidence), encoding="utf-8")
            return judged(path, prompt, config, "hash", 3)

        self.assertEqual(run()["score"], 1)
        avoid = evidence["checkpoints"]["must_avoid"][0]
        avoid["observed"] = True
        self.assertEqual(run()["score"], .5)
        avoid.update(observed=None, time_s=None)
        self.assertEqual((run()["score"], run()["status"]), (None, "needs_review"))
        avoid.update(observed=False, time_s=4)
        self.assertEqual(run()["status"], "invalid_format")
        avoid.update(time_s=2, check="different")
        self.assertEqual(run()["status"], "invalid_format")
