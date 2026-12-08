"""Exercise the workbench and adapter through real loopback HTTP requests."""

import base64
import json
import shutil
import threading
import time
import unittest
import zlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.request import Request, urlopen
from unittest.mock import patch

from vlm_eval.__main__ import evaluate
from vlm_eval.demo import render
from vlm_eval.gui import Workspace, WorkspaceServer
from vlm_eval.providers import PROBE_COLORS, make_judge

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
            output = {}
            for key in schema["required"]:
                output[key] = {"status": "scored", "score": 2 if key == "motion" else 4,
                               "reason": "测试服务模拟的评分", "tags": ["jump"] if key == "motion" else [],
                               "evidence": [{"start_s": 0.75, "end_s": 0.85,
                                             "observation": "出现明显运动跳变"}]}
        self.respond({"model": MODEL, "choices": [
            {"finish_reason": "stop", "message": {"content": json.dumps(output)}}]})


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
    def test_only_loopback_permits_plain_http(self):
        with self.assertRaisesRegex(ValueError, "HTTPS"):
            make_judge("chat-frames", MODEL, "test-key", base_url="http://example.test/v1")

    def test_disallow_credentials_in_url(self):
        with self.assertRaisesRegex(ValueError, "不带凭据"):
            make_judge("chat-frames", MODEL, "test-key", base_url="https://user:secret@example.test/v1")


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "requires FFmpeg")
class WorkspaceTests(unittest.TestCase):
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
