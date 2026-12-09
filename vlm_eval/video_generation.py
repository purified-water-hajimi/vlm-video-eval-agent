"""Render local media or invoke a configured video generation service."""

import json
import os
import re
import time
from http.client import HTTPException
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.error import HTTPError, URLError
from urllib.parse import urljoin, urlsplit
from urllib.request import ProxyHandler, Request, build_opener

from .judge import MAX_CLIP_BYTES, NoRedirects, probe
from .moon_post import render
from .providers import validate_key


WAN_MODEL = "wan2.6-t2v"
WAN_BASE = "https://dashscope.aliyuncs.com"
WAN_DOMAIN = re.compile(
    r"(?:dashscope(?:-intl)?|[a-z0-9-]+\.(?:cn-beijing|ap-southeast-1|us-east-1|eu-central-1)\.maas)\.aliyuncs\.com"
)
OSS_DOMAIN = re.compile(r"[a-z0-9-]+\.oss-[a-z0-9-]+\.aliyuncs\.com")
TASK_ID = re.compile(r"[a-zA-Z0-9_-]{1,128}")
POLL_INTERVAL = 15


def save_mp4(path, produce):
    """Only publish a complete file that the evaluator can read."""
    with TemporaryDirectory(prefix=".render-", dir=path.parent) as folder:
        candidate = Path(folder) / path.name
        produce(candidate)
        media = probe(candidate)
        candidate.replace(path)
    return media


def render_local(path):
    try:
        return save_mp4(path, render)
    except ModuleNotFoundError as exc:
        if exc.name != "PIL":
            raise
        raise ValueError("本地渲染需要 Pillow，请运行 python -m pip install Pillow") from exc


def write_mp4(response, path):
    with path.open("xb") as output:
        remaining = MAX_CLIP_BYTES
        while chunk := response.read(min(256 * 1024, remaining + 1)):
            remaining -= len(chunk)
            if remaining < 0:
                raise ValueError(f"成片超过 {MAX_CLIP_BYTES // 1024**2} MiB，请缩短视频或降低分辨率")
            output.write(chunk)


def endpoint_parts(value):
    if not isinstance(value, str) or len(value) > 8192 or any(char.isspace() or ord(char) < 32 for char in value):
        raise ValueError("生成服务地址无效")
    parts = urlsplit(value)
    if (not parts.hostname or parts.username is not None or parts.password is not None
            or parts.fragment or parts.port == 0):
        raise ValueError("请输入没有账号密码或锚点的 HTTP(S) 地址")
    if parts.scheme != "https" and (
        parts.scheme != "http" or parts.hostname not in ("127.0.0.1", "localhost", "::1")
    ):
        raise ValueError("远程视频服务须使用 HTTPS，本机可用 HTTP")
    return parts


def origin(parts):
    return parts.scheme, parts.hostname, parts.port or (443 if parts.scheme == "https" else 80)


class HttpVideoGenerator:
    """POST a case to a user-supplied endpoint, then collect an MP4."""

    def __init__(self, settings, model):
        self.url = settings.get("url", "").strip()
        self.origin = origin(endpoint_parts(self.url))
        self.model = model.strip() if isinstance(model, str) else model
        self.key = validate_key(settings.get("api_key", ""))
        download = settings.get("download_origin", "").strip()
        self.download_origin = None
        if download:
            parts = endpoint_parts(download)
            if parts.path not in ("", "/") or parts.query:
                raise ValueError("下载来源只填协议、域名和可选端口")
            self.download_origin = origin(parts)
        if self.origin[1] in ("127.0.0.1", "localhost", "::1"):
            self.opener = build_opener(ProxyHandler({}), NoRedirects)
        else:
            self.opener = build_opener(NoRedirects)

    def resolve(self, base, value, *, download=False):
        if not isinstance(value, str) or not value or value != value.strip():
            raise ValueError("生成服务未返回有效的任务或视频地址")
        target = urljoin(base, value)
        allowed = {self.origin, self.download_origin} if download else {self.origin}
        if origin(endpoint_parts(target)) not in allowed:
            raise ValueError("生成服务返回了未配置的地址。任务查询须同源，跨域取件须填写下载来源")
        return target

    def exchange(self, url, path, payload=None, *, download=False):
        same_origin = origin(endpoint_parts(url)) == self.origin
        headers = {"Authorization": f"Bearer {self.key}"} if same_origin and self.key else {}
        headers["Accept"] = "video/mp4, application/json"
        if payload is not None:
            headers["Content-Type"] = "application/json"
        request = Request(url, data=payload, headers=headers)
        try:
            with self.opener.open(request, timeout=120 if payload is not None else 30) as response:
                if response.status == 200 and response.headers.get_content_type() in (
                    "video/mp4", "application/mp4", "application/octet-stream",
                ):
                    return save_mp4(path, lambda temp: write_mp4(response, temp)), None, None
                if download:
                    raise ValueError("视频下载响应没有返回 MP4")
                data = response.read(256 * 1024 + 1)
                if len(data) > 256 * 1024:
                    raise ValueError("生成服务的任务结果超过大小限制")
                try:
                    job = json.loads(data) if data else {}
                except ValueError as exc:
                    raise ValueError("生成接口应返回 MP4 或任务 JSON") from exc
                if not isinstance(job, dict):
                    raise ValueError("生成服务的任务结果须为 JSON 对象")
                return None, job, response.headers.get("Location") if response.status == 202 else None
        except HTTPError as exc:
            code = exc.code
            exc.close()
            raise ValueError(f"自定义生成服务 HTTP {code}，请检查 URL 或授权") from exc
        except (OSError, HTTPException) as exc:
            step = "生成提交结果未知，请先查看生成服务的任务记录" if payload is not None else "查询或下载视频失败"
            raise ValueError(step) from exc

    def generate(self, prompt, path, submitted):
        current = self.url
        payload = json.dumps({"case_id": path.stem, "model": self.model, "prompt": prompt},
                             ensure_ascii=False).encode("utf-8")
        media, job, location = self.exchange(current, path, payload)
        if media is not None:
            return media
        task_id = job.get("task_id")
        if isinstance(task_id, str) and TASK_ID.fullmatch(task_id):
            submitted(task_id)
        deadline = time.monotonic() + 900
        polled = False
        while True:
            status = job.get("status")
            if status in ("failed", "canceled", "cancelled"):
                raise ValueError("自定义视频生成任务失败，请查看生成服务日志")
            if job.get("video_url"):
                url = self.resolve(current, job["video_url"], download=True)
                media, _, _ = self.exchange(url, path, download=True)
                return media
            if status in ("succeeded", "completed"):
                raise ValueError("生成任务报告已完成，但没有返回 MP4 或 video_url")
            next_url = job.get("status_url") or location
            if next_url:
                current = self.resolve(current, next_url)
            elif not (polled and status in ("queued", "pending", "running", "processing")):
                raise ValueError("生成接口须返回 MP4、video_url 或任务状态地址")
            if time.monotonic() >= deadline:
                raise ValueError("等待自定义生成已超过 15 分钟，请先检查已有任务")
            time.sleep(min(2, max(0, deadline - time.monotonic())))
            media, job, location = self.exchange(current, path)
            if media is not None:
                return media
            polled = True


class WanVideoGenerator:
    def __init__(self, settings):
        base = (settings.get("base_url") or WAN_BASE).strip().lower().rstrip("/")
        if not base.startswith("https://") or not WAN_DOMAIN.fullmatch(base.removeprefix("https://")):
            raise ValueError("请填写万相的 HTTPS 服务域名，不带路径")
        duration = settings.get("duration", 5)
        if type(duration) is not int or not 2 <= duration <= 15:
            raise ValueError("万相视频时长须为 2–15 秒的整数")
        self.key = validate_key(settings.get("api_key") or os.environ.get("DASHSCOPE_API_KEY", ""))
        if not self.key:
            raise ValueError("请填写万相 API Key，或在服务环境设置 DASHSCOPE_API_KEY")
        self.base = base + "/api/v1"
        self.duration = duration
        self.opener = build_opener(NoRedirects)

    def request(self, route, payload=None):
        headers = {"Authorization": f"Bearer {self.key}"}
        data = None
        if payload is not None:
            headers.update({"Content-Type": "application/json", "X-DashScope-Async": "enable"})
            data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        request = Request(self.base + route, data=data, headers=headers)
        try:
            with self.opener.open(request, timeout=25) as response:
                result = json.loads(response.read(512 * 1024 + 1))["output"]
            if not isinstance(result, dict):
                raise ValueError
        except HTTPError as exc:
            status = exc.code
            exc.close()
            raise ValueError(f"万相 API HTTP {status}") from exc
        except (URLError, OSError, HTTPException) as exc:
            step = "提交状态未知，请先检查百炼任务记录" if data else "查询任务超时"
            raise ValueError(f"万相{step}") from exc
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError("万相 API 没有返回有效的任务数据") from exc
        return result

    def download(self, url, path):
        parts = urlsplit(url if isinstance(url, str) else "")
        if (parts.scheme != "https" or not OSS_DOMAIN.fullmatch(parts.netloc)
                or not parts.path.lower().endswith(".mp4")):
            raise ValueError("万相未返回可用的 MP4 下载地址")
        try:
            # The signed object URL already contains its own authorization.
            with self.opener.open(url, timeout=30) as response:
                write_mp4(response, path)
        except HTTPError as exc:
            status = exc.code
            exc.close()
            raise ValueError(f"下载万相 MP4 失败（HTTP {status}）") from exc
        except (URLError, OSError, HTTPException) as exc:
            raise ValueError("下载或保存万相 MP4 失败") from exc

    def generate(self, prompt, path, submitted):
        output = self.request("/services/aigc/video-generation/video-synthesis", {
            "model": WAN_MODEL, "input": {"prompt": prompt},
            "parameters": {"size": "1280*720", "duration": self.duration, "prompt_extend": False},
        })
        task = output.get("task_id")
        if not isinstance(task, str) or not TASK_ID.fullmatch(task):
            raise ValueError("万相 API 没有返回有效的任务 ID")
        submitted(task)
        deadline = time.monotonic() + 900
        while time.monotonic() < deadline:
            if output.get("task_status") == "SUCCEEDED":
                return save_mp4(path, lambda temp: self.download(output.get("video_url"), temp))
            if output.get("task_status") not in ("PENDING", "RUNNING", None):
                raise ValueError("万相视频任务未成功，请按任务 ID 查看百炼记录")
            time.sleep(POLL_INTERVAL)
            output = self.request(f"/tasks/{task}")
        raise ValueError("等待万相生成已超过 15 分钟，请按任务 ID 查看百炼记录")
