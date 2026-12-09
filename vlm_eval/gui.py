"""Loopback-only desktop workspace, served in the system browser."""

import json
import re
import shutil
import socket
import threading
import uuid
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import parse_qs, urlsplit

from benchmark.common import DEFAULT_DB

from .benchmark import CASE, VERSIONS, MeasuredJudge
from .benchmark_link import clip_hash, comparison
from .cases import (CATEGORIES, CHECKLIST_VERSION, RUBRIC, RUBRIC_VERSION, generate_cases,
                    validate_cases, validate_category, write_json)
from .codex_animation import CodexAnimationGenerator
from .connections import Connections
from .demo import run_demo
from .judge import JUDGE_VERSION, MAX_CLIP_BYTES, probe
from .machine_models import scan_machine
from .providers import discover_models, generate_model_cases, list_endpoint_models, make_judge, verify_vision
from .questions import QuestionJudge
from .reports import align_checks, compare, load_run, summarize
from .reviews import load_review, review_path, save_review
from .video_generation import WAN_MODEL, HttpVideoGenerator, WanVideoGenerator, render_local

WEB = Path(__file__).with_name("web")
ASSETS = {"/": ("index.html", "text/html"), "/main.css": ("main.css", "text/css"),
          "/app.js": ("app.js", "text/javascript")}
CHALLENGE_RUNS = (*VERSIONS, "vlm-baseline", "vlm-order-swap")
RUN_ID = rf"(?:[a-f0-9]{{32}}|demo-baseline|demo-candidate|challenge-(?:{'|'.join(CHALLENGE_RUNS)}))"
MEDIA_ID = r"[a-z][a-z0-9_-]{0,63}"
REVIEW_ROUTE = rf"/api/runs/({RUN_ID})/(human-review|model-review)/({MEDIA_ID})"
JOB_LIMIT = 24


def judge_from(settings, connections):
    return make_judge(settings.get("provider", ""), settings.get("model", ""),
                      connections.key_for(settings), base_url=settings.get("base_url", ""),
                      audio=settings.get("audio") is True,
                      recheck=settings.get("recheck", True) is True)


def saved_judge(profile_id, connections):
    profile = next((item for item in connections.status()["profiles"] if item["id"] == profile_id), None)
    if profile is None or profile["key_required"]:
        raise ValueError("请先保存可用的裁判连接")
    return judge_from({**profile, "profile_id": profile_id}, connections)


def evaluation_judge(data, connections):
    primary = judge_from(data["model"], connections)
    options = data.get("question_pipeline")
    if not options:
        return primary
    reviewer_id, text_id = options.get("reviewer"), options.get("interpreter")
    reviewer = saved_judge(reviewer_id, connections) if reviewer_id else None
    interpreter = saved_judge(text_id, connections) if text_id else None
    return QuestionJudge(primary, reviewer, interpreter, all_votes=options.get("all_votes") is True)


class Workspace:
    def __init__(self, root, evaluate, benchmark_db=None):
        self.root = root.resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.connections = Connections(self.root)
        self.evaluate = evaluate
        self.benchmark_db = (benchmark_db or DEFAULT_DB).resolve()
        self.staged = {}
        self.active = {}
        self.lock = threading.Lock()

    def result_path(self, ident):
        if ident.startswith("demo-"):
            return self.root / "demo-fixture" / (ident.removeprefix("demo-") + ".json")
        if ident.startswith("challenge-"):
            return self.root / "challenge-cartoon" / (ident.removeprefix("challenge-") + ".json")
        return self.root / ident / "result.json"

    def load_result(self, ident):
        with self.lock:
            return load_run(self.result_path(ident))

    def benchmark_comparison(self, ident):
        cases = []
        for row in self.load_result(ident)["rows"]:
            case = row["case"]
            try:
                video = self.clip_path(row)
            except FileNotFoundError:
                continue
            digest = clip_hash(video)
            saved = row.get("video_sha256")
            scores = {dim: item["score"] for dim, item in row.get("scores", {}).items()}
            with self.lock:
                human = load_review(review_path(self.root, case, video, digest))
            cases.append({"case_id": case["case_id"], "prompt": case["prompt"], "sha256": digest,
                          "machine": scores if saved in (None, digest) else {},
                          "video_changed": saved not in (None, digest),
                          "human": human["scores"]})
        return comparison(self.benchmark_db, cases)

    def clip_path(self, row):
        video = Path(row["video"]).resolve()
        if (not video.is_relative_to(self.root) or video.suffix != ".mp4" or not video.is_file()
                or not 0 < video.stat().st_size <= MAX_CLIP_BYTES):
            raise FileNotFoundError("评测视频不存在或无法访问")
        return video

    def review_subject(self, ident, case_id):
        run = self.load_result(ident)
        row = next((row for row in run["rows"] if row["case"]["case_id"] == case_id), None)
        if row is None:
            raise FileNotFoundError("评测中没有这个用例")
        return run, row["case"], self.clip_path(row)

    def human_review(self, ident, case_id, data=None):
        run, case, video = self.review_subject(ident, case_id)
        path = review_path(self.root, case, video)
        duration = probe(video)["duration_s"] if data is not None and data.get("evidence_s") is not None else None
        with self.lock:
            return (load_review(path) if data is None
                    else save_review(path, case, data, questions=bool(run.get("question_settings")),
                                     duration=duration))

    def model_review(self, source_id, case_id, judge):
        source, case, video = self.review_subject(source_id, case_id)
        if source.get("question_settings"):
            judge = QuestionJudge(judge, all_votes=source["question_settings"].get("all_votes", False))
        ident, cases, generator = self.create_run([case], source["generator"], None)
        videos = self.result_path(ident).parent / "videos"

        def run():
            shutil.copyfile(video, videos / f"{case_id}.mp4")
            verify_vision(judge)
            result = self.evaluate(cases, videos, judge, generator)
            result["review_of"] = {"id": source_id, "case_id": case_id, "judge": source["judge"]}
            write_json(self.result_path(ident), result)
            return ident

        self.spawn(ident, f"模型复判 · {judge.name}", run, 1, stage="evaluating", case_id=case_id)
        return ident

    def create_run(self, cases, generator, category):
        cases = validate_cases(cases)
        if category is not None:
            category = validate_category(category)
            cases = [{**case, "category": category} for case in cases]
        if not 1 <= len(cases) <= JOB_LIMIT:
            raise ValueError(f"单次最多 {JOB_LIMIT} 条用例")
        if not isinstance(generator, str) or not generator.strip() or len(generator) > 120:
            raise ValueError("请输入 1–120 字符的生成器或版本名")
        ident = uuid.uuid4().hex
        folder = self.root / ident
        (folder / "videos").mkdir(parents=True)
        write_json(folder / "cases.json", cases)
        return ident, cases, generator.strip()

    def prepare(self, cases, generator, category=None):
        ident, cases, generator = self.create_run(cases, generator, category)
        with self.lock:
            self.staged[ident] = (cases, generator)
        return ident

    def start(self, ident, judge):
        with self.lock:
            if ident not in self.staged:
                raise ValueError("当前上传任务已失效")
            cases, generator = self.staged[ident]
            videos = self.root / ident / "videos"
            if any(not (videos / f"{case['case_id']}.mp4").is_file() for case in cases):
                raise ValueError("请先上传所有选定用例的视频")
            self.staged.pop(ident)

        def run():
            verify_vision(judge)
            result = self.evaluate(cases, videos, judge, generator, self.evaluation_progress(ident, cases))
            write_json(self.result_path(ident), result)
            return ident

        self.spawn(ident, generator, run, len(cases), stage="evaluating", case_id=cases[0]["case_id"])

    def evaluation_progress(self, ident, cases):
        def progress(done, total):
            case_id = cases[done]["case_id"] if done < len(cases) else None
            with self.lock:
                self.active[ident].update(stage="evaluating", case_id=case_id, done=done,
                                          total=total, phase="评测 MP4")

        return progress

    def generate_videos(self, data):
        source = data.get("source")
        auto_score = data.get("auto_score") is True
        if source == "local":
            cases, category = [CASE], "cartoon"
            generator = "本地渲染 · 月球邮局"
            judge = MeasuredJudge() if auto_score else None
            engine = None
        elif source in ("wan", "custom", "codex-animation"):
            cases, category = data["cases"], data.get("category")
            if source == "wan":
                engine = WanVideoGenerator(data["video_settings"])
                generator = f"{WAN_MODEL} · 720p · {engine.duration}s"
            elif source == "custom":
                generator = data["generator"]
                engine = HttpVideoGenerator(data["video_settings"], generator)
            else:
                engine = CodexAnimationGenerator(data.get("animation_model", ""))
                generator = f"Codex 动画 · {engine.model}"
            judge = evaluation_judge(data, self.connections) if auto_score else None
        else:
            raise ValueError("请选择有效的视频来源")

        ident, cases, generator = self.create_run(cases, generator, category)
        result_path = self.result_path(ident)
        folder = result_path.parent
        videos = folder / "videos"

        def publish(result):
            with TemporaryDirectory(prefix=".result-", dir=folder) as scratch:
                draft = Path(scratch) / "result.json"
                write_json(draft, result)
                # Windows can reject replacing a file while a result reader has it open.
                with self.lock:
                    draft.replace(result_path)

        def run():
            rows = []
            version = CHECKLIST_VERSION if any(case.get("criteria") for case in cases) else RUBRIC_VERSION
            result = {"format_version": 1, "rubric_version": version, "judge_version": JUDGE_VERSION,
                      "generator": generator, "judge": "未评分", "generation_source": source,
                      "evaluated": False, "rows": rows}
            for index, case in enumerate(cases):
                path = videos / f"{case['case_id']}.mp4"
                row = {"case": case, "video": str(path), "status": "ready"}
                with self.lock:
                    self.active[ident].update(done=index, case_id=case["case_id"],
                                              phase="生成 MP4 · " + case["case_id"])

                def submitted(task_id):
                    row["generation_task_id"] = task_id
                    write_json(folder / f"{case['case_id']}.task.json", {"task_id": task_id})

                try:
                    row["media"] = (engine.generate(case["prompt"], path, submitted) if engine else render_local(path))
                    row["video_ready"] = True
                except (ValueError, OSError) as exc:
                    row.update(status="error", error=str(exc))
                rows.append(row)

            with self.lock:
                self.active[ident].update(done=len(cases), case_id=None, phase="生成 MP4")
            publish(result)
            ready = [row["case"] for row in rows if row.get("video_ready")]
            if judge is None or not ready:
                return ident

            progress = self.evaluation_progress(ident, ready)
            progress(0, len(ready))
            try:
                if engine:
                    verify_vision(judge)
                graded = self.evaluate(ready, videos, judge, generator, progress)
            except (OSError, ValueError) as exc:
                result["evaluation_error"] = str(exc)
                publish(result)
                return ident
            ratings = {row["case"]["case_id"]: row for row in graded["rows"]}
            graded.update(rubric_version=version, generation_source=source, evaluated=True,
                          rows=[{**row, **ratings.get(row["case"]["case_id"], {})} for row in rows])
            publish(graded)
            return ident

        self.spawn(ident, generator, run, len(cases), stage="generating", case_id=cases[0]["case_id"])
        return ident

    def demo(self):
        if self.result_path("demo-candidate").is_file():
            return "demo-candidate"
        # Keep an unsuccessful attempt available for diagnosis, and use a fresh path on retry.
        ident = "demo-candidate"
        with self.lock:
            if self.active.get(ident, {}).get("status") == "running":
                return ident

        def run():
            folder = self.root / "demo-fixture"
            if folder.exists():
                folder.rename(self.root / f"demo-incomplete-{uuid.uuid4().hex}")
            run_demo(folder, self.evaluate)
            return ident

        self.spawn(ident, "离线音画实验", run, 0, deduplicate=True)
        return ident

    def spawn(self, ident, label, work, total, *, stage=None, case_id=None, deduplicate=False):
        with self.lock:
            if deduplicate and self.active.get(ident, {}).get("status") == "running":
                return
            self.active[ident] = {"id": ident, "label": label, "status": "running", "done": 0,
                                  "total": total, "stage": stage, "case_id": case_id}

        def execute():
            try:
                result = work()
                update = {"status": "done", "result": result}
            except (OSError, ValueError) as exc:
                update = {"status": "error", "error": str(exc)}
            with self.lock:
                self.active[ident].update(update)

        threading.Thread(target=execute, daemon=True).start()

    def list(self):
        ids = [folder.name for folder in self.root.iterdir()
               if re.fullmatch("[a-f0-9]{32}", folder.name) and (folder / "result.json").is_file()]
        ids.extend(item for item in ("demo-baseline", "demo-candidate")
                   if self.result_path(item).is_file())
        ids.extend(f"challenge-{key}" for key in CHALLENGE_RUNS
                   if self.result_path(f"challenge-{key}").is_file())
        history = []
        for ident in sorted(ids, key=lambda v: self.result_path(v).stat().st_mtime, reverse=True):
            try:
                result = self.load_result(ident)
            except (OSError, ValueError, KeyError):
                continue
            history.append({"id": ident, "label": result["generator"], "judge": result["judge"],
                            "count": len(result["rows"]), "provider": result.get("provider", "offline"),
                            "evaluated": result.get("evaluated", True),
                            "review_of": result.get("review_of"),
                            "categories": sorted({r["case"].get("category", "general")
                                                  for r in result["rows"]})})
        with self.lock:
            active = [row.copy() for row in self.active.values() if row["status"] != "done"]
        return {"history": history, "jobs": active, "dimensions": {k: v[0] for k, v in RUBRIC.items()},
                "categories": {key: value[0] for key, value in CATEGORIES.items()}}


class WorkspaceServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, port, workspace):
        self.assets = {route: ((WEB / name).read_bytes(), f"{mime}; charset=utf-8")
                       for route, (name, mime) in ASSETS.items()}
        super().__init__(("127.0.0.1", port), Handler)
        self.workspace = workspace
        self.host = f"127.0.0.1:{self.server_port}"


class Handler(BaseHTTPRequestHandler):
    server_version = "VLMStudio"
    timeout = 30

    def log_message(self, *args):
        pass

    def send_bytes(self, content, kind, status=200, headers=()):
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(content)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy",
                         "default-src 'self'; frame-ancestors 'none'; object-src 'none'; "
                         "img-src 'self' data:; style-src 'self' 'unsafe-inline'")
        for key, value in headers:
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(content)

    def send_json(self, value, status=200):
        self.send_bytes(json.dumps(value, ensure_ascii=False).encode("utf-8"),
                        "application/json; charset=utf-8", status)

    def body(self, limit):
        size = int(self.headers.get("Content-Length", "0"))
        if not 0 < size <= limit:
            raise ValueError("请求内容为空或超过大小限制")
        data = self.rfile.read(size)
        if len(data) != size:
            raise ValueError("请求尚未完整上传")
        return data

    def read_json(self):
        data = json.loads(self.body(512 * 1024))
        if not isinstance(data, dict):
            raise ValueError("请求须为 JSON 对象")
        return data

    def local(self, mutation=False):
        if self.headers.get("Host") != self.server.host:
            return False
        origin = self.headers.get("Origin")
        if origin and origin != f"http://{self.server.host}":
            return False
        return not mutation or self.headers.get("X-VLM-Workspace") == "1"

    def do_GET(self):
        self.dispatch(False)

    def do_POST(self):
        self.dispatch(True)

    def do_PUT(self):
        self.dispatch(True)

    def dispatch(self, mutation):
        try:
            if not self.local(mutation):
                self.send_json({"error": "只能从本机工作台访问"}, 403)
                return
            parsed = urlsplit(self.path)
            path = parsed.path
            space = self.server.workspace
            if mutation:
                return self.mutate(path, space)
            if path in self.server.assets:
                return self.send_bytes(*self.server.assets[path])
            if path == "/api/state":
                return self.send_json(space.list())
            if path == "/api/discover":
                return self.send_json(discover_models())
            if path == "/api/machine-models":
                return self.send_json(scan_machine())
            if path == "/api/connections":
                return self.send_json(space.connections.status())
            if path == "/api/cases":
                return self.send_json(builtin_cases(parse_qs(parsed.query).get("category", ["general"])[0]))
            review = re.fullmatch(REVIEW_ROUTE, path)
            if review and review[2] == "human-review":
                return self.send_json(space.human_review(review[1], review[3]))
            match = re.fullmatch(f"/api/runs/({RUN_ID})(?:/(report|benchmark|video/{MEDIA_ID}))?", path)
            if match:
                ident, action = match.groups()
                if action == "benchmark":
                    return self.send_json(space.benchmark_comparison(ident))
                run = space.load_result(ident)
                if action == "report":
                    def human_checks(row):
                        try:
                            return space.human_review(ident, row["case"]["case_id"])["checks"]
                        except (OSError, ValueError):
                            return {}

                    lines = summarize(run, 2) + align_checks(run, human_checks)
                    return self.send_bytes(("\n".join(lines) + "\n").encode("utf-8"),
                                           "text/plain; charset=utf-8")
                if action and action.startswith("video/"):
                    case_id = action.split("/")[1]
                    entry = next((row for row in run["rows"] if row["case"]["case_id"] == case_id), None)
                    if not entry:
                        raise FileNotFoundError
                    return self.send_video(space.clip_path(entry))
                for row in run["rows"]:
                    if row["status"] == "error" and not row.get("video_ready"):
                        try:
                            space.clip_path(row)
                        except FileNotFoundError:
                            continue
                        row["video_ready"] = True
                return self.send_json(run)
            if path == "/api/compare":
                query = parse_qs(parsed.query)
                ids = [query.get(key, [""])[0] for key in ("baseline", "candidate")]
                if not all(re.fullmatch(RUN_ID, ident) for ident in ids):
                    raise ValueError("请选择两条已完成的评测")
                lines, count = compare(*(space.load_result(ident) for ident in ids), min_drop=1)
                return self.send_json({"report": "\n".join(lines), "count": count})
            self.send_json({"error": "找不到页面"}, 404)
        except (BrokenPipeError, ConnectionResetError, socket.timeout):
            pass
        except FileNotFoundError:
            self.send_json({"error": "文件未找到"}, 404)
        except (ValueError, KeyError, TypeError, AttributeError, OSError) as exc:
            self.send_json({"error": str(exc)}, 400)

    def mutate(self, path, space):
        if self.command == "PUT":
            match = re.fullmatch(f"/api/upload/([a-f0-9]{{32}})/({MEDIA_ID})", path)
            if not match:
                return self.send_json({"error": "上传路径无效"}, 404)
            ident, case_id = match.groups()
            with space.lock:
                selected = space.staged.get(ident)
            if not selected or case_id not in {case["case_id"] for case in selected[0]}:
                raise ValueError("上传任务或用例不存在")
            data = self.body(MAX_CLIP_BYTES)
            with (space.root / ident / "videos" / f"{case_id}.mp4").open("xb") as handle:
                handle.write(data)
            return self.send_json({"ok": True})

        data = self.read_json()
        review = re.fullmatch(REVIEW_ROUTE, path)
        if review:
            ident, mode, case_id = review.groups()
            if mode == "human-review":
                return self.send_json(space.human_review(ident, case_id, data))
            judge = saved_judge(data.get("profile_id"), space.connections)
            return self.send_json({"id": space.model_review(ident, case_id, judge)}, 202)
        if path == "/api/demo":
            return self.send_json({"id": space.demo()})
        if path == "/api/generate":
            topic, count = data["topic"], data["count"]
            if not isinstance(topic, str) or not topic.strip() or len(topic) > 1500 \
                    or type(count) is not int or not 1 <= count <= 12:
                raise ValueError("请输入主题和 1–12 条用例数量")
            return self.send_json(generate_model_cases(judge_from(data["model"], space.connections),
                                                        topic, count, data.get("category")))
        if path == "/api/endpoint-models":
            return self.send_json(list_endpoint_models(data.get("provider", ""),
                                                       data.get("base_url", ""),
                                                       space.connections.key_for(data)))
        if path == "/api/connections":
            return self.send_json(space.connections.save(data))
        if path == "/api/verify-model":
            settings = data["model"]
            actual = verify_vision(judge_from(settings, space.connections))
            space.connections.note_verification(settings, actual)
            return self.send_json({"model": actual})
        if path == "/api/prepare":
            return self.send_json({"id": space.prepare(data["cases"], data["generator"], data.get("category"))})
        if path == "/api/generate-videos":
            return self.send_json({"id": space.generate_videos(data)}, 202)
        if path == "/api/start":
            ident = data["id"]
            if not isinstance(ident, str) or not re.fullmatch("[a-f0-9]{32}", ident):
                raise ValueError("无效任务 ID")
            space.start(ident, evaluation_judge(data, space.connections))
            return self.send_json({"id": ident})
        return self.send_json({"error": "接口不存在"}, 404)

    def send_video(self, video):
        size = video.stat().st_size
        if not 0 < size <= MAX_CLIP_BYTES:
            raise ValueError("视频大小无效")
        match = re.fullmatch(r"bytes=(\d+)-(\d*)", self.headers.get("Range", ""))
        if not match:
            return self.send_bytes(video.read_bytes(), "video/mp4",
                                   headers=(("Accept-Ranges", "bytes"),))
        start = int(match[1])
        end = min(int(match[2]), size - 1) if match[2] else size - 1
        if not 0 <= start <= end:
            return self.send_bytes(b"", "video/mp4", 416, (("Content-Range", f"bytes */{size}"),))
        with video.open("rb") as handle:
            handle.seek(start)
            data = handle.read(end - start + 1)
        self.send_bytes(data, "video/mp4", 206,
                        (("Accept-Ranges", "bytes"), ("Content-Range", f"bytes {start}-{end}/{size}")))


def serve(root, port, evaluate, launch=True, benchmark_db=None):
    with WorkspaceServer(port, Workspace(root, evaluate, benchmark_db)) as server:
        url = f"http://{server.host}"
        print(f"VLM 工作台 → {url}", flush=True)
        if launch:
            webbrowser.open(url)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


def builtin_cases(category):
    category = validate_category(category)
    cases = generate_cases()
    if category == "general":
        return cases
    title = CATEGORIES[category][0]
    styled = [{**case, "category": category, "prompt": f"{title}短片。{case['prompt']}"} for case in cases]
    return [CASE, *styled] if category == "cartoon" else styled
