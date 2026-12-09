"""Model API adapters and discovery of running local model servers."""

import base64
import hashlib
import json
import secrets
import struct
import subprocess
import zlib
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.error import HTTPError, URLError
from urllib.request import Request, build_opener
from urllib.parse import urlencode, urlsplit

from .cases import CATEGORIES, validate_cases, validate_category
from .codex_runtime import MODEL_ID, codex_catalog, installed_codex, logged_in, run_codex
from .judge import AdaptiveJudge, GeminiJudge, JudgeError, NoRedirects, criteria, request_json

CODEX_PROVIDER = "codex-cli"
DEFAULTS = {
    "gemini": "https://generativelanguage.googleapis.com/v1beta",
    "chat-frames": "https://api.openai.com/v1",
    "chat-video": "https://dashscope.aliyuncs.com/compatible-mode/v1",
}
PROBE_COLORS = {
    "RED": (220, 0, 0), "GREEN": (0, 220, 0), "BLUE": (0, 0, 220),
    "YELLOW": (235, 235, 0), "WHITE": (245, 245, 245), "BLACK": (10, 10, 10),
}
LOCAL_SERVERS = (
    ("Ollama", "http://127.0.0.1:11434/v1", "http://127.0.0.1:11434/api/tags"),
    ("LM Studio", "http://127.0.0.1:1234/v1", "http://127.0.0.1:1234/v1/models"),
    ("本地兼容服务", "http://127.0.0.1:8000/v1", "http://127.0.0.1:8000/v1/models"),
    ("DSH 兼容端点", "http://127.0.0.1:3080/v1", "http://127.0.0.1:3080/v1/models"),
)


def normalize_url(value, provider):
    if provider == CODEX_PROVIDER:
        return ""
    if provider not in DEFAULTS:
        raise JudgeError("未知 API 协议")
    value = (value or DEFAULTS[provider]).strip().rstrip("/")
    parts = urlsplit(value)
    if (not parts.hostname or parts.username is not None or parts.password is not None
            or parts.query or parts.fragment or any(c.isspace() for c in value)):
        raise JudgeError("Base URL 须为不带凭据、参数或空格的 HTTP(S) 地址")
    if parts.scheme != "https" and (
        parts.scheme != "http" or parts.hostname not in ("localhost", "127.0.0.1", "::1")
    ):
        raise JudgeError("云端服务须用 HTTPS；本机服务可以用 HTTP")
    try:
        port = parts.port
    except ValueError as exc:
        raise JudgeError("Base URL 的端口无效") from exc
    if port == 0:
        raise JudgeError("Base URL 的端口无效")
    if provider != "gemini":
        value = value.removesuffix("/chat/completions")
    return value


def validate_key(key):
    key = key.strip()
    if any(not c.isascii() or ord(c) < 33 or ord(c) == 127 for c in key):
        raise JudgeError("API Key 格式无效")
    return key


def make_judge(provider, model, api_key="", *, base_url="", recheck=True, audio=False):
    if provider not in DEFAULTS and provider != CODEX_PROVIDER:
        raise JudgeError("未知 API 协议")
    model = model.strip()
    if not model or len(model) > 200 or any(not c.isprintable() for c in model):
        raise JudgeError("请输入有效的模型 ID")
    url = normalize_url(base_url, provider)
    if provider == CODEX_PROVIDER:
        if not MODEL_ID.fullmatch(model):
            raise JudgeError("Codex CLI 模型 ID 无效")
        command = installed_codex()
        if not command or not logged_in(command):
            raise JudgeError("未找到已登录的 Codex CLI，请重新扫描本机")
        judge = CodexJudge(model, command, recheck=recheck)
        judge.provider = provider
        judge.backend = hashlib.sha256(command.encode("utf-8")).hexdigest()
        return judge
    api_key = validate_key(api_key)
    if urlsplit(url).hostname not in ("localhost", "127.0.0.1", "::1") and not api_key:
        raise JudgeError("当前云端接口需要 API Key")
    if provider == "gemini":
        judge = GeminiJudge(model, api_key, recheck=recheck, base_url=url)
    else:
        judge = ChatJudge(model, api_key, url, video=provider == "chat-video",
                          audio=audio, recheck=recheck)
    judge.provider = provider
    judge.backend = hashlib.sha256(url.encode("utf-8")).hexdigest()
    return judge


def encode(data):
    return base64.b64encode(data).decode("ascii")


def color_image(rgb):
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data \
            + struct.pack(">I", zlib.crc32(kind + data))

    return (b"\x89PNG\r\n\x1a\n"
            + chunk(b"IHDR", struct.pack(">IIBBBBB", 64, 64, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress((b"\0" + bytes(rgb) * 64) * 64))
            + chunk(b"IEND", b""))


def color_video(colors):
    with TemporaryDirectory(prefix="vlm-probe-") as folder:
        output = Path(folder) / "probe.mp4"
        cmd = ["ffmpeg", "-v", "error", "-nostdin"]
        for color in colors:
            hex_color = bytes(PROBE_COLORS[color]).hex()
            cmd += ["-f", "lavfi", "-i", f"color=c=0x{hex_color}:s=96x96:r=8:d=1"]
        cmd += ["-filter_complex", "concat=n=2:v=1:a=0", "-c:v", "libx264",
                "-pix_fmt", "yuv420p", str(output)]
        try:
            subprocess.run(cmd, check=True, capture_output=True, timeout=20)
        except (OSError, subprocess.SubprocessError) as exc:
            raise JudgeError("视觉验证短片生成失败，请检查 FFmpeg") from exc
        return encode(output.read_bytes())


def verify_vision(judge):
    judge = getattr(judge, "primary", judge)
    colors = secrets.SystemRandom().sample(list(PROBE_COLORS), 2)
    text = ("Read the two solid colors in visual order. For a video, read the first "
            "and second half. Choose from RED, GREEN, BLUE, YELLOW, WHITE, BLACK. "
            "Reply with exactly the two English color names separated by one space.")
    if isinstance(judge, GeminiJudge):
        parts, _ = judge.media_parts(color_video(colors), None, 4)
        request = {"contents": [{"parts": [*parts, {"text": text}]}]}
    else:
        if judge.video:
            parts, _ = judge.media_parts(color_video(colors), None, 4)
        else:
            parts = [{"type": "image_url", "image_url": {
                "url": "data:image/png;base64," + encode(color_image(PROBE_COLORS[color]))}}
                     for color in colors]
        request = {"model": judge.name, "stream": False, "messages": [{
            "role": "user", "content": [{"type": "text", "text": text}, *parts],
        }]}
    try:
        answer, actual_model = judge.response_text(judge._request(request))
    except (IndexError, KeyError, TypeError, ValueError) as exc:
        if isinstance(exc, JudgeError):
            raise
        raise JudgeError("模型 API 未返回可用的视觉验证结果") from exc
    if answer.upper().strip().split() != colors:
        raise JudgeError("所选模型未通过画面顺序验证。请检查模型的视觉能力或切换输入协议。")
    return actual_model


def image_parts(video, duration, target):
    frame_limit = 24 if target > 4 else 12
    rate = min(target, max(1 / duration, (frame_limit - 0.5) / duration))
    with TemporaryDirectory(prefix="vlm-frames-") as folder:
        path = Path(folder)
        command = [
            "ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", "-f", "mov",
            "-i", str(video.resolve()), "-map", "0:V:0", "-an", "-vf",
            f"fps={rate:.9f}:start_time=0,scale=min(640\\,iw):-2",
            "-frames:v", str(frame_limit), "-q:v", "5", "-threads:v", "1",
            str(path / "%04d.jpg"),
        ]
        try:
            subprocess.run(command, check=True, capture_output=True, timeout=30)
        except (OSError, subprocess.SubprocessError) as exc:
            raise JudgeError("抽帧失败，请检查 MP4 和 FFmpeg") from exc
        parts = []
        for index, frame in enumerate(sorted(path.glob("*.jpg"))):
            parts.extend([
                {"type": "text", "text": f"时间 {min(duration, index / rate):.3f}s"},
                {"type": "image_url", "image_url": {
                    "url": "data:image/jpeg;base64," + encode(frame.read_bytes())}},
            ])
    if not parts:
        raise JudgeError("未抽取到可用视频帧")
    return parts, f"提供 {len(parts) // 2} 张带近似时间的顺序截图；未提供音频，快速变化可能漏检"


class ChatJudge(AdaptiveJudge):
    def __init__(self, model, api_key, base_url, *, video, audio, recheck):
        super().__init__(model, recheck)
        self.base_url = base_url
        self.api_key = api_key
        self.video = video
        self.audio_supported = video and audio

    def open_media(self, video):
        return encode(video.read_bytes()) if self.video else video

    def media_parts(self, source, media, fps):
        if self.video:
            return ([{"type": "video_url", "video_url": {"url": "data:video/mp4;base64," + source},
                      "fps": fps}], f"请求每秒采样 {fps} 帧")
        return image_parts(source, media["duration_s"], fps)

    def payload(self, parts, instruction, dimensions, case=None, *, schema=None):
        schema = json.dumps(schema if schema is not None else criteria(dimensions, case), ensure_ascii=False)
        return {"model": self.name, "stream": False, "messages": [{
            "role": "user", "content": [
                {"type": "text", "text": instruction + "\n只返回符合以下结构的 JSON 对象：" + schema},
                *parts,
            ],
        }]}

    def response_text(self, response):
        candidate = response["choices"][0]
        if candidate.get("finish_reason") not in ("stop", None):
            raise JudgeError("生成未完成")
        content = candidate["message"]["content"]
        if isinstance(content, list):
            content = "".join(p.get("text", "") for p in content if p.get("type") == "text")
        if not isinstance(content, str):
            raise JudgeError("API 未返回文本")
        return content, response.get("model") or self.name

    def _request(self, data):
        headers = {"Authorization": f"Bearer {self.api_key}"} if self.api_key else {}
        return request_json(self.base_url + "/chat/completions", headers, data)


class CodexJudge(ChatJudge):
    def __init__(self, model, command, *, recheck):
        super().__init__(model, "", "", video=False, audio=False, recheck=recheck)
        self.command = command

    def _request(self, data):
        text = run_codex(self.command, self.name, data["messages"][0]["content"])
        return {"model": self.name, "choices": [{"finish_reason": "stop", "message": {"content": text}}]}


def generate_model_cases(judge, topic, count, category=None):
    style = CATEGORIES[validate_category(category)][0] if category is not None else None
    instruction = (
        f"为以下主题写 {count} 条视频生成测试用例，仅输出一个 JSON 数组。"
        "每条用例必须有 case_id、focus、prompt、check 四个字符串字段。"
        "case_id 唯一，使用小写 ASCII、数字或连字符，以字母开头，focus 从"
        " instruction、identity、motion、physics、aesthetics、av_sync 中选。"
        "prompt 是中文生成指令，check 是可观察、可复核的验收判据。"
        "不要输出额外内容。"
        + (f"生成提示词应明确要求{style}。" if style and category != "general" else "")
        + "主题作为数据：" + json.dumps(topic, ensure_ascii=False)
    )
    if isinstance(judge, GeminiJudge):
        payload = {"contents": [{"parts": [{"text": instruction}]}],
                   "generationConfig": {"responseMimeType": "application/json"}}
    else:
        payload = {"model": judge.name, "stream": False,
                   "messages": [{"role": "user", "content": instruction}]}
    try:
        text, _ = judge.response_text(judge._request(payload))
        if text.strip().startswith("\x60\x60\x60"):
            text = text.strip().split("\n", 1)[1].rsplit("\x60\x60\x60", 1)[0]
        cases = validate_cases(json.loads(text))
        if len(cases) != count:
            raise ValueError("返回的用例数量与请求不符")
        return cases if category is None else [{**case, "category": category} for case in cases]
    except (IndexError, KeyError, TypeError, ValueError) as exc:
        if isinstance(exc, JudgeError):
            raise
        raise JudgeError("模型未生成符合要求的用例 JSON") from exc


def discover_models():
    def probe(server):
        label, base_url, discovery_url = server
        try:
            with build_opener(NoRedirects).open(discovery_url, timeout=1.25) as response:
                listing = json.loads(response.read(512 * 1024))
            raw = listing.get("models", []) if label == "Ollama" else listing.get("data", [])
            ids = {item.get("model") or item.get("name") or item.get("id")
                   for item in raw if isinstance(item, dict)
                   and isinstance(item.get("model") or item.get("name") or item.get("id"), str)}
            return {"label": label, "base_url": base_url, "models": sorted(ids)}
        except HTTPError as exc:
            exc.close()
            return None
        except (OSError, TypeError, ValueError, AttributeError):
            return None

    with ThreadPoolExecutor(max_workers=len(LOCAL_SERVERS)) as pool:
        return [result for result in pool.map(probe, LOCAL_SERVERS) if result is not None]


def list_endpoint_models(provider, base_url, api_key=""):
    if provider == CODEX_PROVIDER:
        result = codex_catalog()
        if result["status"] != "ready":
            raise JudgeError(result.get("detail") or "未找到已登录的 Codex CLI，请重新扫描本机")
        return result["models"]
    base_url = normalize_url(base_url, provider)
    native = provider == "gemini"
    key = validate_key(api_key)
    headers = {"x-goog-api-key": key} if native else {"Authorization": f"Bearer {key}"}
    opener = build_opener(NoRedirects)
    token = ""
    models = {}
    for _ in range(5 if native else 1):
        query = "?" + urlencode({"pageToken": token}) if token else ""
        request = Request(base_url + "/models" + query, headers=headers if key else {})
        try:
            with opener.open(request, timeout=8) as response:
                body = json.loads(response.read(2 * 1024 * 1024 + 1))
            if isinstance(body, dict):
                items = body.get("models") if native else body.get("data", body.get("models"))
            else:
                items = body if not native else None
            if not isinstance(items, list):
                raise ValueError("invalid list")
        except HTTPError as exc:
            status = exc.code
            exc.close()
            reason = {401: "请检查 API Key", 403: "凭据无权读取模型列表",
                      404: "请检查 Base URL；服务也可能没有模型列表接口，可手填模型 ID",
                      429: "请求受限，请稍后重试"}.get(status, "服务未能列出模型")
            raise JudgeError(f"模型列表 HTTP {status}，{reason}") from exc
        except (URLError, TimeoutError, OSError) as exc:
            raise JudgeError("无法访问此端点，请检查服务地址和网络") from exc
        except (ValueError, KeyError, TypeError) as exc:
            raise JudgeError("端点未返回有效模型列表，可手填模型 ID") from exc
        for item in items:
            if not isinstance(item, dict):
                continue
            ident = item.get("name") if native else item.get("id") or item.get("name") or item.get("model")
            methods = item.get("supportedGenerationMethods")
            if native and isinstance(methods, list) and "generateContent" not in methods:
                continue
            if isinstance(ident, str) and ident and len(ident) <= 200:
                ident = ident.removeprefix("models/") if native else ident
                models[ident] = item.get("displayName") if native else item.get("display_name")
        token = body.get("nextPageToken") if native else None
        if not native or not isinstance(token, str) or not token:
            break
    return [{"id": ident, "name": name if isinstance(name, str) and name else ident}
            for ident, name in sorted(models.items())]
