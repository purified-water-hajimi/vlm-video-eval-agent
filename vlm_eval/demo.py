"""Generate and measure controlled flash/beep clips without a cloud model."""

import subprocess
from array import array
from pathlib import Path

from .cases import write_json
from .reports import compare, summarize, write_report

RATE = 20
AUDIO_RATE = 16000
AUDIO_WINDOW = 400
DURATION = 4
BASE_DELAYS = (0, 0.15, 0.40, 0, 0.25, 0.45)
CANDIDATE_DELAYS = (0.45, 0.15, 0.40, None, 0.25, 0.45)


def ffmpeg(*args):
    cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", *args]
    try:
        return subprocess.run(cmd, capture_output=True, check=True, timeout=30).stdout
    except FileNotFoundError as exc:
        raise ValueError("找不到 ffmpeg，请将其加入 PATH") from exc
    except subprocess.TimeoutExpired as exc:
        raise ValueError("FFmpeg 处理超时") from exc
    except subprocess.CalledProcessError as exc:
        raise ValueError(exc.stderr.decode("utf-8", errors="replace").strip()) from exc


def render(video, times, delay):
    flash = "+".join(f"between(t,{start:.3f},{start + 0.10:.3f})" for start in times)
    video_source = (
        f"color=c=black:s=160x90:r={RATE}:d={DURATION},"
        f"drawbox=c=white:t=fill:enable='{flash}'"
    )
    args = ["-n", "-f", "lavfi", "-i", video_source]
    if delay is not None:
        beep = "+".join(
            f"between(t,{start + delay:.3f},{start + delay + 0.10:.3f})" for start in times
        )
        audio_source = f"aevalsrc=exprs='0.8*sin(2*PI*550*t)*({beep})':s={AUDIO_RATE}:d={DURATION}"
        args += ["-f", "lavfi", "-i", audio_source, "-c:a", "aac"]
    ffmpeg(*args, "-c:v", "libx264", "-pix_fmt", "yuv420p", str(video))


def onsets(active, seconds_per_step):
    starts = []
    last_active = False
    for i, is_active in enumerate(active):
        if is_active and not last_active:
            starts.append(round(i * seconds_per_step, 3))
        last_active = is_active
    return starts


def review(reason):
    return {"status": "review", "score": None, "reason": reason, "tags": [], "evidence": []}


class FlashBeepJudge:
    name = "offline-flash-beep-v1"

    def score(self, case, video, media, dimensions):
        result = {key: review("本地演示裁判仅支持标准闪光和提示音的时差测量")
                  for key in dimensions}
        if "av_sync" not in result:
            return result, self.name
        pixels = ffmpeg("-i", str(video), "-an", "-vf", f"fps={RATE},scale=1:1,format=gray",
                        "-c:v", "rawvideo", "-threads:v", "1", "-f", "rawvideo", "-")
        pcm = ffmpeg("-i", str(video), "-vn", "-ac", "1", "-ar", str(AUDIO_RATE),
                     "-c:a", "pcm_s16le", "-f", "s16le", "-")
        samples = array("h")
        samples.frombytes(pcm)
        import sys
        if sys.byteorder != "little":
            samples.byteswap()
        flashes = onsets((level > 180 for level in pixels), 1 / RATE)
        beeps = onsets(
            (max(map(abs, samples[i:i + AUDIO_WINDOW])) > 2500
             for i in range(0, len(samples), AUDIO_WINDOW)), AUDIO_WINDOW / AUDIO_RATE
        )
        if len(flashes) != 3 or len(beeps) != 3:
            result["av_sync"] = review("可检测闪光或提示音的事件数不等于三")
            return result, self.name
        pairs = list(zip(flashes, beeps))
        delta = max((round(beep - flash, 3) for flash, beep in pairs), key=abs)
        score = next((5 - i for i, limit in enumerate((0.08, 0.18, 0.30, 0.40))
                      if abs(delta) <= limit), 1)
        tag = "delayed_audio" if delta > 0 else "early_audio"
        result["av_sync"] = {
            "status": "scored", "score": score, "reason": f"最大音画时差 {delta:+.3f}s",
            "tags": [tag] if score <= 2 else [],
            "evidence": [
                {"start_s": min(flash, beep), "end_s": max(flash, beep),
                 "observation": f"闪光 {flash:.3f}s，提示音 {beep:.3f}s"}
                for flash, beep in pairs
            ],
        }
        return result, self.name


def run_demo(output, evaluate):
    output.mkdir(exist_ok=False, parents=True)
    cases = [{"case_id": f"pulse-{index:02d}", "focus": "av_sync",
              "prompt": "黑底画面闪白三次。每次闪白起始时播放一个提示音。",
              "check": "配对三次闪白起点与提示音起点并比较时差。"}
             for index in range(1, len(BASE_DELAYS) + 1)]
    write_json(output / "cases.json", cases)
    runs = []
    for version, delays in (("baseline", BASE_DELAYS), ("candidate", CANDIDATE_DELAYS)):
        videos = output / version
        videos.mkdir()
        for index, (case, delay) in enumerate(zip(cases, delays)):
            times = [0.75 + index * 0.05 + second for second in range(3)]
            render(videos / f"{case['case_id']}.mp4", times, delay)
        result = evaluate(cases, videos, FlashBeepJudge(), f"synthetic-{version}")
        write_json(output / f"{version}.json", result)
        write_report(output / f"{version}.md", summarize(result, 2))
        runs.append(result)
    lines, regressions = compare(*runs, min_drop=1)
    write_report(output / "regression.md", lines)
    errors = sum(row["status"] != "ok" for run in runs for row in run["rows"])
    if errors or regressions != 2:
        raise ValueError(f"演示结果异常：{errors} 个处理失败，{regressions} 个回归项")
    return regressions
