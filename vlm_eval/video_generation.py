"""Render a local challenge or download a generated Wan MP4."""

import json
import os
import re
import time
from http.client import HTTPException
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import Request, build_opener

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
            with self.opener.open(url, timeout=30) as response, path.open("xb") as output:
                remaining = MAX_CLIP_BYTES
                while chunk := response.read(min(256 * 1024, remaining + 1)):
                    remaining -= len(chunk)
                    if remaining < 0:
                        raise ValueError(f"成片超过 {MAX_CLIP_BYTES // 1024**2} MiB，请缩短视频时长")
                    output.write(chunk)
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
