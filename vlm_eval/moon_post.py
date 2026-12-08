"""Original procedural animation used to generate paired video controls."""

import math
import random
from functools import lru_cache
from pathlib import Path
from tempfile import TemporaryDirectory

from .demo import ffmpeg

WIDTH = 640
HEIGHT = 360
FPS = 20
LENGTH = 6.5
CONTACTS = (2.0, 4.5)
STAMPS = (188, 452)
STAMP_Y = 264
SAMPLE_X = (181, 452)
INK = "#5c378d"
PAPER = "#fff5d8"


@lru_cache(maxsize=1)
def background():
    from PIL import Image, ImageDraw

    image = Image.new("RGB", (WIDTH, HEIGHT))
    draw = ImageDraw.Draw(image)
    for y in range(HEIGHT):
        t = y / HEIGHT
        draw.line((0, y, WIDTH, y), fill=(int(103 + 132*t), int(104 + 86*t), int(234 + 12*t)))
    cloud(draw, -18, 155, "#b5a3fc", 1.25)
    cloud(draw, 530, 149, "#edaef0", 1.2)
    cloud(draw, 53, 196, "#f0c4fc", .9)
    cloud(draw, 474, 202, "#f9c4e9", 1.0)

    rng = random.Random(102)
    for _ in range(55):
        x, y = rng.randrange(8, 633), rng.randrange(15, 217)
        r = rng.choice((1, 1, 1, 2, 2))
        draw.ellipse((x-r, y-r, x+r, y+r), fill=rng.choice(("#d6ecff", "#e3b8ff", "#fff6df")))

    # Candy planet and a few asymmetric sticker-like accents.
    draw.ellipse((72, 37, 152, 106), fill="#9781f0")
    draw.ellipse((74, 30, 147, 101), fill="#ffcf75", outline="#fffdf8", width=4)
    draw.pieslice((84, 38, 141, 94), 15, 155, fill="#f8a9bb")
    draw.ellipse((94, 45, 110, 56), fill="#fff1bf")
    draw.arc((59, 61, 165, 94), 3, 180, fill="#fff6dd", width=6)
    for x, y, size, color in ((203, 65, 12, "#f9fd87"), (473, 48, 10, "#a3ffe3"),
                               (541, 101, 20, "#ff89bd"), (66, 128, 10, "#a2fff6")):
        draw.polygon(star_points(x, y, size), fill=color, outline="#fff8ee", width=2)
    draw.arc((46, 21, 586, 192), 198, 340, fill="#fff9ed", width=2)
    for x, y in ((58, 188), (565, 180), (368, 53), (146, 133)):
        draw.ellipse((x-5, y-5, x+5, y+5), outline="#ffeef8", width=2)

    # Floating desk drawn as a two-tone prop rather than a mechanical workstation.
    draw.ellipse((77, 275, 565, 350), fill="#ad82df")
    draw.rounded_rectangle((81, 230, 559, 324), radius=35, fill="#7353aa",
                           outline="#fff7f0", width=5)
    draw.rounded_rectangle((80, 224, 560, 302), radius=36, fill="#b999f2",
                           outline="#fff6f4", width=5)
    draw.rounded_rectangle((93, 232, 547, 287), radius=25, fill="#f8d7fb")
    draw.rounded_rectangle((236, 301, 404, 318), radius=7, fill="#a0f7da")
    draw.line((102, 292, 210, 292), fill="#e1c9ff", width=2)
    draw.line((433, 292, 541, 292), fill="#e1c9ff", width=2)
    for x in (113, 525):
        draw.ellipse((x-3, 265, x+3, 271), fill="#ffadcb")
    return image


def cloud(draw, x, y, color, scale):
    for cx, cy, radius in ((12, 8, 18), (34, 0, 28), (64, 13, 22), (82, 19, 15)):
        a, b, r = x + cx*scale, y + cy*scale, radius*scale
        draw.ellipse((a-r, b-r, a+r, b+r), fill=color)


def clip(value):
    return max(0.0, min(1.0, value))


def ease(value):
    value = clip(value)
    return value * value * (3 - 2 * value)


def stamp_depth(time, hit):
    return ease((time - hit + .72) / .72) * (1 - ease((time - hit - .15) / .46))


def star_points(x, y, radius):
    return [(x + math.cos(-math.pi/2 + i*math.pi/5) * (radius if i % 2 == 0 else radius*.43),
             y + math.sin(-math.pi/2 + i*math.pi/5) * (radius if i % 2 == 0 else radius*.43))
            for i in range(10)]


def envelope(draw, x, kind, printed):
    border = "#ae7dcd" if kind == 0 else "#e29ea2"
    draw.rounded_rectangle((x-51, 248, x+51, 286), radius=10, fill="#c782cd")
    draw.rounded_rectangle((x-49, 244, x+49, 281), radius=9, fill=PAPER,
                           outline="#fffefd", width=3)
    draw.line((x-42, 249, x, 275, x+42, 249), fill=border, width=2)
    if printed:
        if kind == 0:
            draw.ellipse((x-15, STAMP_Y-13, x+14, STAMP_Y+13), fill="#9c59dd")
            draw.ellipse((x-3, STAMP_Y-16, x+14, STAMP_Y+3), fill=PAPER)
        else:
            draw.polygon(star_points(x, STAMP_Y, 14), fill="#f4b440")


def curved_arm(draw, start, bend1, bend2, tip, *, width=15, fill="#ffa6c3"):
    points = []
    for step in range(25):
        t = step/24
        u = 1-t
        points.append(tuple(u**3*a + 3*u*u*t*b + 3*u*t*t*c + t**3*d
                            for a, b, c, d in zip(start, bend1, bend2, tip)))
    for color, stroke in (("#fff7f0", width+8), (INK, width+3), (fill, width)):
        draw.line(points, fill=color, width=stroke, joint="curve")
        x, y = tip
        r = stroke/2
        draw.ellipse((x-r, y-r, x+r, y+r), fill=color)


def handheld_stamp(draw, x, y, index, glow):
    color = ("#a686ff", "#ffc35d")[index]
    lip = ("#653cca", "#d17943")[index]
    draw.rounded_rectangle((x-9, y-41, x+9, y-10), radius=9, fill=color,
                           outline=INK, width=2)
    draw.ellipse((x-10, y-43, x+10, y-29), fill=color, outline=INK, width=2)
    draw.rounded_rectangle((x-21, y-16, x+21, y), radius=7, fill=lip,
                           outline=INK, width=2)
    draw.line((x-14, y-13, x+13, y-13), fill="#fff6ed", width=2)
    if glow > .02:
        for sign in (-1, 1):
            sx = x + sign * (29 + 16*(1-glow))
            sy = y - 10 - 11*(1-glow)
            draw.polygon(star_points(sx, sy, 4+4*glow), fill=color, outline="#fff6ed", width=1)


def octopus(draw, time, feet):
    y = 143 + 2*math.sin(time*2.7)
    draw.ellipse((246, 238, 394, 284), fill="#d98dde")
    # Six curled resting arms, in addition to the two stamp-holding arms.
    tips = ((235, 212), (250, 241), (281, 261), (360, 262), (391, 242), (406, 212))
    for number, (x, base_y) in enumerate(tips):
        sy = base_y + 2*math.sin(time*2.5 + number*.7)
        root_x = 277 + number*17
        direction = -1 if number < 3 else 1
        curved_arm(draw, (root_x, y+33), (root_x+direction*24, sy),
                   (x+direction*15, sy+17), (x, sy), fill="#ffacd0" if number % 2 else "#ff91ba")
    for index, (x, stamp_y, glow) in enumerate(feet):
        side = -1 if index == 0 else 1
        grip = (x-side*7, stamp_y-24)
        curved_arm(draw, (320+side*54, y+30), (320+side*86, y+63),
                   (x+side*12, stamp_y-3), grip, width=17)
        handheld_stamp(draw, x, stamp_y, index, glow)
        gx, gy = grip
        draw.ellipse((gx-6, gy-5, gx+7, gy+6), fill="#ffc2db", outline=INK, width=2)

    draw.ellipse((245, y-62, 395, y+58), fill="#fff7f7")
    draw.ellipse((250, y-56, 390, y+52), fill="#f878b0", outline=INK, width=3)
    draw.ellipse((259, y-51, 381, y+43), fill="#ff9fc5")
    draw.arc((265, y-48, 375, y+28), 200, 312, fill="#ffddea", width=4)
    draw.ellipse((277, y-38, 294, y-30), fill="#ffe1f0")
    for x in (295, 345):
        draw.ellipse((x-12, y-18, x+12, y+13), fill="#fff6f1")
        draw.ellipse((x-8, y-14, x+9, y+10), fill="#6a437c")
        draw.ellipse((x-5, y-13, x+1, y-6), fill="#ffffff")
        draw.ellipse((x+2, y+1, x+5, y+4), fill="#e3b0ee")
    for x in (277, 363):
        draw.ellipse((x-8, y+9, x+8, y+16), fill="#f672ac")
    draw.arc((310, y+6, 330, y+20), 8, 170, fill=INK, width=3)
    draw.rounded_rectangle((274, y+34, 365, y+48), radius=6, fill="#ffc957", outline=INK, width=2)
    draw.line((282, y+38, 357, y+38), fill="#fff0a3", width=2)
    draw.polygon([(350, y+40), (369, y+40), (391, y+58), (380, y+68), (361, y+55)],
                 fill="#ffbb56", outline=INK, width=2)
    draw.rounded_rectangle((347, y+33, 366, y+51), radius=7, fill="#ffe079", outline=INK, width=2)


def frame(time, swapped=False):
    from PIL import ImageDraw

    image = background().copy()
    draw = ImageDraw.Draw(image)
    hits = CONTACTS[::-1] if swapped else CONTACTS
    feet = []
    for kind, (x, hit) in enumerate(zip(STAMPS, hits)):
        envelope(draw, x, kind, time >= hit)
        feet.append((x, round(207 + 38*stamp_depth(time, hit)), clip(1 - abs(time-hit)*4)))
    octopus(draw, time, feet)
    return image


def audio_source(delay):
    gates = "+".join(f"between(t,{hit+delay:.3f},{hit+delay+.075:.3f})" for hit in CONTACTS)
    return f"aevalsrc=exprs='0.56*sin(2*PI*710*t)*({gates})':s=16000:d={LENGTH}"


def render(path, *, swapped=False, audio_delay=0, source_video=None):
    if source_video:
        ffmpeg("-n", "-i", str(source_video), "-f", "lavfi", "-i", audio_source(audio_delay),
               "-map", "0:v:0", "-map", "1:a:0", "-c:v", "copy", "-c:a", "aac",
               "-movflags", "+faststart", str(path))
        return
    with TemporaryDirectory(prefix="vlm-moon-post-") as temp:
        folder = Path(temp)
        for index in range(round(FPS * LENGTH)):
            frame(index/FPS, swapped).save(folder / f"{index:03}.png")
        ffmpeg("-n", "-framerate", str(FPS), "-i", str(folder / "%03d.png"),
               "-f", "lavfi", "-i", audio_source(audio_delay), "-c:v", "libx264",
               "-pix_fmt", "yuv420p", "-g", "1", "-qp", "23", "-c:a", "aac",
               "-movflags", "+faststart", str(path))


def storyboard(output):
    from PIL import Image, ImageDraw

    sheet = Image.new("RGB", (WIDTH, 410), "#101725")
    draw = ImageDraw.Draw(sheet)
    draw.text((18, 12), "LUNAR POST / ORDER CONTROL", fill="#daf1ed")
    for row, swapped in enumerate((False, True)):
        for col, time in enumerate((.8, 2.8, 5.6)):
            image = frame(time, swapped).resize((202, 114))
            x, y = 10 + col*210, 42 + row*168
            sheet.paste(image, (x, y))
            draw.text((x+4, y+119), f"{'SWAPPED ' if swapped else 'BASELINE'}  {time:.1f}s",
                      fill="#daf1ed")
    sheet.save(output)
