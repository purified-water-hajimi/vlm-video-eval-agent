"""Exercise the workbench and adapter through real loopback HTTP requests."""

import base64
import json
import shutil
import threading
import time
import unittest
import zlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from unittest.mock import patch

from vlm_eval.__main__ import evaluate
from vlm_eval.connections import Connections, IS_WINDOWS
from vlm_eval.demo import render
from vlm_eval.gui import Workspace, WorkspaceServer
from vlm_eval.providers import PROBE_COLORS, make_judge
from vlm_eval.video_generation import HttpVideoGenerator

CASE = {"case_id": "e2e-pulse", "focus": "motion", "prompt": "画面闪白三次",
        "check": "核对画面的时间变化"}
MODEL = "vision-test"


class ModelHandler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def respond(self, value):
        data = json.dumps(value).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        required_key = getattr(self.server, "required_key", None)
        if required_key and self.headers.get("Authorization") != f"Bearer {required_key}":
            self.send_error(401)
            return
        self.respond({"data": [{"id": MODEL}]})

    def do_POST(self):
        payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.requests.append(payload)
        content = payload["messages"][0]["content"]
        if isinstance(content, str):
            output = [CASE]
        elif content[0]["text"].startswith("Read the two solid colors"):
            colors = []
            for image in content[1:]:
                png = base64.b64decode(image["image_url"]["url"].split(",", 1)[1])
                offset = png.index(b"IDAT")
                length = int.from_bytes(png[offset - 4:offset], "big")
                rgb = tuple(zlib.decompress(png[offset + 4:offset + 4 + length])[1:4])
                colors.append(next(name for name, value in PROBE_COLORS.items() if value == rgb))
            answer = " ".join(colors) if not self.server.text_only else "I can only read text"
            return self.respond({"model": MODEL, "choices": [
                {"finish_reason": "stop", "message": {"content": answer}}]})
        else:
            schema = json.loads(content[0]["text"].split("只返回符合以下结构的 JSON 对象：", 1)[1])
            if all("/" in key for key in schema["required"]):
                time_s = float(content[1]["text"].split()[1].split("s")[0])
                answers = {}
                for key in schema["required"]:
                    fail = key == "motion/qa_motion_1"
                    answers[key] = {"answer": "no" if fail else "yes", "reason": "模拟逐项观察",
                                    "tag": "jump" if fail else None,
                                    "evidence": [{"start_s": time_s, "end_s": time_s,
                                                  "observation": "测试采样帧"}]}
                return self.respond({"model": MODEL, "choices": [
                    {"finish_reason": "stop", "message": {"content": json.dumps(answers)}}]})
            output = {}
            for key in schema["required"]:
                output[key] = {"status": "scored", "score": 2 if key == "motion" else 4,
                               "reason": "测试服务模拟的评分", "tags": ["jump"] if key == "motion" else [],
                               "evidence": [{"start_s": 0.75, "end_s": 0.85,
                                             "observation": "出现明显运动跳变"}]}
        self.respond({"model": MODEL, "choices": [
            {"finish_reason": "stop", "message": {"content": json.dumps(output)}}]})


class ExternalGeneratorHandler(ModelHandler):
    def do_POST(self):
        if self.path != "/generate":
            return super().do_POST()
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.generations.append((body, self.headers.get("Authorization")))
        if body["model"] == "sync-model":
            return self.send_clip()
        data = b'{"task_id":"generated-01"}'
        self.send_response(202)
        self.send_header("Content-Type", "application/json")
        self.send_header("Location", "/jobs/generated-01")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path == "/jobs/generated-01":
            return self.respond({"status": "succeeded", "video_url": "/files/clip"})
        if self.path == "/files/clip":
            return self.send_clip()
        return super().do_GET()

    def send_clip(self):
        data = self.server.video_fixture
        self.send_response(200)
        self.send_header("Content-Type", "video/mp4")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


def call(url, data=None, method="GET", headers=None):
    headers = {"X-VLM-Workspace": "1", **(headers or {})}
    if isinstance(data, dict):
        data = json.dumps(data).encode()
        headers["Content-Type"] = "application/json"
    request = Request(url, data=data, method=method, headers=headers)
    with urlopen(request, timeout=12) as response:
        body = response.read()
        if response.headers.get_content_type() == "application/json":
            return json.loads(body)
        return response.status, body


class ProviderTests(unittest.TestCase):
    def test_custom_generator_restricts_returned_addresses(self):
        generator = HttpVideoGenerator({"url": "http://127.0.0.1:8090/generate",
                                        "download_origin": "https://media.example.test"}, "own-model")
        with self.assertRaisesRegex(ValueError, "未配置"):
            generator.resolve(generator.url, "https://media.example.test/job")
        with self.assertRaisesRegex(ValueError, "未配置"):
            generator.resolve(generator.url, "http://localhost:9000/private", download=True)
        self.assertEqual(generator.resolve(generator.url, "https://media.example.test/file", download=True),
                         "https://media.example.test/file")

    def test_only_loopback_permits_plain_http(self):
        with self.assertRaisesRegex(ValueError, "HTTPS"):
            make_judge("chat-frames", MODEL, "test-key", base_url="http://example.test/v1")

    def test_disallow_credentials_in_url(self):
        with self.assertRaisesRegex(ValueError, "不带凭据"):
            make_judge("chat-frames", MODEL, "test-key", base_url="https://user:secret@example.test/v1")

    def test_workbench_assets_match_the_server_at_startup(self):
        with TemporaryDirectory(prefix="vlm-assets-test-") as folder:
            files = Path(folder)
            for name in ("index.html", "main.css", "app.js"):
                (files / name).write_bytes(b"startup content")
            with patch("vlm_eval.gui.WEB", files), WorkspaceServer(0, None) as workspace:
                (files / "app.js").write_bytes(b"later version")
                self.assertEqual(workspace.assets["/app.js"], (b"startup content", "text/javascript; charset=utf-8"))

    def test_sessions_keep_profiles_but_drop_unremembered_keys(self):
        with TemporaryDirectory(prefix="vlm-profiles-test-") as folder:
            root = Path(folder)
            profiles = Connections(root)
            config = {"provider": "chat-frames", "model": MODEL, "api_key": "only-in-memory"}
            result = profiles.save(config)
            metadata = result["profiles"][0]
            saved = {**metadata, "profile_id": metadata["id"]}
            self.assertTrue(metadata["has_key"])
            self.assertEqual(profiles.key_for(saved), "only-in-memory")
            self.assertNotIn("only-in-memory", (root / "connections.json").read_text())
            self.assertEqual(profiles.key_for({**saved, "base_url": "https://other.example/v1"}), "")
            reopened = Connections(root)
            self.assertEqual(reopened.status()["active"], metadata["id"])
            self.assertEqual(reopened.key_for(saved), "")
            self.assertTrue(reopened.status()["profiles"][0]["key_required"])

    @unittest.skipUnless(IS_WINDOWS, "requires Windows DPAPI")
    def test_opt_in_key_is_only_saved_encrypted(self):
        with TemporaryDirectory(prefix="vlm-profiles-test-") as folder:
            root = Path(folder)
            config = {"provider": "chat-frames", "model": MODEL,
                      "api_key": "dummy-secret-for-dpapi-test", "remember": True}
            response = Connections(root).save(config)
            ident = response["active"]
            self.assertNotIn(config["api_key"], json.dumps(response))
            stored = json.loads((root / "connections.json").read_text())
            self.assertIn("encrypted_key", stored["profiles"][ident])
            self.assertNotIn(config["api_key"], json.dumps(stored))
            saved = {**response["profiles"][0], "profile_id": ident}
            self.assertEqual(Connections(root).key_for(saved), config["api_key"])


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "requires FFmpeg")
class WorkspaceTests(unittest.TestCase):
    def test_progress_switches_from_generation_to_evaluation(self):
        rendering, scoring = threading.Event(), threading.Event()
        finish_render, finish_score = threading.Event(), threading.Event()

        def render_for_test(path):
            rendering.set()
            finish_render.wait(10)
            return {}

        def score_for_test(cases, videos, judge, generator, progress):
            scoring.set()
            finish_score.wait(10)
            progress(1, 1)
            return {"judge": judge.name, "generator": generator, "rows": []}

        with TemporaryDirectory() as folder, patch("vlm_eval.gui.render_local", render_for_test):
            workbench = Workspace(Path(folder), score_for_test)
            ident = workbench.generate_videos({"source": "local", "auto_score": True})
            try:
                self.assertTrue(rendering.wait(5))
                job, = workbench.list()["jobs"]
                self.assertEqual((job["id"], job["stage"], job["case_id"], job["done"], job["total"]),
                                 (ident, "generating", "moon-post-octopus", 0, 1))
                finish_render.set()
                self.assertTrue(scoring.wait(5))
                job, = workbench.list()["jobs"]
                self.assertEqual((job["stage"], job["case_id"], job["done"], job["total"]),
                                 ("evaluating", "moon-post-octopus", 0, 1))
            finally:
                finish_render.set()
                finish_score.set()
                for _ in range(100):
                    if not any(job["status"] == "running" for job in workbench.list()["jobs"]):
                        break
                    time.sleep(.02)
            self.assertEqual(workbench.list()["jobs"], [])

    def test_custom_generator_collects_mp4_and_scores_without_upload(self):
        with TemporaryDirectory(prefix="custom-video-test-") as folder:
            fixture = Path(folder) / "fixture.mp4"
            render(fixture, [0.75, 1.75, 2.75], 0.0)
            with ThreadingHTTPServer(("127.0.0.1", 0), ExternalGeneratorHandler) as service, \
                 WorkspaceServer(0, Workspace(Path(folder) / "runs", evaluate)) as workspace:
                service.generations, service.requests = [], []
                service.video_fixture, service.text_only = fixture.read_bytes(), False
                workers = [threading.Thread(target=server.serve_forever, daemon=True)
                           for server in (service, workspace)]
                for worker in workers:
                    worker.start()
                try:
                    root = f"http://{workspace.host}"
                    base = f"http://127.0.0.1:{service.server_port}"
                    for model, score in (("own-model-v1", True), ("sync-model", False)):
                        ident = call(root + "/api/generate-videos", {"source": "custom", "generator": model,
                            "cases": [CASE], "category": "cartoon", "auto_score": score,
                            "model": {"provider": "chat-frames", "model": MODEL, "base_url": base},
                            "video_settings": {"url": base + "/generate", "api_key": "test-gen-key"}}, "POST")["id"]
                        for _ in range(140):
                            status = call(root + "/api/state")
                            if any(run["id"] == ident for run in status["history"]) and not any(
                                job["id"] == ident and job["status"] == "running" for job in status["jobs"]
                            ):
                                break
                            time.sleep(.1)
                        result = call(root + f"/api/runs/{ident}")
                        row = result["rows"][0]
                        self.assertEqual(result["generation_source"], "custom")
                        self.assertEqual(result["evaluated"], score)
                        self.assertEqual(row["status"], "ok" if score else "ready")
                        if score:
                            self.assertEqual(row["generation_task_id"], "generated-01")
                            self.assertEqual(row["scores"]["motion"]["score"], 2)
                        self.assertEqual(call(root + f"/api/runs/{ident}/video/{CASE['case_id']}"),
                                         (200, service.video_fixture))
                        self.assertEqual(service.generations[-1], ({"case_id": CASE["case_id"],
                            "model": model, "prompt": CASE["prompt"]}, "Bearer test-gen-key"))
                        self.assertNotIn("test-gen-key", json.dumps(result))
                finally:
                    workspace.shutdown()
                    service.shutdown()
                    for worker in workers:
                        worker.join(2)

    def test_generated_mp4_survives_failed_vision_verification(self):
        submit = "/api/v1/services/aigc/video-generation/video-synthesis"
        poll = "/api/v1/tasks/wan-test-task"
        clip = "https://dashscope-result-bj.oss-accelerate.aliyuncs.com/clip.mp4?Expires=1000"
        requests = []

        def open_wan(request, timeout):
            requests.append(request)
            if request == clip:
                return BytesIO(fixture.read_bytes())
            if request.full_url.endswith(submit):
                output = {"task_id": "wan-test-task", "task_status": "PENDING"}
            elif request.full_url.endswith(poll):
                output = {"task_status": "SUCCEEDED", "video_url": clip}
            else:
                self.fail(f"Unexpected video request {request.full_url}")
            return BytesIO(json.dumps({"output": output}).encode())

        with TemporaryDirectory(prefix="vlm-generation-test-") as folder:
            fixture = Path(folder) / "fixture.mp4"
            render(fixture, [0.75, 1.75, 2.75], 0.0)
            storage = Path(folder) / "runs"
            with WorkspaceServer(0, Workspace(storage, evaluate)) as workspace, \
                    patch("vlm_eval.video_generation.build_opener") as opener, \
                    patch("vlm_eval.video_generation.POLL_INTERVAL", 0), \
                    patch("vlm_eval.gui.verify_vision", side_effect=ValueError("视图验证失败")):
                opener.return_value.open.side_effect = open_wan
                worker = threading.Thread(target=workspace.serve_forever, daemon=True)
                worker.start()
                self.addCleanup(worker.join, 2)
                try:
                    root = f"http://{workspace.host}"
                    ident = call(root + "/api/generate-videos", {"source": "wan", "cases": [CASE],
                                 "category": "cartoon", "auto_score": True,
                                 "model": {"provider": "chat-frames", "model": MODEL,
                                           "base_url": "http://127.0.0.1:1/v1"},
                                 "video_settings": {"api_key": "fixture-wan-key"}}, "POST")["id"]
                    result = None
                    for _ in range(100):
                        try:
                            result = call(root + f"/api/runs/{ident}")
                        except HTTPError as error:
                            with error:
                                self.assertEqual(error.code, 404)
                        if result and result.get("evaluation_error"):
                            break
                        time.sleep(.05)
                    self.assertEqual(result["evaluation_error"], "视图验证失败")
                    self.assertEqual(result["rows"][0]["status"], "ready")
                    self.assertEqual(result["rows"][0]["case"]["category"], "cartoon")
                    self.assertFalse(result["evaluated"])
                    status, data = call(root + f"/api/runs/{ident}/video/{CASE['case_id']}")
                    self.assertEqual((status, data), (200, fixture.read_bytes()))
                    _, report = call(root + f"/api/runs/{ident}/report")
                    self.assertIn("已生成视频、待评分", report.decode())
                    self.assertEqual(json.loads(requests[0].data)["input"]["prompt"], CASE["prompt"])
                    self.assertEqual(requests[0].get_header("X-dashscope-async"), "enable")
                    self.assertEqual(requests[1].get_header("Authorization"), "Bearer fixture-wan-key")
                    self.assertEqual(requests[2], clip)
                    self.assertEqual(len(requests), 3)
                    self.assertNotIn("fixture-wan-key", json.dumps(result))
                finally:
                    workspace.shutdown()

    def test_detect_generate_score_and_report(self):
        with TemporaryDirectory(prefix="vlm-workspace-test-") as folder:
            fixture = Path(folder) / "fixture.mp4"
            render(fixture, [0.75, 1.75, 2.75], 0.0)
            with ThreadingHTTPServer(("127.0.0.1", 0), ModelHandler) as model_api, \
                 WorkspaceServer(0, Workspace(Path(folder) / "runs", evaluate)) as workspace:
                model_api.requests = []
                model_api.text_only = False
                for server in (model_api, workspace):
                    worker = threading.Thread(target=server.serve_forever, daemon=True)
                    worker.start()
                    self.addCleanup(worker.join, 2)
                try:
                    base = f"http://127.0.0.1:{model_api.server_port}/v1"
                    root = f"http://{workspace.host}"
                    settings = {"provider": "chat-frames", "model": MODEL, "base_url": base}
                    with patch("vlm_eval.providers.LOCAL_SERVERS", (
                        ("本地兼容服务", base, base + "/models"),
                    )):
                        listing = call(root + "/api/discover")
                    self.assertEqual(listing[0]["models"], [MODEL])
                    model_api.required_key = "fixture-key"
                    with self.assertRaises(HTTPError) as missing_key:
                        call(root + "/api/endpoint-models", settings, "POST")
                    with missing_key.exception as error:
                        self.assertIn("HTTP 401", json.load(error)["error"])
                    saved = call(root + "/api/connections", {**settings, "api_key": "fixture-key"}, "POST")
                    self.assertNotIn("fixture-key", json.dumps(saved))
                    self.assertEqual(call(root + "/api/connections")["active"], saved["active"])
                    settings = {**settings, "profile_id": saved["active"]}
                    models = call(root + "/api/endpoint-models", settings, "POST")
                    self.assertEqual(models, [{"id": MODEL, "name": MODEL}])
                    self.assertEqual(call(root + "/api/verify-model", {"model": settings}, "POST"),
                                     {"model": MODEL})
                    cases = call(root + "/api/generate",
                                 {"topic": "闪光", "count": 1, "model": settings}, "POST")
                    self.assertEqual(cases, [CASE])
                    ident = call(root + "/api/prepare", {"cases": cases, "generator": "test-v1"},
                                 "POST")["id"]
                    call(root + f"/api/upload/{ident}/{CASE['case_id']}", fixture.read_bytes(), "PUT")
                    call(root + "/api/start", {"id": ident, "model": settings}, "POST")
                    for _ in range(140):
                        listing = call(root + "/api/state")
                        if listing["history"] or any(j["status"] == "error" for j in listing["jobs"]):
                            break
                        time.sleep(0.1)
                    self.assertTrue(listing["history"], listing)
                    result = call(root + f"/api/runs/{ident}")
                    scores = result["rows"][0]["scores"]
                    self.assertEqual(len(scores), 6)
                    self.assertEqual(scores["motion"]["score"], 2)
                    self.assertEqual(scores["av_sync"]["status"], "review")
                    message = model_api.requests[-1]["messages"][0]["content"]
                    self.assertTrue(any(part["type"] == "image_url" for part in message))
                    _, report = call(root + f"/api/runs/{ident}/report")
                    self.assertIn("运动质量 / jump（1）", report.decode())
                    status, data = call(root + f"/api/runs/{ident}/video/{CASE['case_id']}",
                                        headers={"Range": "bytes=0-9"})
                    self.assertEqual((status, len(data)), (206, 10))

                    human_path = f"/api/runs/{ident}/human-review/{CASE['case_id']}"
                    record = call(root + human_path)
                    correction = {**record, "verdict": "fail", "scores": {"motion": 1},
                                  "note": "人工复核发现漏掉一个动作", "evidence_s": 0.77}
                    written = call(root + human_path, correction, "POST")
                    self.assertEqual(written["revision"], 1)
                    self.assertEqual(call(root + human_path), written)
                    with self.assertRaises(HTTPError) as outside_clip:
                        call(root + human_path, {**written, "evidence_s": 10}, "POST")
                    with outside_clip.exception as error:
                        self.assertEqual(error.code, 400)
                        self.assertIn("视频时长内", json.load(error)["error"])
                    self.assertEqual(call(root + human_path), written)
                    with self.assertRaises(HTTPError) as stale:
                        call(root + human_path, correction, "POST")
                    stale.exception.close()
                    review_id = call(root + f"/api/runs/{ident}/model-review/{CASE['case_id']}",
                                     {"profile_id": saved["active"]}, "POST")["id"]
                    for _ in range(140):
                        listing = call(root + "/api/state")
                        if any(row["id"] == review_id for row in listing["history"]):
                            break
                        time.sleep(0.1)
                    review = call(root + f"/api/runs/{review_id}")
                    self.assertEqual(review["review_of"]["id"], ident)
                    self.assertEqual(review["rows"][0]["case"], result["rows"][0]["case"])
                    self.assertEqual(review["rows"][0]["video_sha256"], result["rows"][0]["video_sha256"])
                    self.assertEqual(call(root + f"/api/runs/{review_id}/human-review/{CASE['case_id']}"), written)
                    self.assertNotIn(correction["note"], json.dumps(model_api.requests[-1], ensure_ascii=False))
                    self.assertEqual(call(root + f"/api/runs/{ident}"), result)

                    qa = call(root + "/api/prepare", {"cases": cases, "generator": "qa-v1"}, "POST")["id"]
                    call(root + f"/api/upload/{qa}/{CASE['case_id']}", fixture.read_bytes(), "PUT")
                    call(root + "/api/start", {"id": qa, "model": settings, "question_pipeline": {"reviewer": ""}}, "POST")
                    for _ in range(140):
                        history = call(root + "/api/state")["history"]
                        if any(row["id"] == qa for row in history):
                            break
                        time.sleep(.1)
                    qa_result = call(root + f"/api/runs/{qa}")
                    self.assertEqual(qa_result["judge_version"], "qa-1")
                    qa_row = qa_result["rows"][0]
                    self.assertGreater(qa_row["scores"]["motion"]["score"], 2)
                    self.assertEqual([check["verdict"] for check in qa_row["scores"]["motion"]["checks"]],
                                     ["fail", "pass", "pass"])
                    human_questions = root + f"/api/runs/{qa}/human-review/{CASE['case_id']}"
                    record = call(human_questions)
                    call(human_questions, {**record, "checks": {"qa_motion_1": "fail"}}, "POST")
                    _, report = call(root + f"/api/runs/{qa}/report")
                    markdown = report.decode()
                    for expected in ("运动质量 / jump（1）", "否 / 否 / 否", "| 运动质量 | 1 | 0 | 0 | 0 |"):
                        self.assertIn(expected, markdown)

                    second = call(root + "/api/prepare", {"cases": cases, "generator": "text-v1"},
                                  "POST")["id"]
                    call(root + f"/api/upload/{second}/{CASE['case_id']}", fixture.read_bytes(), "PUT")
                    model_api.text_only = True
                    call(root + "/api/start", {"id": second, "model": settings}, "POST")
                    for _ in range(100):
                        jobs = call(root + "/api/state")["jobs"]
                        failure = next((item for item in jobs if item["id"] == second
                                        and item["status"] == "error"), None)
                        if failure:
                            break
                        time.sleep(0.05)
                    self.assertIsNotNone(failure)
                    self.assertIn("未通过画面顺序验证", failure["error"])
                    self.assertTrue(model_api.requests[-1]["messages"][0]["content"][0]["text"]
                                    .startswith("Read the two solid colors"))
                finally:
                    workspace.shutdown()
                    model_api.shutdown()
