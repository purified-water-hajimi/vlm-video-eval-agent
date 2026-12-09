"""Use the same SQLite file for assignments, atomic reviews and ELO."""

import csv
import io
import json
import random
import secrets
import time
import unicodedata
from collections import defaultdict
from itertools import combinations
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, StrictInt
from starlette.middleware.trustedhost import TrustedHostMiddleware

from ..common import REVIEW_DIMENSIONS, database, fingerprint
from ..report import report_data, review_rows

COOKIE = "benchmark_session"
WINDOW = 600


class Login(BaseModel):
    reviewer: str = Field(min_length=1, max_length=64)


class Vote(BaseModel):
    outcome: Literal["a", "b", "tie", "score", "skip"]
    score: StrictInt | None = Field(default=None, ge=1, le=5)
    comment: str = Field(default="", max_length=2000)


def session_for(db, request):
    return db.execute("SELECT * FROM sessions WHERE id=?", (request.cookies.get(COOKIE),)).fetchone()


def active_session(db, request):
    session = session_for(db, request)
    if session is None:
        raise HTTPException(401, "请先填写评审员代号")
    return session


def video_path(video):
    path = Path(video["path"])
    try:
        if path.is_file():
            stat = path.stat()
            if (stat.st_size, stat.st_mtime_ns) == (video["size"], video["mtime_ns"]):
                return path
    except OSError:
        pass
    return None


def lookup_video(db, video_id):
    return db.execute("SELECT * FROM videos WHERE id=?", (video_id,)).fetchone()


def choose_assignment(db, session, mode):
    reviewer_key = session["reviewer_key"]
    pending = db.execute("""SELECT a.* FROM assignments a LEFT JOIN reviews h ON h.assignment_id=a.id
        WHERE a.reviewer_key=? AND a.mode=? AND h.id IS NULL ORDER BY a.started""", (reviewer_key, mode))
    for assignment in pending:
        if all(video_path(lookup_video(db, assignment[key])) for key in ("video_a", "video_b") if assignment[key]):
            return assignment
    seen = {row[0] for row in db.execute("SELECT item_key FROM assignments WHERE reviewer_key=? AND mode=?",
                                        (reviewer_key, mode))}
    groups = defaultdict(dict)
    for video in db.execute("""SELECT v.*, r.protocol FROM videos v JOIN runs r ON r.id=v.run_id
        WHERE NOT EXISTS (SELECT 1 FROM scores s WHERE s.video_id=v.id AND s.status='invalid_video') ORDER BY v.id"""):
        if video["run_id"] not in groups[video["protocol"], video["prompt_id"]] and video_path(video):
            groups[video["protocol"], video["prompt_id"]][video["run_id"]] = video
    eligible = []
    for (protocol, prompt_id), videos in groups.items():
        candidates = combinations(videos.values(), 2) if mode == "pair" else ((video, None) for video in videos.values())
        for left, right in candidates:
            identities = sorted([left["run_id"], right["run_id"]]) if right else [left["run_id"]]
            item_key = fingerprint([protocol, prompt_id, identities])
            if item_key not in seen:
                eligible.append((item_key, left, right))
    if not eligible:
        return None
    item_key, left, right = random.choice(eligible)
    if right is not None and random.getrandbits(1):
        left, right = right, left
    assignment_id = secrets.token_urlsafe(18)
    db.execute("INSERT INTO assignments VALUES(?,?,?,?,?,?,?,?,?,?)", (
        assignment_id, session["id"], reviewer_key, mode, left["protocol"], left["dimension"], item_key,
        left["id"], right["id"] if right is not None else None, time.time()))
    return db.execute("SELECT * FROM assignments WHERE id=?", (assignment_id,)).fetchone()


def update_elo(db, assignment, outcome):
    models = [db.execute("SELECT r.model FROM runs r JOIN videos v ON v.run_id=r.id WHERE v.id=?",
                         (assignment[key],)).fetchone()[0] for key in ("video_a", "video_b")]
    actual = {"a": 1, "tie": 0.5, "b": 0}[outcome]
    for dimension in ("overall", assignment["dimension"]):
        keys = [(assignment["protocol"], dimension, model) for model in models]
        current = [db.execute("SELECT elo FROM ratings WHERE protocol=? AND dimension=? AND model=?", key).fetchone()
                   for key in keys]
        left, right = [row[0] if row else 1500.0 for row in current]
        expected = 1 / (1 + 10 ** ((right - left) / 400))
        delta = 32 * (actual - expected)
        db.executemany("""INSERT INTO ratings(protocol,dimension,model,elo,votes) VALUES(?,?,?,?,1)
            ON CONFLICT(protocol,dimension,model) DO UPDATE SET elo=excluded.elo,votes=ratings.votes+1""",
            [(*keys[0], left + delta), (*keys[1], right - delta)])


def safe_csv_cell(value):
    if isinstance(value, str) and (value.lstrip().startswith(("=", "+", "-", "@")) or value.startswith(("\t", "\r"))):
        return "'" + value
    return value


def create_app(path, admin_key):
    app = FastAPI(title="视频生成 Benchmark", docs_url=None, redoc_url=None, openapi_url=None)

    @app.middleware("http")
    async def local_requests(request, call_next):
        origin = request.headers.get("origin")
        same_origin = origin is None or origin == f"{request.url.scheme}://{request.headers.get('host')}"
        if not same_origin or (request.method == "POST" and request.headers.get("x-benchmark-workspace") != "1"):
            return JSONResponse({"detail": "只能从本机盲评工作台访问"}, status_code=403)
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Content-Security-Policy"] = "frame-ancestors 'none'; object-src 'none'; base-uri 'none'"
        return response

    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"])

    def require_admin(request):
        supplied = request.headers.get("x-benchmark-admin", "")
        if not secrets.compare_digest(supplied.encode(), admin_key.encode()):
            raise HTTPException(403, "后台访问码无效")

    @app.get("/")
    def index():
        return FileResponse(Path(__file__).with_name("index.html"), headers={"Cache-Control": "no-store"})

    @app.post("/api/session")
    def login(data: Login, request: Request, response: Response):
        reviewer = unicodedata.normalize("NFKC", data.reviewer).strip()
        if not reviewer or len(reviewer) > 64 or not reviewer.isprintable():
            raise HTTPException(422, "请输入有效的评审员代号")
        reviewer_key = reviewer.casefold()
        with database(path, write=True) as db:
            existing = session_for(db, request)
            if existing and existing["reviewer_key"] == reviewer_key:
                return {"reviewer": existing["reviewer"]}
            session_id = secrets.token_urlsafe(24)
            db.execute("INSERT INTO sessions VALUES(?,?,?)", (session_id, reviewer, reviewer_key))
        response.set_cookie(COOKIE, session_id, httponly=True, samesite="strict", max_age=30 * 86400)
        return {"reviewer": reviewer}

    @app.get("/api/session")
    def who(request: Request):
        with database(path) as db:
            session = session_for(db, request)
            return {"reviewer": session["reviewer"] if session else None}

    @app.post("/api/next/{mode}")
    def next_item(mode: Literal["pair", "single"], request: Request):
        with database(path, write=True) as db:
            session = active_session(db, request)
            assignment = choose_assignment(db, session, mode)
            if assignment is None:
                return {"assignment": None}
            case = json.loads(lookup_video(db, assignment["video_a"])["prompt"])
            assignment_id = assignment["id"]
            return {"assignment": assignment_id, "prompt": case["prompt"],
                    "dimension": REVIEW_DIMENSIONS[assignment["dimension"]], "checkpoints": case["checkpoints"],
                    "videos": [f"/media/{assignment_id}/{side}" for side in ("a", "b")[:2 if mode == "pair" else 1]]}

    @app.get("/media/{assignment_id}/{side}")
    def media(assignment_id: str, side: Literal["a", "b"], request: Request):
        with database(path) as db:
            session = active_session(db, request)
            assignment = db.execute("SELECT * FROM assignments WHERE id=? AND reviewer_key=?",
                                    (assignment_id, session["reviewer_key"])).fetchone()
            if not assignment or assignment[f"video_{side}"] is None:
                raise HTTPException(404, "没有该评审视频")
            target = video_path(lookup_video(db, assignment[f"video_{side}"]))
        if target is None:
            raise HTTPException(404, "视频文件已移动或修改，请重新导入")
        return FileResponse(target, headers={"Cache-Control": "no-store"})

    @app.post("/api/review/{assignment_id}")
    def submit(assignment_id: str, data: Vote, request: Request):
        ip = request.client.host if request.client else "unknown"
        with database(path, write=True) as db:
            now = time.time()
            session = active_session(db, request)
            assignment = db.execute("SELECT * FROM assignments WHERE id=? AND reviewer_key=?",
                                    (assignment_id, session["reviewer_key"])).fetchone()
            if not assignment:
                raise HTTPException(404, "没有该评审任务")
            if db.execute("SELECT 1 FROM reviews WHERE assignment_id=?", (assignment_id,)).fetchone():
                raise HTTPException(409, "这条评审已提交")
            valid = ("a", "b", "tie", "skip") if assignment["mode"] == "pair" else ("score", "skip")
            if data.outcome not in valid or (data.outcome == "score") != (data.score is not None):
                raise HTTPException(422, "评分与评审模式不匹配")
            if data.outcome != "skip" and any(not video_path(lookup_video(db, assignment[key]))
                    for key in ("video_a", "video_b") if assignment[key]):
                raise HTTPException(410, "视频已移动或修改，可跳过该题")
            if (db.execute("SELECT count(*) FROM reviews WHERE ip=? AND submitted>?", (ip, now - WINDOW)).fetchone()[0] >= 120
                    or db.execute("""SELECT count(*) FROM reviews h JOIN assignments a ON a.id=h.assignment_id
                        WHERE a.reviewer_key=? AND h.submitted>?""", (session["reviewer_key"], now - WINDOW)).fetchone()[0] >= 30):
                raise HTTPException(429, "提交过于频繁，请稍后再试")
            db.execute("""INSERT INTO reviews(assignment_id,outcome,score,comment,ip,elapsed_seconds,submitted,session_id)
                VALUES(?,?,?,?,?,?,?,?)""", (assignment_id, data.outcome, data.score, data.comment, ip,
                                              max(0, now - assignment["started"]), now, session["id"]))
            if assignment["mode"] == "pair" and data.outcome != "skip":
                update_elo(db, assignment, data.outcome)
        return {"saved": True}

    @app.get("/api/admin")
    def admin(request: Request):
        require_admin(request)
        with database(path) as db:
            return report_data(db)

    @app.get("/api/admin/reviews.csv")
    def export(request: Request):
        require_admin(request)
        with database(path) as db:
            rows = review_rows(db)
            buffer = io.StringIO()
            writer = csv.writer(buffer)
            writer.writerow([column[0] for column in rows.description])
            writer.writerows([safe_csv_cell(value) for value in row] for row in rows)
        return Response("\ufeff" + buffer.getvalue(), media_type="text/csv; charset=utf-8",
                        headers={"Content-Disposition": 'attachment; filename="reviews.csv"'})

    return app
