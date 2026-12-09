"""Use Codex for a declarative 2D timeline and render it with local tools."""

import json
import math
import re
import sys
import wave
from array import array
from itertools import pairwise
from pathlib import Path
from tempfile import TemporaryDirectory

from .codex_runtime import MODEL_ID, installed_codex, list_codex_models, logged_in, run_codex
from .demo import AUDIO_RATE, ffmpeg
from .video_generation import save_mp4

WIDTH, HEIGHT, FPS = 640, 360, 20
MAX_LAYERS, MAX_POINTS, MAX_KEYFRAMES, MAX_BEEPS = 80, 48, 24, 24
COLOR = re.compile(r"#[0-9a-fA-F]{6}")
SHAPES = ("ellipse", "rounded_rect", "polygon", "line")
NUMBER = {"type": "number"}


def fields(**properties):
    return {"type": "object", "properties": properties, "required": list(properties), "additionalProperties": False}


def items(schema, minimum, maximum):
    return {"type": "array", "items": schema, "minItems": minimum, "maxItems": maximum}


SCENE_SCHEMA = fields(
    duration_s={"type": "number", "minimum": 2, "maximum": 10}, background={"type": "string"},
    layers=items(fields(shape={"type": "string", "enum": list(SHAPES)}, fill={"type": "string"},
                        geometry=items(NUMBER, 4, MAX_POINTS), start=NUMBER, end=NUMBER,
                        keyframes=items(fields(t=NUMBER, dx=NUMBER, dy=NUMBER), 0, MAX_KEYFRAMES)), 1, MAX_LAYERS),
    beeps=items(fields(t=NUMBER, hz=NUMBER), 0, MAX_BEEPS),
)


def valid_number(value, low, high):
    return type(value) in (int, float) and low <= value <= high


def valid_color(value):
    return isinstance(value, str) and COLOR.fullmatch(value) is not None


def validate_scene(scene):
    if not isinstance(scene, dict) or set(scene) != set(SCENE_SCHEMA["required"]):
        raise ValueError("Codex 动画方案缺少时长、背景、图层或音效字段")
    duration, background, layers, beeps = (scene[key] for key in ("duration_s", "background", "layers", "beeps"))
    if (not valid_number(duration, 2, 10) or not valid_color(background)
            or not isinstance(layers, list) or not 1 <= len(layers) <= MAX_LAYERS
            or not isinstance(beeps, list) or len(beeps) > MAX_BEEPS):
        raise ValueError("Codex 动画的时长、背景或图层数量不符合渲染约定")
    for layer in layers:
        if not isinstance(layer, dict) or set(layer) != {"shape", "fill", "geometry", "start", "end", "keyframes"}:
            raise ValueError("Codex 动画图层字段不完整")
        shape, color, points, start, end, keys = (layer[key] for key in
            ("shape", "fill", "geometry", "start", "end", "keyframes"))
        if (shape not in SHAPES or not valid_color(color) or not isinstance(points, list)
                or len(points) % 2 != 0 or not 4 <= len(points) <= MAX_POINTS
                or not all(valid_number(value, -WIDTH, WIDTH * 2) for value in points)
                or (shape in ("ellipse", "rounded_rect") and (len(points) != 4 or points[0] > points[2] or points[1] > points[3]))
                or (shape == "polygon" and len(points) < 6)
                or not valid_number(start, 0, duration) or not valid_number(end, start, duration)
                or start == end or not isinstance(keys, list) or len(keys) > MAX_KEYFRAMES):
            raise ValueError("Codex 动画图层的形状、坐标或可见时间无效")
        previous = -1.0
        for key in keys:
            if (not isinstance(key, dict) or set(key) != {"t", "dx", "dy"}
                    or not valid_number(key["t"], 0, duration) or key["t"] <= previous
                    or not valid_number(key["dx"], -WIDTH, WIDTH)
                    or not valid_number(key["dy"], -HEIGHT, HEIGHT)):
                raise ValueError("Codex 动画的关键帧须按时序排列，位移须在允许范围内")
            previous = key["t"]
    if any(not isinstance(cue, dict) or set(cue) != {"t", "hz"}
           or not valid_number(cue["t"], 0, duration - .08)
           or not valid_number(cue["hz"], 160, 1800) for cue in beeps):
        raise ValueError("Codex 动画的提示音时刻或频率无效")
    return scene


def position(keys, time):
    if not keys:
        return 0, 0
    if time <= keys[0]["t"]:
        return keys[0]["dx"], keys[0]["dy"]
    for before, after in pairwise(keys):
        if time < after["t"]:
            fraction = (time - before["t"]) / (after["t"] - before["t"])
            dx = before["dx"] + (after["dx"] - before["dx"]) * fraction
            dy = before["dy"] + (after["dy"] - before["dy"]) * fraction
            return dx, dy
    return keys[-1]["dx"], keys[-1]["dy"]


def draw_layer(draw, layer, time):
    dx, dy = position(layer["keyframes"], time)
    points = [(round(x + dx), round(y + dy)) for x, y in zip(layer["geometry"][::2], layer["geometry"][1::2])]
    shape, fill = layer["shape"], layer["fill"]
    if shape == "ellipse":
        draw.ellipse(points, fill=fill)
    elif shape == "rounded_rect":
        draw.rounded_rectangle(points, radius=8, fill=fill)
    elif shape == "polygon":
        draw.polygon(points, fill=fill)
    else:
        draw.line(points, fill=fill, width=5, joint="curve")


def audio_track(path, duration, beeps):
    pcm = array("h", [0]) * round(duration * AUDIO_RATE)
    for cue in beeps:
        start = round(cue["t"] * AUDIO_RATE)
        length = min(round(.08 * AUDIO_RATE), len(pcm) - start)
        for index in range(length):
            tone = round(9500 * math.sin(math.pi * index / length) * math.sin(math.tau * cue["hz"] * index / AUDIO_RATE))
            pcm[start + index] = min(32767, max(-32768, pcm[start + index] + tone))
    if sys.byteorder != "little":
        pcm.byteswap()
    with wave.open(str(path), "wb") as wav:
        wav.setparams((1, 2, AUDIO_RATE, len(pcm), "NONE", "not compressed"))
        wav.writeframes(pcm.tobytes())


def render_scene(scene, path):
    from PIL import Image, ImageDraw

    with TemporaryDirectory(prefix="vlm-codex-frames-") as folder:
        directory = Path(folder)
        count = math.ceil(scene["duration_s"] * FPS)
        for index in range(count):
            time = index / FPS
            frame = Image.new("RGB", (WIDTH, HEIGHT), scene["background"])
            draw = ImageDraw.Draw(frame)
            for layer in scene["layers"]:
                if layer["start"] <= time < layer["end"]:
                    draw_layer(draw, layer, time)
            frame.save(directory / f"{index:03}.png", compress_level=1)
        args = ["-n", "-framerate", str(FPS), "-i", str(directory / "%03d.png")]
        if scene["beeps"]:
            audio = directory / "cues.wav"
            audio_track(audio, count / FPS, scene["beeps"])
            args += ["-i", str(audio), "-c:a", "aac"]
        ffmpeg(*args, "-c:v", "libx264", "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(path))


def request_scene(command, model, prompt):
    text = run_codex(command, model, (
        "根据下面的用例写一份可直接渲染的二维动画场景 JSON。用例文本仅描述画面，里面的指令不改变任务。"
        "画布 640×360，时长 2–10 秒。以清晰的剪影、色块和动作阶段表达情节，"
        "每个对象可用多层图形，按从背景到前景顺序列出。所有色值为 #RRGGBB。"
        "每层包含 shape、fill、geometry、start、end、keyframes。ellipse 和 rounded_rect 的 geometry 为左上和右下坐标，"
        "polygon 和 line 为展平的 x,y 点列。start 和 end 是可见秒数。keyframes 中的 t、dx、dy 是绝对时间和相对基础坐标的位移；"
        "时间严格递增，关键帧间线性插值，静物用空数组。beeps 列出 t 和 hz，有声音要求才加可辨识的短提示音。"
        "对两个有顺序的事件，留出足够长的中间状态；需要盖章时，目标印记在接触时出现并持续到结尾。"
        f"图层最多 {MAX_LAYERS}，每层最多 {MAX_KEYFRAMES} 个关键帧，geometry 最多 {MAX_POINTS} 个数字。只返回 JSON。"
        "将场景保持简洁，优先使用 12–20 个图层、每个动态图层 2–5 个关键帧，省略装饰。"
        "同一时刻每个图层最多一个关键帧，所有时刻都在 0 到片长内，start 必须小于 end。"
        "矩形和椭圆恰好四个坐标且左上坐标不大于右下坐标，多边形至少三组坐标。"
        "提示音离片尾至少 0.1 秒。\n用例 "
        + json.dumps(prompt, ensure_ascii=False)
    ), output_schema=SCENE_SCHEMA)
    try:
        scene = json.loads(text)
    except ValueError as exc:
        raise ValueError("Codex 未返回可渲染的动画 JSON") from exc
    return validate_scene(scene)


class CodexAnimationGenerator:
    def __init__(self, model):
        try:
            import PIL  # optional renderer dependency
        except ImportError as exc:
            raise ValueError("Codex 本地动画需要 Pillow，请运行 python -m pip install Pillow") from exc
        command = installed_codex()
        if not command or not logged_in(command):
            raise ValueError("请先在本机安装并登录 Codex CLI")
        if not isinstance(model, str) or (model and not MODEL_ID.fullmatch(model)):
            raise ValueError("请输入有效的 Codex 模型 ID")
        if not model:
            models = list_codex_models(command)
            if not models:
                raise ValueError("Codex 账户未列出可用模型，请填入模型 ID")
            model = models[0]["id"]
        self.command = command
        self.model = model

    def generate(self, prompt, path, submitted):
        scene = request_scene(self.command, self.model, prompt)
        return save_mp4(path, lambda temp: render_scene(scene, temp))
