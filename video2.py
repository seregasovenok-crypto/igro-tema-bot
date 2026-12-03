"""Игро Тема, ролики в стиле «инфографика» (тёмный фон, плашка + большой заголовок,
всплывающие карточки с цифрами, субтитры по словам с жёлтыми акцентами).

Новости, озвучка, описание и запоминание игр берутся из video.py, здесь только сценарий и картинка.
Кадры рисуются Pillow и сразу идут в ffmpeg (1080×1920, 30 fps).
"""
import json
import math
import os
import re
import shutil
import subprocess
import sys
import wave
from datetime import datetime

from PIL import Image, ImageDraw, ImageFilter, ImageOps

import video as V

W, H, FPS = V.W, V.H, V.FPS
FONT_DIR = os.path.join(V.ROOT, "assets", "fonts")
BG = (13, 15, 21)
CARD = (25, 28, 38)
YELLOW = (255, 205, 50)
ACCENT = (168, 85, 247)      # фирменный фиолетовый Игро Темы
PINK = (236, 72, 153)
GREY = (140, 146, 162)
HANDLE = "@" + V.CHANNEL.lstrip("@")
KIND = {  # подпись на плашке, цвет плашки/акцента
    "free": ("БЕСПЛАТНО", (52, 211, 153)),
    "discount": ("СКИДКА", (255, 92, 92)),
    "release": ("РЕЛИЗ", (96, 165, 250)),
    "beta": ("БЕТА-ТЕСТ", (192, 132, 252)),
    "news": ("НОВОСТИ", YELLOW),
}
SUB_Y = 1470          # верх блока субтитров
SUB_W = 940
_fonts = {}


def F(name, size):
    key = (name, size)
    if key not in _fonts:
        path = os.path.join(FONT_DIR, name + ".ttf")
        _fonts[key] = V.ImageFont.truetype(path, size) if os.path.exists(path) else V.font(V.FONT_BOLD, size)
    return _fonts[key]


def ease(x):
    x = min(max(x, 0.0), 1.0)
    return 1 - (1 - x) ** 3


def text_w(fnt, s):
    return _measure.textlength(s, font=fnt)


_measure = ImageDraw.Draw(Image.new("RGB", (8, 8)))


def wrap(text, fnt, max_w):
    lines, cur = [], ""
    for word in text.split():
        test = f"{cur} {word}".strip()
        if text_w(fnt, test) <= max_w or not cur:
            cur = test
        else:
            lines.append(cur)
            cur = word
    if cur:
        lines.append(cur)
    return lines


# ---------- спрайты ----------

def rounded(w, h, fill=CARD + (240,), radius=30, outline=(255, 255, 255, 16), stripe=None):
    img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle([0, 0, w - 1, h - 1], radius=radius, fill=fill, outline=outline, width=2)
    if stripe:
        d.rounded_rectangle([0, 26, 9, h - 27], radius=4, fill=stripe + (255,))
    return img


def chip(text, color):
    """Плашка-«таблетка»: полупрозрачная заливка цветом, рамка и светящаяся точка слева."""
    f = F("JetBrainsMono-Bold", 30)
    tw = int(text_w(f, text))
    w, h = tw + 84, 58
    img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle([0, 0, w - 1, h - 1], radius=h // 2, fill=color + (48,), outline=color + (210,), width=3)
    d.ellipse([22, h // 2 - 8, 38, h // 2 + 8], fill=color + (255,))
    d.text((52, h // 2), text, font=f, fill=V.mix(color, (255, 255, 255), 0.55), anchor="lm")
    return img


def title_sprite(text, max_lines=3, color=ACCENT):
    text = text.upper()
    for size in (112, 100, 88, 78, 68, 60, 54):
        f = F("Unbounded-Black", size)
        lines = wrap(text, f, 1000)
        if len(lines) <= (2 if size > 80 else max_lines):
            break
    if len(lines) > max_lines:
        lines = lines[:max_lines]
        lines[-1] = lines[-1].rstrip(",.:;") + "…"
    lh = int(size * 1.12)
    img = Image.new("RGBA", (W, lh * len(lines) + 44), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    for i, ln in enumerate(lines):
        last = i == len(lines) - 1 and len(lines) > 1
        d.text((W // 2, i * lh + lh // 2 + 6), ln, font=f,
               fill=V.mix(color, (255, 255, 255), 0.25) if last else "white", anchor="mm")
    y = lh * len(lines) + 22
    d.rounded_rectangle([W // 2 - 70, y, W // 2 + 70, y + 10], radius=5, fill=color + (255,))
    return img


def cover_sprite(art, w=960, h=440):
    card = rounded(w, h, fill=CARD + (255,))
    if art is not None:
        pic = ImageOps.fit(art.convert("RGB"), (w - 16, h - 16), Image.LANCZOS)
        mask = Image.new("L", pic.size, 0)
        ImageDraw.Draw(mask).rounded_rectangle([0, 0, pic.size[0] - 1, pic.size[1] - 1], radius=24, fill=255)
        card.paste(pic, (8, 8), mask)
    else:
        V.draw_gamepad(ImageDraw.Draw(card), w // 2, h // 2 - 30, 110, (60, 66, 84), CARD)
    return card


def stat_sprite(label, value, color, w=470, h=210, strike=False):
    img = rounded(w, h, stripe=color if color not in ("white", GREY) else ACCENT)
    d = ImageDraw.Draw(img)
    d.text((w // 2, 46), label.upper(), font=F("JetBrainsMono-Bold", 26), fill=GREY, anchor="mm")
    size = 84
    while size > 40 and text_w(F("Unbounded-Black", size), value) > w - 50:
        size -= 4
    f = F("Unbounded-Black", size)
    d.text((w // 2, 128), value, font=f, fill=color, anchor="mm")
    if strike:
        tw = text_w(f, value)
        d.line([(w // 2 - tw / 2 - 6, 130), (w // 2 + tw / 2 + 6, 126)], fill=(255, 92, 92), width=7)
    return img


def quote_sprite(text, source=""):
    f = F("Manrope-ExtraBold", 46)
    lines = wrap(text, f, 860)[:4]
    h = 120 + 60 * len(lines) + (50 if source else 0)
    img = rounded(960, h, stripe=ACCENT)
    d = ImageDraw.Draw(img)
    d.text((50, 22), "“", font=F("Unbounded-Black", 90), fill=ACCENT)
    for i, ln in enumerate(lines):
        d.text((50, 110 + i * 60), ln, font=f, fill="white")
    if source:
        d.text((50, h - 50), "— " + source.upper(), font=F("JetBrainsMono-Bold", 24), fill=GREY)
    return img


def row_sprite(p, art):
    """Строка списка в интро: обложка + плашка + название."""
    w, h = 960, 200
    img = rounded(w, h)
    pic = ImageOps.fit(art.convert("RGB"), (300, 168), Image.LANCZOS) if art is not None else None
    if pic is not None:
        mask = Image.new("L", pic.size, 0)
        ImageDraw.Draw(mask).rounded_rectangle([0, 0, 299, 167], radius=18, fill=255)
        img.paste(pic, (16, 16), mask)
    label, color = KIND.get(p["kind"], KIND["news"])
    c = chip(label, color)
    img.alpha_composite(c, (340, 26))
    f = F("Manrope-ExtraBold", 44)
    lines = wrap(V.short_title(p["title"], 60), f, 590)[:2]
    for i, ln in enumerate(lines):
        ImageDraw.Draw(img).text((340, 92 + i * 52), ln, font=f, fill="white")
    return img


def telegram_sprite():
    w, h = 960, 230
    img = rounded(w, h)
    d = ImageDraw.Draw(img)
    cx, cy, r = 130, h // 2, 74
    d.ellipse([cx - r, cy - r, cx + r, cy + r], fill=(42, 171, 238))
    d.polygon([(cx - 42, cy - 2), (cx + 40, cy - 36), (cx + 22, cy + 38), (cx + 2, cy + 14)], fill="white")
    d.polygon([(cx - 6, cy + 8), (cx + 2, cy + 14), (cx - 4, cy + 34)], fill=(200, 230, 250))
    d.text((250, 58), "Игро Тема", font=F("Unbounded-Black", 58), fill="white")
    d.text((252, 146), f"{HANDLE} · раздачи каждый день", font=F("Manrope-ExtraBold", 36), fill=GREY)
    return img


def pill_sprite(text, color=(255, 140, 40)):
    f = F("Manrope-ExtraBold", 46)
    tw = int(text_w(f, text))
    img = Image.new("RGBA", (tw + 64, 84), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle([0, 0, tw + 63, 83], radius=42, fill=color + (255,))
    d.text(((tw + 64) // 2, 42), text, font=f, fill="white", anchor="mm")
    return img


_bg_cache = {}


def background(color, badge=""):
    key = (color, badge)
    if key in _bg_cache:
        return _bg_cache[key]
    img = Image.new("RGBA", (W, H), BG + (255,))
    glow = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(glow)
    d.ellipse([520, 60, 1380, 900], fill=ACCENT + (80,))
    d.ellipse([-380, 1150, 520, 2050], fill=color + (55,))
    glow = glow.filter(ImageFilter.GaussianBlur(180))
    img.alpha_composite(glow)
    dots = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    dd = ImageDraw.Draw(dots)
    for y in range(40, H, 54):
        for x in range(27, W, 54):
            dd.ellipse([x - 2, y - 2, x + 2, y + 2], fill=(255, 255, 255, 16))
    img.alpha_composite(dots)
    d = ImageDraw.Draw(img)
    # логотип слева сверху: геймпад в фиолетовом кружке + название
    d.ellipse([44, 52, 104, 112], fill=ACCENT + (255,))
    V.draw_gamepad(d, 74, 75, 17, (255, 255, 255), ACCENT)
    d.text((120, 82), "ИГРО ТЕМА", font=F("Unbounded-Black", 30), fill="white", anchor="lm")
    if badge:
        d.text((W - 48, 82), badge, font=F("JetBrainsMono-Bold", 30), fill=(150, 156, 172), anchor="rm")
    _bg_cache[key] = img
    return img


# ---------- сценарий ----------

def money(s):
    m = re.search(r"(\$\s?\d+(?:[.,]\d+)?|\d[\d\s]*(?:[.,]\d+)?\s?(?:₽|руб))", s or "")
    return m.group(1).replace("руб", "₽").strip() if m else ""


def sentences(text):
    parts = [s.strip() for s in re.split(r"(?<=[.!?])\s+", text) if s.strip()]
    return parts or [text]


def news_scene(p, art):
    kind = p["kind"]
    label, color = KIND.get(kind, KIND["news"])
    store = V.store_of(p)
    long_title = len(p["title"]) > 44
    els = [("chip", chip(label + (f" · {store.upper()}" if store else ""), color)),
           ("title", title_sprite(V.short_title(p["title"], 90), 3 if long_title else 2, color))]
    cov_h = 360 if long_title else 440
    els.append(("cover", cover_sprite(art, h=cov_h)))
    counter = None
    if kind == "free":
        old = money(p.get("text")) or money(p.get("price") if "вместо" in (p.get("price") or "") else "")
        until = V.until_str(p)
        stats = [stat_sprite("было", old, GREY, strike=True) if old else stat_sprite("цена", "0 ₽", color)]
        stats.append(stat_sprite("забрать до", until, "white") if until else stat_sprite("навсегда", "ТВОЯ", color))
        els.append(("stats", stats))
    elif kind == "discount":
        pct = V.pct_of(p)
        price = money((p.get("price") or "").split(" вместо")[0])
        old = money((p.get("price") or "").split(" вместо")[-1]) if "вместо" in (p.get("price") or "") else ""
        stats = []
        if pct:
            counter = (0, pct, lambda v: f"−{v}%", "скидка", color)
            stats.append(None)
        if price:
            stats.append(stat_sprite("сейчас" if old else "цена", price, "white"))
        if old and len(stats) < 2:
            stats.append(stat_sprite("было", old, GREY, strike=True))
        els.append(("stats", stats))
    elif kind == "release":
        price = money(p.get("price"))
        els.append(("stats", [stat_sprite("статус", "ВЫШЛА", color)] + ([stat_sprite("цена", price, "white")] if price else [])))
    else:
        q = V.first_sentence(p.get("text"), 170)
        if q:
            els.append(("quote", quote_sprite(q, store or "")))
    voice = V.voice_line(p)
    hl = set()
    if not long_title:
        hl = {w.lower() for w in re.findall(r"[\wÀ-ÿ']+", p["title"])}
    return {"color": color, "els": els, "counter": counter, "phrases": sentences(voice), "hl": hl, "news": True}


def number_news(scenes):
    news = [s for s in scenes if s.get("news")]
    for i, s in enumerate(news, 1):
        s["badge"] = f"{i:02d}/{len(news):02d}"


def build_scenes(news, arts):
    n = len(news)
    has_free = any(p["kind"] == "free" for p in news)
    intro = {
        "color": YELLOW,
        "els": [("chip", chip("ИГРОВЫЕ НОВОСТИ", YELLOW)),
                ("title", title_sprite("ХАЛЯВА ДНЯ" if has_free else "ГЛАВНОЕ ЗА ДЕНЬ", 2, YELLOW)),
                ("rows", [row_sprite(p, a) for p, a in zip(news, arts)])],
        "phrases": [("Халява и горячие скидки дня!" if has_free else "Главное в мире игр за сегодня!"),
                    f"{n} новости, которые нельзя пропустить."],
        "hl": {"халява", "скидки", "главное"}, "counter": None,
    }
    scenes = [intro] + [news_scene(p, a) for p, a in zip(news, arts)]
    scenes.append({
        "color": (42, 171, 238),
        "els": [("chip", chip("ПОДПИСЫВАЙСЯ", (42, 171, 238))), ("title", title_sprite("БОЛЬШЕ ХАЛЯВЫ", 2, (42, 171, 238))),
                ("tg", telegram_sprite()), ("pill", pill_sprite("Ссылка в профиле", ACCENT))],
        "phrases": ["Подписывайся, чтобы не пропустить халяву.",
                    "Все раздачи и скидки каждый день в нашем Телеграм-канале Игро Тема."],
        "hl": {"халяву", "игро", "тема"}, "counter": None,
    })
    number_news(scenes)
    return scenes


def layout(scene):
    """Превращает список элементов сцены в спрайты с координатами и временем появления."""
    items, y, t = [], 250, 0.05
    for name, obj in scene["els"]:
        if name == "chip":
            items.append({"img": obj, "x": (W - obj.width) // 2, "y": y, "t0": t, "anim": "fade"})
            y += obj.height + 18
        elif name == "title":
            items.append({"img": obj, "x": 0, "y": y, "t0": t + 0.05, "anim": "up"})
            y += obj.height + 40
            t += 0.35
        elif name in ("cover", "quote", "tg"):
            items.append({"img": obj, "x": (W - obj.width) // 2, "y": y, "t0": t, "anim": "pop"})
            y += obj.height + 30
            t += 0.35
        elif name == "pill":
            items.append({"img": obj, "x": (W - obj.width) // 2, "y": y + 20, "t0": t + 0.2, "anim": "pop"})
        elif name == "rows":
            for k, r in enumerate(obj):
                items.append({"img": r, "x": (W - r.width) // 2, "y": y, "t0": t + 0.25 * k, "anim": "up"})
                y += r.height + 22
        elif name == "stats":
            obj = obj[:2]
            n = len(obj)
            for k, s in enumerate(obj):
                x = (W - 960) // 2 + (k * 490 if n == 2 else 245)
                item = {"img": s, "x": x, "y": y, "t0": t + 0.2 * k, "anim": "pop"}
                if s is None:  # счётчик (например, скидка «досчитывается» до −65%)
                    a, b, fmt, label, color = scene["counter"]
                    item["count"] = (a, b, fmt, label, color)
                    item["img"] = stat_sprite(label, fmt(b), color)
                items.append(item)
            y += 230
    return items


# ---------- субтитры ----------

KEYWORDS = {"бесплатно", "навсегда", "скидкой", "халяву", "халява", "steam", "epic", "games", "бесплатно,"}


def is_hl(tok, hl):
    w = tok.lower().strip(".,!?:;«»\"()")
    return bool(re.search(r"\d|₽|%|\$", tok)) or w in hl or w in KEYWORDS


def sub_groups(phrase, hl):
    """Делит фразу на куски по 2 строки и считает доли времени каждого слова."""
    f = F("Manrope-ExtraBold", 58)
    phrase = re.sub(r"(\d)\s(\d{3})", "\\1\u00a0\\2", phrase)  # «1 255 ₽» не рвём на два слова
    phrase = re.sub(r"(\d)\s(₽|%)", "\\1\u00a0\\2", phrase)
    toks = [t for t in phrase.replace("«", "").replace("»", "").split(" ") if t]
    groups, cur = [], []
    for tok in toks:
        test = cur + [tok]
        if len(wrap(" ".join(test), f, SUB_W)) > 2 and cur:
            groups.append(cur)
            cur = [tok]
        else:
            cur = test
    if cur:
        groups.append(cur)
    weights = [len(t) + 2 for t in toks]
    total, acc, times = sum(weights), 0, []
    for wgt in weights:
        times.append(acc / total)
        acc += wgt
    out, k = [], 0
    for g in groups:
        out.append([(tok, times[k + i], is_hl(tok, hl)) for i, tok in enumerate(g)])
        k += len(g)
    return out


_sub_cache = {}


def sub_sprite(group, shown):
    key = (tuple(t for t, _, _ in group), shown)
    if key in _sub_cache:
        return _sub_cache[key]
    f = F("Manrope-ExtraBold", 58)
    words = [(t, h) for t, _, h in group]
    lines, cur = [], []
    for wd in words:
        test = cur + [wd]
        if text_w(f, " ".join(t for t, _ in test)) + 10 * len(test) > SUB_W and cur:
            lines.append(cur)
            cur = [wd]
        else:
            cur = test
    if cur:
        lines.append(cur)
    img = Image.new("RGBA", (W, 190), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    sp = text_w(f, " ") + 10
    idx = 0
    for li, line in enumerate(lines):
        lw = text_w(f, " ".join(t for t, _ in line)) + 10 * (len(line) - 1)
        x = (W - lw) / 2
        y = 20 + li * 82
        for t, h in line:
            tw = text_w(f, t)
            if idx < shown:
                if h:
                    d.rounded_rectangle([x - 8, y - 2, x + tw + 8, y + 72], radius=14, fill=ACCENT + (255,))
                d.text((x, y), t, font=f, fill="white")
            x += tw + sp
            idx += 1
    _sub_cache[key] = img
    return img


# ---------- звук ----------

def pcm_of(path):
    return subprocess.run(["ffmpeg", "-v", "error", "-i", path, "-f", "s16le", "-ac", "2", "-ar", "44100", "-"],
                          capture_output=True, check=True).stdout


def build_audio(scenes, work):
    phrases = [ph for s in scenes for ph in s["phrases"]]
    voices = V.synth_all([V.for_voice(ph) for ph in phrases], work)
    rate = 44100 * 4
    buf = bytearray()

    def silence(sec):
        buf.extend(b"\0" * (int(sec * 44100) * 4))

    k, t = 0, 0.0
    silence(0.25)
    t = 0.25
    for s in scenes:
        s["start"] = t
        s["timed"] = []
        for ph in s["phrases"]:
            path = voices[k][0]
            k += 1
            if path:
                pcm = pcm_of(path)
                dur = len(pcm) / rate
                buf.extend(pcm)
            else:
                dur = max(1.5, len(ph) / 14)
                silence(dur)
            s["timed"].append((t, dur, sub_groups(ph, s["hl"])))
            t += dur
            silence(0.18)
            t += 0.18
        silence(0.3)
        t += 0.3
        s["end"] = t
    silence(0.4)
    wav = os.path.join(work, "voice.wav")
    with wave.open(wav, "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(44100)
        w.writeframes(bytes(buf))
    return wav, t + 0.4, any(v[0] for v in voices)


# ---------- кадры ----------

def place(frame, item, lt):
    a = ease((lt - item["t0"]) / 0.45)
    if a <= 0:
        return
    img = item["img"]
    if "count" in item:
        lo, hi, fmt, label, color = item["count"]
        c = ease((lt - item["t0"] - 0.1) / 0.9)
        if c < 1:
            img = stat_sprite(label, fmt(int(round(lo + (hi - lo) * c))), color)
    x, y = item["x"], item["y"]
    if item["anim"] == "up":
        y += int(50 * (1 - a))
    elif item["anim"] == "pop" and a < 1:
        sc = 0.88 + 0.12 * a
        nw, nh = max(1, int(img.width * sc)), max(1, int(img.height * sc))
        x += (img.width - nw) // 2
        y += (img.height - nh) // 2
        img = img.resize((nw, nh), Image.BILINEAR)
    if a < 1:
        img = img.copy()
        img.putalpha(img.getchannel("A").point(lambda v, a=a: int(v * a)))
    frame.alpha_composite(img, (int(x), int(y)))


def settled_at(items):
    return max(it["t0"] + (1.1 if "count" in it else 0.45) for it in items) + 0.05


def render(scenes, wav, total, out):
    enc = subprocess.Popen(
        ["ffmpeg", "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{W}x{H}", "-r", str(FPS),
         "-i", "-", "-i", wav, "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p",
         "-af", "loudnorm=I=-14:TP=-1.5:LRA=11", "-c:a", "aac", "-b:a", "160k", "-ar", "44100",
         "-shortest", "-movflags", "+faststart", out], stdin=subprocess.PIPE)
    n_frames = int(total * FPS)
    si = 0
    cache = {}
    for fi in range(n_frames):
        t = fi / FPS
        while si < len(scenes) - 1 and t >= scenes[si]["end"]:
            si += 1
        s = scenes[si]
        if si not in cache:
            bg = background(s["color"], s.get("badge", ""))
            items = layout(s)
            cache = {si: (bg, items, settled_at(items), None)}
        bg, items, st, settled = cache[si]
        lt = t - s["start"]
        if lt >= st:
            if settled is None:
                settled = bg.copy()
                for it in items:
                    place(settled, it, 99)
                cache[si] = (bg, items, st, settled)
            frame = settled.copy()
        else:
            frame = bg.copy()
            for it in items:
                place(frame, it, lt)
        # субтитры: последняя начавшаяся фраза
        cur = None
        for start, dur, groups in s["timed"]:
            if t >= start:
                cur = (start, dur, groups)
        if cur:
            start, dur, groups = cur
            prog = min(1.0, (t - start) / max(dur, 0.1))
            g = next((g for g in groups if g[-1][1] >= prog or g is groups[-1]), groups[-1])
            for gg in groups:
                if gg[0][1] <= prog:
                    g = gg
            shown = sum(1 for _, tm, _ in g if tm <= prog + 0.01)
            frame.alpha_composite(sub_sprite(g, max(shown, 1)), (0, SUB_Y))
        # прогресс по сценам, как в сторис: отрезок на каждую сцену
        d = ImageDraw.Draw(frame, "RGBA")
        n, gap, x0 = len(scenes), 10, 44
        seg_w = (W - 2 * x0 - gap * (n - 1)) / n
        for k, sc in enumerate(scenes):
            a = x0 + k * (seg_w + gap)
            d.rounded_rectangle([a, 22, a + seg_w, 29], radius=4, fill=(58, 60, 72))
            part = min(1.0, max(0.0, (t - sc["start"]) / (sc["end"] - sc["start"])))
            if part > 0:
                d.rounded_rectangle([a, 22, a + max(8, seg_w * part), 29], radius=4,
                                    fill=V.mix(ACCENT, PINK, part) + (255,))
        # плавный уход сцены
        left = s["end"] - t
        if left < 0.2 and si < len(scenes) - 1:
            frame = Image.blend(frame, bg, 1 - left / 0.2)
        enc.stdin.write(frame.convert("RGB").tobytes())
    enc.stdin.close()
    if enc.wait() != 0:
        raise RuntimeError("ffmpeg не собрал ролик")


def main():
    news = V.gather_news()
    if not news:
        print("Нет новостей для видео.")
        return
    date = datetime.now(V.MSK)
    os.makedirs(V.OUT_DIR, exist_ok=True)
    work = os.path.join(V.OUT_DIR, f"work2_{V.INDEX}")
    os.makedirs(work, exist_ok=True)
    arts = [V.download_image(p.get("image")) for p in news]
    scenes = build_scenes(news, arts)
    wav, total, voiced = build_audio(scenes, work)
    out = os.path.join(V.OUT_DIR, f"igro_tema_{date:%Y%m%d}_{V.INDEX}.mp4")
    render(scenes, wav, total, out)
    caption = V.build_caption(news)
    if not os.environ.get("VIDEO_NEWS_FILE") and os.environ.get("VIDEO_REMAKE") != "1":
        V.save_used(news)
        with open(os.path.join(V.ROOT, "data", f"video_last_{V.INDEX}.json"), "w", encoding="utf-8") as f:
            json.dump(news, f, ensure_ascii=False, indent=1)
    with open(os.path.join(V.OUT_DIR, f"caption_{V.INDEX}.txt"), "w", encoding="utf-8") as f:
        f.write(caption)
    if not os.environ.get("VIDEO_KEEP_WORK"):
        shutil.rmtree(work, ignore_errors=True)
    print(f"Готово: {out}, {V.ffprobe_duration(out):.1f} с, озвучка: {'да' if voiced else 'НЕТ'}")
    print(caption)
    if os.environ.get("VIDEO_SEND", "1") == "1":
        V.send_video(out, caption)


if __name__ == "__main__":
    main()
    sys.exit(0)
