"""A reproducible fantasy-scene test and independent media measurements."""

import hashlib
import sys
from array import array

from .cases import RUBRIC, validate_cases, write_json
from .checklist import rules_for, score_rules
from .demo import ffmpeg, onsets, review
from .moon_post import FPS, SAMPLE_X, STAMP_Y, render, storyboard
from .reports import compare, summarize, write_report

CASE = {
    "case_id": "moon-post-octopus",
    "category": "cartoon",
    "focus": "instruction",
    "prompt": (
        "一段 6.5 秒的梦幻游戏卡通动画。星云邮局里，一只戴金黄色围巾的粉色小章鱼，"
        "一共有八条触手，六条卷在身旁，前面左右两条各握一枚短柄印章。左触手先在左信封盖紫色月牙，"
        "右触手后在右信封盖金色五角星。每次印章接触纸面时各响一个短提示音，"
        "两枚印记保持到结尾。固定中景，角色与两张信封一直在画面内。"
    ),
    "check": "定位两枚印记首次出现的时刻，并核对印头接触与两次提示音。",
    "expects_audio": True,
    "criteria": [
        {"id": "order", "dimension": "instruction", "weight": 3, "critical": True,
         "check": "紫色月牙须先于金色五角星首次出现。引用两个首次出现的时间，或明确的中间单印记状态。"},
        {"id": "marks", "dimension": "instruction", "weight": 2, "critical": False,
         "check": "末段左信封可见紫色月牙，右信封可见金色五角星，两枚印记完整保留。"},
        {"id": "character", "dimension": "identity", "weight": 2, "critical": True,
         "check": "开头、中段和结尾是同一只粉色章鱼。查找八条触手，包括两条持印章和六条在身边弯曲的触手，"
                  "确认没有多出或消失的触手。数不清时待复审。"},
        {"id": "scarf", "dimension": "identity", "weight": 1, "critical": False,
         "check": "金黄色围巾随角色移动，颜色和位置在两个盖章事件之间保持一致。"},
        {"id": "arm_travel", "dimension": "motion", "weight": 2, "critical": False,
         "check": "左右两条持章触手分别连续下压并抬起，动作有弹性，触手与印章没有跳变。"},
        {"id": "plungers", "dimension": "motion", "weight": 2, "critical": False,
         "check": "两枚手持印章各有可见的下降、接触和回升过程，印头没有瞬移。"},
        {"id": "trigger", "dimension": "physics", "weight": 2, "critical": False,
         "check": "每次压印和抬起时，触手都握住对应印章的手柄，印章随触手同步运动。缺关键帧时待复审。"},
        {"id": "contact", "dimension": "physics", "weight": 3, "critical": True,
         "check": "印记在对应印头落到信封后出现，没有悬空盖章或提前显影。若看不到接触关键帧，请待复审。"},
        {"id": "composition", "dimension": "aesthetics", "weight": 2, "critical": False,
         "check": "固定中景构图中，角色和两个印章工位均完整入镜，操作区域清晰。"},
        {"id": "readability", "dimension": "aesthetics", "weight": 1, "critical": False,
         "check": "画面统一为梦幻游戏卡通风，观察圆润造型、鲜明配色、装饰高光和印记可辨识度。"},
        {"id": "sound_count", "dimension": "av_sync", "weight": 1, "critical": False,
         "check": "全片恰有两个短提示音，每次印章操作对应一个。"},
        {"id": "sync", "dimension": "av_sync", "weight": 3, "critical": True,
         "check": "提示音与印记起点偏差不超过 100ms 为通过，100–250ms 为部分通过，超过 250ms 为失败。"
                  "无法分辨音画时差时请选择待复审。"},
    ],
}

VERSIONS = {
    "baseline": "月球邮局 · 正片",
    "order-swap": "月球邮局 · 顺序颠倒",
    "audio-delay": "月球邮局 · 音效滞后",
}


def audio_onsets(video):
    raw = ffmpeg("-i", str(video), "-vn", "-ac", "1", "-ar", "16000",
                 "-c:a", "pcm_s16le", "-f", "s16le", "-")
    samples = array("h")
    samples.frombytes(raw)
    if sys.byteorder != "little":
        samples.byteswap()
    window = 160  # 10 ms
    return onsets((max(map(abs, samples[i:i+window])) > 3000
                   for i in range(0, len(samples), window)), .01)


def measure(video):
    x_origin = 174
    width = 288
    pixels = ffmpeg("-i", str(video), "-an", "-vf", f"crop={width}:2:{x_origin}:{STAMP_Y}",
                    "-c:v", "rawvideo", "-pix_fmt", "rgb24", "-threads:v", "1",
                    "-f", "rawvideo", "-")
    stride = width*2*3
    left, right = [], []
    for index in range(0, len(pixels), stride):
        r, g, b = pixels[index+(SAMPLE_X[0]-x_origin)*3:index+(SAMPLE_X[0]-x_origin)*3+3]
        left.append(b-r > 27 and r-g > 28)
        r, g, b = pixels[index+(SAMPLE_X[1]-x_origin)*3:index+(SAMPLE_X[1]-x_origin)*3+3]
        right.append(r > 190 and g > 110 and r-b > 85)
    if not ((marks := onsets(left, 1/FPS)) and (stars := onsets(right, 1/FPS))):
        raise ValueError(f"无法从影片解码出两枚目标印记：{video.name}")
    sounds = audio_onsets(video)
    if len(sounds) != 2:
        raise ValueError(f"无法从影片解码出两个提示音：{video.name}")
    events = sorted((marks[0], stars[0]))
    return {"moon_s": marks[0], "star_s": stars[0], "ending_prints": left[-1] and right[-1],
            "sounds_s": sounds, "offset_ms": [round(1000*(s-v)) for v, s in zip(events, sounds)]}


def span(a, b, note):
    return {"start_s": min(a, b), "end_s": max(a, b), "observation": note}


def decision(verdict, reason, evidence, tag=None):
    return {"verdict": verdict, "reason": reason, "tag": tag, "evidence": evidence}


class MeasuredJudge:
    """Only score facts measured from this synthetic fixture's pixels and PCM."""
    name = "moon-post-media-measure-v1"

    def score(self, case, video, media, dimensions):
        observed = measure(video)
        moon, star = observed["moon_s"], observed["star_s"]
        sounds = observed["sounds_s"]
        print_events = [span(moon, moon, "紫色月牙首次出现"), span(star, star, "金色星星首次出现")]
        correct_order = moon < star
        both = observed["ending_prints"]
        instruction = {
            "order": decision("pass" if correct_order else "fail",
                              f"月牙 {moon:.2f}s，星星 {star:.2f}s", print_events,
                              None if correct_order else "wrong_order"),
            "marks": decision("pass" if both else "fail", "核查视频末帧两个信封的颜色印记",
                              [span(6.4, 6.45, "检测到两枚印记" if both else "至少一枚未保留")],
                              None if both else "missing_requirement"),
        }
        offsets = observed["offset_ms"]
        worst = max(offsets, key=abs)
        level = "pass" if abs(worst) <= 100 else "partial" if abs(worst) <= 250 else "fail"
        tag = "delayed_audio" if worst > 0 else "early_audio"
        sync_evidence = [
            span(v, s, f"印记 {v:.2f}s，提示音 {s:.2f}s，偏差 {offset:+d}ms")
            for v, s, offset in zip(sorted((moon, star)), sounds, offsets)
        ]
        acoustic = {
            "sound_count": decision("pass", "PCM 检出两个短提示音", sync_evidence),
            "sync": decision(level, f"最大绝对偏差 {abs(worst)}ms（带符号 {worst:+d}ms）",
                             sync_evidence, None if level == "pass" else tag),
        }
        answers = {"instruction": instruction, "av_sync": acoustic}
        items = {}
        for dimension in dimensions:
            rules = rules_for(case, dimension)
            results = answers.get(dimension)
            if results is None:
                results = {rule["id"]: decision("review", "合成片测量器只核对印记与声响时刻", [])
                           for rule in rules}
            items[dimension] = score_rules(dimension, rules, results, media["duration_s"]) \
                if rules else review("没有可直接测量的专项判据")
        return items, self.name, None


def stream_digest(video, selector):
    raw = ffmpeg("-i", str(video), "-map", selector, "-c", "copy", "-f", "data", "-")
    return hashlib.sha256(raw).hexdigest()


def last_picture(video):
    return ffmpeg("-ss", "6.4", "-i", str(video), "-an", "-frames:v", "1", "-f", "image2pipe",
                  "-c:v", "png", "-threads:v", "1", "-")


def build_suite(output, evaluate):
    try:
        import PIL  # optional dependency, required only to render this fixture
    except ImportError as exc:
        raise ValueError("生成挑战短片需要 Pillow。可以用已安装 Pillow 的 Python 运行。") from exc

    output.mkdir(parents=True)
    cases = validate_cases([CASE])
    write_json(output / "cases.json", cases)
    videos = {}
    for key in VERSIONS:
        folder = output / key
        folder.mkdir()
        videos[key] = folder / f"{CASE['case_id']}.mp4"
    render(videos["baseline"])
    render(videos["order-swap"], swapped=True)
    render(videos["audio-delay"], audio_delay=.45, source_video=videos["baseline"])
    storyboard(output / "storyboard.png")
    measured = {key: measure(path) for key, path in videos.items()}
    unchanged = {
        "last_scene_same_in_order_control": last_picture(videos["baseline"])
        == last_picture(videos["order-swap"]),
        "audio_stream_same_in_order_control": stream_digest(videos["baseline"], "0:a:0")
        == stream_digest(videos["order-swap"], "0:a:0"),
        "video_stream_same_in_audio_control": stream_digest(videos["baseline"], "0:v:0")
        == stream_digest(videos["audio-delay"], "0:v:0"),
    }
    write_json(output / "measurements.json", {"clips": measured, "controls": unchanged})
    if not all(unchanged.values()):
        raise ValueError("控制变量核验失败，请检查视频和音轨")
    predictions = {}
    for key, label in VERSIONS.items():
        result = evaluate(cases, videos[key].parent, MeasuredJudge(), label)
        predictions[key] = result
        write_json(output / f"{key}.json", result)
        write_report(output / f"{key}.md", summarize(result, 2))
    for key in ("order-swap", "audio-delay"):
        lines, drops = compare(predictions["baseline"], predictions[key], 1)
        write_report(output / f"against-{key}.md", lines)
        if drops != 1:
            raise ValueError(f"{key} 应且只应有一个评分维度回归，实际 {drops}")
    expected = {"baseline": (5, 5), "order-swap": (2, 5), "audio-delay": (5, 2)}
    for key, wanted in expected.items():
        scores = predictions[key]["rows"][0]["scores"]
        actual = (scores["instruction"]["score"], scores["av_sync"]["score"])
        if actual != wanted:
            raise ValueError(f"{key} 的对照评分异常：{actual}")
    return measured
