"""Bounded, chronological frame sampling for image-only video judges."""

import base64
import subprocess
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory

from .judge import JudgeError, MAX_SECONDS

SCAN_FPS = 24
WIDTH, HEIGHT = 64, 36
PIXELS = WIDTH * HEIGHT
FPS_FILTER = f"fps={SCAN_FPS}:start_time=0"


def ffmpeg_frames(video, *args):
    try:
        return subprocess.run([
            "ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", "-f", "mov",
            "-i", str(video.resolve()), "-map", "0:V:0", "-an", *args,
        ], capture_output=True, check=True, timeout=30).stdout
    except (OSError, subprocess.SubprocessError) as exc:
        raise JudgeError("重点抽帧失败，请检查 MP4 和 FFmpeg") from exc


def scan_changes(video):
    raw = ffmpeg_frames(video, "-vf", f"{FPS_FILTER},scale={WIDTH}:{HEIGHT},format=gray",
                        "-threads:v", "1", "-frames:v", str(SCAN_FPS * MAX_SECONDS),
                        "-f", "rawvideo", "-")
    view = memoryview(raw)
    changes = [0.0]
    for index in range(PIXELS, len(raw), PIXELS):
        # Score regional changes as well as whole-frame changes. A small, sharply
        # changing region should not be averaged away by a stationary background.
        tiles = [0] * ((WIDTH // 8) * (HEIGHT // 6))
        for pixel, (before, after) in enumerate(zip(view[index - PIXELS:index], view[index:index + PIXELS])):
            y, x = divmod(pixel, WIDTH)
            tiles[(y // 6) * (WIDTH // 8) + x // 8] += abs(after - before)
        changes.append(max(sum(tiles) / PIXELS, max(tiles) / 48 * 0.7))
    if not raw:
        raise JudgeError("未抽取到可用视频帧")
    return changes


def select_frames(changes, *, refined=False):
    count = len(changes)
    limit = 24 if refined else 12
    uniform_fps = 4 if refined else 2
    size = min(count, 2 * limit // 3, max(2, 1 + (count - 1) * uniform_fps // SCAN_FPS))
    uniform = {round(index * (count - 1) / max(1, size - 1)) for index in range(size)}
    selected = dict.fromkeys(uniform, "均匀")
    threshold = max(6.0, median(changes) * 1.5 + 3)
    separation = SCAN_FPS // 2 if refined else SCAN_FPS
    event_budget = (limit - len(uniform) + 2) // 3
    centers = []
    for index in sorted(range(count), key=lambda i: (-changes[i], i)):
        if changes[index] < threshold or len(centers) >= event_budget:
            break
        if any(abs(index - center) < separation for center in centers):
            continue
        centers.append(index)
    for offset in (0, -2, 2):
        for index in centers:
            neighbor = index + offset
            if 0 <= neighbor < count and (len(selected) < limit or neighbor in selected):
                if selected.get(neighbor) != "变化点":
                    selected[neighbor] = "变化点" if offset == 0 else "变化点附近"
    return sorted(selected.items())


def sampled_images(video, frames):
    indexes = "+".join(f"eq(n\\,{index})" for index, _ in frames)
    with TemporaryDirectory(prefix="vlm-adaptive-frames-") as folder:
        path = Path(folder)
        ffmpeg_frames(video, "-vf", f"{FPS_FILTER},select={indexes},scale=min(640\\,iw):-2",
                      "-fps_mode", "passthrough", "-q:v", "5", "-threads:v", "1", str(path / "%04d.jpg"))
        files = sorted(path.glob("*.jpg"))
        if len(files) != len(frames):
            raise JudgeError("抽到的图片与时间序列不一致")
        parts = []
        timeline = []
        for (index, reason), frame in zip(frames, files):
            seconds = round(index / SCAN_FPS, 3)
            timeline.append({"s": seconds, "kind": reason})
            parts.extend([
                {"type": "text", "text": f"时间 {seconds:.3f}s（{reason}）"},
                {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64,"
                 + base64.b64encode(frame.read_bytes()).decode("ascii")}},
            ])
    return parts, timeline
