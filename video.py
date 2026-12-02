"""Игро Тема: вертикальное видео (9:16) для TikTok / Reels / Shorts.

Конвейер:
  1. Новости: 3 главных поста за сутки из канала (data/state.json → posted),
     при нехватке добираем самые важные из очереди. Сначала халява, затем беты, релизы, скидки.
  2. Сценарий: интро-«крючок» → новости → призыв подписаться на Telegram.
  3. Озвучка: edge-tts (нейроголос), запасной вариант gTTS, иначе без голоса.
  4. Картинки: обложка игры из магазина (размытый фон + карточка), если не скачалась, рисуем сами.
  5. Субтитры: крупные, по 2–4 слова, синхронно с голосом.
  6. Сборка: ffmpeg, 1080×1920, 30 fps, лёгкий зум.
  7. Доставка: ролик и описание с хэштегами приходят в личку от бота (TELEGRAM_VIDEO_CHAT),
     последний ролик лежит в ветке videos.
"""
import asyncio
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import time
import uuid
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone

from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageOps

W, H, FPS = 1080, 1920, 30
MSK = timezone(timedelta(hours=3))
ROOT = os.path.dirname(os.path.abspath(__file__))
STATE_FILE = os.path.join(ROOT, "data", "state.json")
OUT_DIR = os.environ.get("VIDEO_OUT", "out")
N_NEWS = int(os.environ.get("VIDEO_NEWS", "3"))
SKIP = int(os.environ.get("VIDEO_SKIP", "0"))
INDEX = int(os.environ.get("VIDEO_INDEX", "1"))  # номер ролика за день (для имени файла)
USED_FILE = os.path.join(ROOT, "data", "video_used.json")
USED_DAYS = 14  # игра не повторяется в роликах 2 недели
VOICE = os.environ.get("VIDEO_VOICE", "ru-RU-DmitryNeural")
VOICE_RATE = os.environ.get("VIDEO_VOICE_RATE", "+8%")
TTS_ENGINE = os.environ.get("TTS_ENGINE", "edge")  # edge | cosyvoice
COSYVOICE_DIR = os.environ.get("COSYVOICE_DIR", "/tmp/CosyVoice")
COSY_PROMPT_TEXT = "Привет! Это короткий пример моего голоса для озвучки игровых новостей."
HOURS = int(os.environ.get("VIDEO_HOURS", "26"))
CHANNEL = os.environ.get("TELEGRAM_CHANNEL", "@IgRo_Tema")
UA = "Mozilla/5.0 (compatible; GameNewsBot/1.0)"
MONTHS = ["января", "февраля", "марта", "апреля", "мая", "июня", "июля", "августа",
          "сентября", "октября", "ноября", "декабря"]

FONT_BOLD = ["/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
             "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf"]
FONT_REG = ["/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
            "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf"]

# тип поста → (подпись на плашке, цвет)
KIND = {
    "free": ("БЕСПЛАТНО", (46, 204, 113)),
    "discount": ("СКИДКА", (255, 90, 60)),
    "release": ("РЕЛИЗ", (80, 160, 255)),
    "beta": ("БЕТА-ТЕСТ", (190, 90, 255)),
    "news": ("НОВОСТИ", (255, 200, 40)),
}
KIND_ORDER = {"free": 0, "discount": 1, "beta": 2, "release": 3, "news": 4}
BRAND = (150, 80, 255)


# ---------- 1. Новости ----------

def load_state():
    try:
        with open(STATE_FILE, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {"queue": [], "posted": {}}


STOP = {"the", "a", "an", "of", "in", "on", "and", "игра", "новая", "новый"}


def series_key(title):
    words = re.findall(r"[a-zа-яё0-9]+", (title or "").lower())
    words = [w for w in words if w not in STOP]
    return "series:" + (words[0] if words and len(words[0]) >= 3 else " ".join(words[:2]))


def used_key(title):
    return " ".join(title.split()).lower()


def load_used():
    try:
        with open(USED_FILE, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return {}
    return {t: ts for t, ts in data.items() if time.time() - ts < USED_DAYS * 86400}


def save_used(news):
    used = load_used()
    for p in news:
        used[used_key(p["title"])] = int(time.time())
        if p["kind"] != "news":
            used[series_key(p["title"])] = int(time.time())
    os.makedirs(os.path.dirname(USED_FILE), exist_ok=True)
    with open(USED_FILE, "w", encoding="utf-8") as f:
        json.dump(used, f, ensure_ascii=False, indent=1)


def gather_news():
    if os.environ.get("VIDEO_REMAKE") == "1":  # пересобрать последний ролик с теми же новостями
        last = os.path.join(ROOT, "data", f"video_last_{INDEX}.json")
        if os.path.exists(last):
            with open(last, encoding="utf-8") as f:
                return json.load(f)
    path = os.environ.get("VIDEO_NEWS_FILE")
    if path:
        with open(path, encoding="utf-8") as f:
            return json.load(f)[:N_NEWS]
    state = load_state()
    now = time.time()
    posted = [v for v in state.get("posted", {}).values()
              if now - v.get("at", 0) < HOURS * 3600 and v.get("title") and v.get("kind")]
    pool = posted + [q for q in state.get("queue", []) if q.get("title")]
    pool = [p for p in pool if not (p.get("expires") and p["expires"] < now)]
    # GOG убран из источников: старые GOG-посты из истории в ролики не берём
    pool = [p for p in pool if p.get("store") != "GOG" and not str(p.get("key", "")).startswith("gog-")]
    used = load_used()
    pool = [p for p in pool if used_key(p["title"]) not in used
            and (p["kind"] == "news" or series_key(p["title"]) not in used)]
    pool.sort(key=lambda p: (KIND_ORDER.get(p["kind"], 9), -p.get("priority", 0)))
    # раскладываем по кругу: халява, скидка, бета, релиз, снова халява… чтобы в каждом ролике был микс
    need = N_NEWS + SKIP
    by_kind = {}
    titles = set()
    for p in pool:
        t = p["title"].lower()
        sk = series_key(p["title"]) if p["kind"] != "news" else t
        if t in titles or sk in titles:
            continue
        titles.update((t, sk))
        by_kind.setdefault(p["kind"], []).append(p)
    order = sorted(by_kind, key=lambda k: KIND_ORDER.get(k, 9))
    picked = []
    while len(picked) < need and any(by_kind.values()):
        for k in order:
            if by_kind[k] and len(picked) < need:
                picked.append(by_kind[k].pop(0))
    picked = picked[SKIP:SKIP + N_NEWS]
    picked.sort(key=lambda p: KIND_ORDER.get(p["kind"], 9))
    return picked


# ---------- 2. Сценарий ----------

def store_of(p):
    if p.get("store"):
        return p["store"]
    key = p.get("key", "")
    return {"epic": "Epic Games", "steam": "Steam", "gog": "GOG"}.get(key.split("-", 1)[0])


def pct_of(p):
    m = re.search(r"−(\d+)%", p.get("text") or "")
    return int(m.group(1)) if m else None


def short_title(title, limit=70):
    title = re.sub(r"\s+", " ", title).strip().rstrip(".")
    if len(title) <= limit:
        return title
    return title[:limit].rsplit(" ", 1)[0] + "…"


def first_sentence(text, limit=200):
    parts = re.split(r"(?<=[.!?])\s+", (text or "").strip())
    out = ""
    for s in parts:
        if not re.search(r"[.!?]$", s) or len(out) + len(s) > limit:
            break
        out = f"{out} {s}".strip()
    return out


def until_str(p):
    exp = p.get("expires")
    if not exp:
        return ""
    d = datetime.fromtimestamp(exp, MSK)
    return f"{d.day} {MONTHS[d.month - 1]}"


def voice_line(p):
    title = short_title(p["title"], 120)
    store = store_of(p)
    kind = p["kind"]
    if kind == "free":
        until = until_str(p)
        return (f"{title}. Раздают бесплатно{' в ' + store if store else ''}, игра останется навсегда."
                + (f" Успей забрать до {until}." if until else ""))
    if kind == "discount":
        pct = pct_of(p)
        price = (p.get("price") or "").split(" вместо")[0]
        return (f"{title}{' в ' + store if store else ''} со скидкой {pct} процентов."
                if pct else f"{title} со скидкой.") + (f" Сейчас всего {price}." if price else "")
    if kind == "release":
        return f"{title}. {first_sentence(p.get('text')) or 'Новинка уже вышла.'}"
    return f"{title}. {first_sentence(p.get('text'))}".strip()


def card_title(p):
    return short_title(p["title"], 80)


def card_sub(p):
    if p["kind"] == "free":
        u = until_str(p)
        return f"до {u}" if u else "успей забрать"
    if p["kind"] == "discount":
        price = (p.get("price") or "").split(" вместо")[0]
        pct = pct_of(p)
        return " · ".join(x for x in (f"−{pct}%" if pct else "", price) if x)
    if p["kind"] == "release":
        return p.get("price") or "уже вышла"
    return ""


def build_script(news, date):
    n = len(news)
    has_free = any(p["kind"] == "free" for p in news)
    hook = "Халява и горячие скидки дня!" if has_free else "Главное в мире игр за сегодня!"
    segments = [{
        "kind": "intro",
        "voice": f"{hook} {n} новости, которые нельзя пропустить. Смотри до конца!",
        "title": f"{n} ИГРОВЫЕ НОВОСТИ ДНЯ",
    }]
    for i, p in enumerate(news, 1):
        segments.append({
            "kind": "news", "index": i, "total": n, "item": p,
            "voice": voice_line(p), "title": card_title(p),
        })
    segments.append({
        "kind": "outro",
        "voice": "Подписывайся, чтобы не пропустить халяву. А все раздачи и скидки каждый день в нашем Телеграм-канале Игро Тема.",
        "title": "БОЛЬШЕ ХАЛЯВЫ",
    })
    return segments


def build_caption(news):
    lines = ["Игровые новости дня 🎮", ""]
    emoji = {"free": "🎁", "discount": "🔥", "release": "🚀", "beta": "🧪", "news": "📰"}
    for p in news:
        sub = card_sub(p)
        lines.append(f"{emoji.get(p['kind'], '🎮')} {short_title(p['title'])}" + (f" ({sub})" if sub else ""))
    tags = ["#игры", "#геймеры", "#игровыеновости", "#gaming", "#игротема"]
    kinds = {p["kind"] for p in news}
    stores = {store_of(p) for p in news}
    if "free" in kinds:
        tags += ["#халява", "#бесплатныеигры"]
    if "discount" in kinds:
        tags.append("#скидки")
    if "beta" in kinds:
        tags.append("#бета")
    tags += [t for s, t in (("Steam", "#steam"), ("Epic Games", "#epicgames"), ("GOG", "#gog")) if s in stores]
    lines += ["", f"Все раздачи каждый день в Telegram: {CHANNEL}", "", " ".join(tags)]
    return "\n".join(lines)


def for_voice(text):
    text = text.replace("«", "").replace("»", "").replace(" ", " ").replace("…", ".")
    text = re.sub(r"(\d)\s(\d{3})", r"\1\2", text)
    text = text.replace("₽", " рублей").replace("%", " процентов").replace("−", "минус ")
    text = re.sub(r"[:;]", ",", text)
    return re.sub(r"\s+", " ", text).strip()


# ---------- 3. Озвучка ----------

def ffprobe_duration(path):
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", path],
                         capture_output=True, text=True, check=True).stdout.strip()
    return float(out)


async def _edge(text, path):
    import edge_tts
    comm = edge_tts.Communicate(text, VOICE, rate=VOICE_RATE, boundary="WordBoundary")
    words = []
    with open(path, "wb") as f:
        async for chunk in comm.stream():
            if chunk["type"] == "audio":
                f.write(chunk["data"])
            elif chunk["type"] == "WordBoundary":
                words.append((chunk["offset"] / 1e7, (chunk["offset"] + chunk["duration"]) / 1e7, chunk["text"]))
    return words


def edge_tts_retry(text, path, tries=4):
    for attempt in range(tries):
        try:
            words = asyncio.run(asyncio.wait_for(_edge(text, path), timeout=60))
            if os.path.getsize(path) > 1000:
                return words or []
        except Exception as e:  # noqa: BLE001
            print(f"edge-tts, попытка {attempt + 1}: {str(e)[:100]}")
        time.sleep(5 * (attempt + 1) ** 2)
    return None


def gtts_save(text, path):
    try:
        from gtts import gTTS
        gTTS(text, lang="ru").save(path)
        return os.path.getsize(path) > 1000
    except Exception as e:  # noqa: BLE001
        print("gTTS недоступен:", str(e)[:120])
        return False


def _plural(n, one, few, many):
    n = abs(n) % 100
    if 11 <= n <= 19:
        return many
    return one if n % 10 == 1 else few if 2 <= n % 10 <= 4 else many


def spoken_numbers(text):
    """Числа словами для CosyVoice: 566 рублей → пятьсот шестьдесят шесть рублей."""
    from num2words import num2words
    text = re.sub(r"(\d),(\d{3})\b", r"\1\2", text)
    unit = {"рубл": ("рубль", "рубля", "рублей"), "процент": ("процент", "процента", "процентов")}

    def repl(m):
        num, frac, word = m.group(1), m.group(2), m.group(3) or ""
        if not frac and word.lower() in MONTHS and 1 <= int(num) <= 31:  # до 12 декабря → двенадцатого
            return f"{num2words(int(num), lang='ru', to='ordinal', case='genitive')} {word}"
        years = {"году": "prepositional", "года": "genitive", "год": "nominative"}
        if not frac and word.lower() in years and 1900 <= int(num) <= 2100:  # в 2026 году
            return f"{num2words(int(num), lang='ru', to='ordinal', case=years[word.lower()])} {word}"
        if frac:
            spoken = num2words(float(f"{num}.{frac}"), lang="ru")
        else:
            spoken = re.sub(r"^одна тысяча", "тысяча", num2words(int(num), lang="ru"))
        for stem, forms in unit.items():
            if word.lower().startswith(stem) and not frac:
                return f"{spoken} {_plural(int(num), *forms)}"
        return f"{spoken} {word}".rstrip()

    return re.sub(r"(\d+)(?:[.,](\d+))?(?:\s+([А-Яа-яЁё]+))?", repl, text)


_COSY = {}


def cosy_model(work):
    if "model" not in _COSY:
        import torch
        sys.path.insert(0, COSYVOICE_DIR)
        sys.path.append(os.path.join(COSYVOICE_DIR, "third_party", "Matcha-TTS"))
        from cosyvoice.cli.cosyvoice import AutoModel
        torch.set_num_threads(os.cpu_count() or 4)
        t0 = time.time()
        _COSY["model"] = AutoModel(model_dir=os.path.join(COSYVOICE_DIR, "pretrained_models", "Fun-CosyVoice3-0.5B"))
        print(f"CosyVoice загружен за {time.time() - t0:.0f} с")
        own = os.environ.get("VOICE_PROMPT")
        wav = os.path.join(work, "prompt.wav")
        if own and os.path.exists(own):
            src, txt = own, open(own.rsplit(".", 1)[0] + ".txt", encoding="utf-8").read().strip()
        else:  # образец тембра: Дмитрий от Microsoft
            src, txt = os.path.join(work, "prompt.mp3"), COSY_PROMPT_TEXT
            asyncio.run(__import__("edge_tts").Communicate(txt, VOICE).save(src))
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", src, "-ac", "1", "-ar", "16000", wav], check=True)
        _COSY["prompt"] = (wav, "You are a helpful assistant.<|endofprompt|>" + txt)
    return _COSY["model"], _COSY["prompt"]


def cosy_save(text, path, work):
    import soundfile as sf
    import torch
    model, (wav, prompt) = cosy_model(work)
    t = time.time()
    parts = [j["tts_speech"] for j in model.inference_zero_shot(
        spoken_numbers(text), prompt, wav, stream=False, text_frontend=False)]
    audio = torch.cat(parts, dim=1).squeeze(0).cpu().numpy()
    raw = path + ".wav"
    sf.write(raw, audio, model.sample_rate)
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", raw, "-b:a", "192k", path], check=True)
    os.remove(raw)
    print(f"CosyVoice: {len(audio) / model.sample_rate:.1f} с звука за {time.time() - t:.0f} с")


def synth_cosy(texts, work):
    try:
        result = []
        for i, text in enumerate(texts):
            path = os.path.join(work, f"c{i}.mp3")
            cosy_save(text, path, work)
            result.append((path, None))
        return result
    except Exception as e:  # noqa: BLE001
        print("CosyVoice не сработал, беру голос Microsoft:", repr(e)[:300])
        return None


def synth_all(texts, work):
    if os.environ.get("VIDEO_NO_VOICE") == "1":
        return [(None, None)] * len(texts)
    if TTS_ENGINE == "cosyvoice":
        res = synth_cosy(texts, work)
        if res:
            return res
    result = []
    for i, text in enumerate(texts):
        path = os.path.join(work, f"a{i}.mp3")
        words = edge_tts_retry(text, path)
        if words is None:
            print("edge-tts недоступен, переключаюсь на gTTS.")
            break
        result.append((path, words or None))
        time.sleep(2)
    else:
        return result
    result = []
    for i, text in enumerate(texts):
        path = os.path.join(work, f"g{i}.mp3")
        if not gtts_save(text, path):
            print("Озвучка недоступна: ролик будет без голоса.")
            return [(None, None)] * len(texts)
        result.append((path, None))
    return result


# ---------- 4. Картинки ----------

def font(paths, size):
    for p in paths:
        if os.path.exists(p):
            return ImageFont.truetype(p, size)
    return ImageFont.load_default(size)


def wrap(draw, text, fnt, max_w, max_lines=None):
    lines, cur = [], ""
    for word in text.split():
        test = f"{cur} {word}".strip()
        if draw.textlength(test, font=fnt) <= max_w or not cur:
            cur = test
        else:
            lines.append(cur)
            cur = word
    if cur:
        lines.append(cur)
    if max_lines and len(lines) > max_lines:
        lines = lines[:max_lines]
        lines[-1] = lines[-1].rstrip(",.;:") + "…"
    return lines


def mix(c1, c2, t):
    return tuple(int(a + (b - a) * t) for a, b in zip(c1, c2))


def download_image(url):
    if not url:
        return None
    try:
        req = urllib.request.Request(url, headers={"User-Agent": UA})
        with urllib.request.urlopen(req, timeout=20) as r:
            return Image.open(io.BytesIO(r.read())).convert("RGB")
    except Exception as e:  # noqa: BLE001
        print("картинка не скачалась:", url[:80], str(e)[:80])
        return None


def gradient(c1, c2):
    img = Image.new("RGB", (W, H))
    d = ImageDraw.Draw(img)
    for y in range(H):
        d.line((0, y, W, y), fill=mix(c1, c2, y / H))
    return img


def draw_gamepad(d, cx, cy, s, fill, hole):
    for dx in (-1, 1):
        hx = cx + dx * int(0.72 * s)
        d.ellipse([hx - int(.42 * s), cy - int(.1 * s), hx + int(.42 * s), cy + int(.85 * s)], fill=fill)
    d.rounded_rectangle([cx - int(1.1 * s), cy - int(.58 * s), cx + int(1.1 * s), cy + int(.58 * s)],
                        radius=int(.5 * s), fill=fill)
    lx, a, b = cx - int(.62 * s), int(.11 * s), int(.30 * s)
    d.rectangle([lx - a, cy - b, lx + a, cy + b], fill=hole)
    d.rectangle([lx - b, cy - a, lx + b, cy + a], fill=hole)
    rx, r, o = cx + int(.62 * s), int(.11 * s), int(.22 * s)
    for bx, by in ((rx, cy - o), (rx, cy + o), (rx - o, cy), (rx + o, cy)):
        d.ellipse([bx - r, by - r, bx + r, by + r], fill=hole)


def collage(arts):
    """Фон для начала и конца: наклонная стена из обложек игр дня."""
    tile_w, tile_h, gap = 520, 300, 26
    big = Image.new("RGB", (W * 2, H * 2), (10, 8, 22))
    k = 0
    for row, y in enumerate(range(0, H * 2, tile_h + gap)):
        shift = (row % 2) * (tile_w // 2)
        for x in range(-tile_w, W * 2, tile_w + gap):
            a = arts[k % len(arts)]
            k += 1
            big.paste(ImageOps.fit(a, (tile_w, tile_h), method=Image.LANCZOS), (x + shift, y))
    big = big.rotate(-14, resample=Image.BICUBIC, fillcolor=(10, 8, 22))
    bg = big.crop((W // 2, H // 2, W // 2 + W, H // 2 + H))
    # без цветной заливки: только лёгкое затемнение сверху (под заголовок) и снизу (под субтитры)
    shade = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    sd = ImageDraw.Draw(shade)
    for y in range(H):
        if y < 900:
            a = int(170 * (1 - y / 900))
        elif y > 1300:
            a = int(150 * (y - 1300) / (H - 1300))
        else:
            a = 0
        sd.line((0, y, W, y), fill=(0, 0, 0, a))
    bg = bg.convert("RGBA")
    bg.alpha_composite(shade)
    return bg.convert("RGB")


def background(seg, art, arts=()):
    """Фон: размытая обложка игры; для начала и конца коллаж обложек; иначе градиент."""
    color = KIND[seg["item"]["kind"]][1] if seg["kind"] == "news" else BRAND
    if seg["kind"] != "news" and arts:
        return collage(list(arts))
    if art is not None:
        bg = ImageOps.fit(art, (W, H), method=Image.LANCZOS).filter(ImageFilter.GaussianBlur(28))
        bg = Image.blend(bg, Image.new("RGB", (W, H), (6, 6, 14)), 0.55)
    else:
        bg = gradient((14, 10, 30), mix(color, (6, 6, 14), 0.6))
        layer = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        draw_gamepad(ImageDraw.Draw(layer), W // 2, 1000, 260, color + (70,), (0, 0, 0, 0))
        bg = bg.convert("RGBA")
        bg.alpha_composite(layer.filter(ImageFilter.GaussianBlur(6)))
        bg = bg.convert("RGB")
    return bg


def pill(d, x, y, text, fnt, fill, color="white", pad=(26, 12), anchor_right=False, center=False):
    tw = d.textlength(text, font=fnt)
    asc, desc = fnt.getmetrics()
    w, h = tw + pad[0] * 2, asc + desc + pad[1] * 2
    if anchor_right:
        x -= w
    if center:
        x -= w / 2
    d.rounded_rectangle((x, y, x + w, y + h), radius=h / 2, fill=fill)
    d.text((x + pad[0], y + pad[1]), text, font=fnt, fill=color)
    return h


def foreground(seg, art):
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    f_brand = font(FONT_BOLD, 40)
    pill(d, 60, 230, "ИГРО ТЕМА", f_brand, (255, 255, 255, 235), color=(20, 12, 40))
    if seg["kind"] == "news":
        p = seg["item"]
        label, color = KIND[p["kind"]]
        pill(d, W - 60, 230, f"{seg['index']}/{seg['total']}", f_brand, color + (255,), anchor_right=True)
        # плашка типа + магазин
        store = store_of(p)
        f_kind = font(FONT_BOLD, 52)
        tag = label + (f" · {store.upper()}" if store else "")
        pill(d, W // 2, 350, tag, f_kind, color + (255,), color=(255, 255, 255), pad=(34, 14), center=True)
        # карточка с обложкой
        top = 480
        if art is not None:
            cw = W - 120
            ch = int(cw * art.height / art.width)
            ch = min(ch, 600)
            cover = ImageOps.fit(art, (cw, ch), method=Image.LANCZOS)
            mask = Image.new("L", (cw, ch), 0)
            ImageDraw.Draw(mask).rounded_rectangle((0, 0, cw, ch), radius=34, fill=255)
            shadow = Image.new("RGBA", (W, H), (0, 0, 0, 0))
            ImageDraw.Draw(shadow).rounded_rectangle((60, top + 14, 60 + cw, top + ch + 14), radius=34, fill=(0, 0, 0, 160))
            img.alpha_composite(shadow.filter(ImageFilter.GaussianBlur(18)))
            img.paste(cover, (60, top), mask)
            ImageDraw.Draw(img).rounded_rectangle((60, top, 60 + cw, top + ch), radius=34, outline=color + (255,), width=5)
            top += ch + 40
        else:
            top += 80
        f_title = font(FONT_BOLD, 64)
        d = ImageDraw.Draw(img)
        lines = wrap(d, seg["title"], f_title, W - 140, max_lines=3)
        for i, line in enumerate(lines):
            d.text((W // 2, top + i * 78), line, font=f_title, fill="white", anchor="ma",
                   stroke_width=4, stroke_fill=(0, 0, 0))
        sub = card_sub(p)
        if sub:
            f_sub = font(FONT_BOLD, 56)
            pill(d, W // 2, top + len(lines) * 78 + 24, sub, f_sub, (255, 221, 51, 255),
                 color=(20, 12, 40), pad=(30, 12), center=True)
    elif seg["kind"] == "intro":
        f_big = font(FONT_BOLD, 100)
        lines = wrap(d, seg["title"], f_big, W - 140)
        for i, line in enumerate(lines):
            d.text((W // 2, 380 + i * 115), line, font=f_big, fill="white", anchor="ma",
                   stroke_width=5, stroke_fill=(0, 0, 0))
    else:
        f_big = font(FONT_BOLD, 104)
        d.text((W // 2, 380), "БОЛЬШЕ", font=f_big, fill="white", anchor="ma", stroke_width=5, stroke_fill="black")
        d.text((W // 2, 500), "ХАЛЯВЫ", font=f_big, fill=(255, 221, 51), anchor="ma", stroke_width=5, stroke_fill="black")
        pill(d, W // 2, 650, f"Telegram {CHANNEL}", font(FONT_BOLD, 56), BRAND + (255,), pad=(32, 16), center=True)
        d.text((W // 2, 780), "ссылка в профиле", font=font(FONT_REG, 46), fill=(225, 225, 240), anchor="ma")
    return img


def subtitle_chunks(text, words, duration):
    tokens = text.split()
    chunks, cur = [], []
    for tok in tokens:
        cur.append(tok)
        if len(cur) >= 4 or (len(cur) >= 2 and re.search(r"[.,!?:;—]$", tok)) or len(" ".join(cur)) > 22:
            chunks.append(" ".join(cur))
            cur = []
    if cur:
        chunks.append(" ".join(cur))
    timed = []
    if words and len(words) >= len(tokens) * 0.6:
        starts = [w[0] for w in words]
        idx, ratio = 0, len(words) / len(tokens)
        for ch in chunks:
            timed.append([starts[min(int(idx * ratio), len(starts) - 1)], ch])
            idx += len(ch.split())
    else:
        total = sum(len(c) + 3 for c in chunks)
        t = 0.0
        for ch in chunks:
            timed.append([t, ch])
            t += duration * (len(ch) + 3) / total
    out = []
    for i, (a, ch) in enumerate(timed):
        b = timed[i + 1][0] if i + 1 < len(timed) else duration
        out.append((a, max(b, a + 0.2), ch))
    return out


def subtitle_png(text, path):
    img = Image.new("RGBA", (W, 330), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    f = font(FONT_BOLD, 76)
    text = re.sub(r"[«»\"]", "", text).strip(" ,;:—-")
    lines = wrap(d, text.upper(), f, 860, max_lines=3)
    lh = 92
    y0 = (330 - lh * len(lines)) // 2
    for i, line in enumerate(lines):
        d.text((W // 2, y0 + i * lh), line, font=f, fill=(255, 221, 51), anchor="ma",
               stroke_width=7, stroke_fill=(0, 0, 0))
    img.save(path)


# ---------- 5–6. Сборка ----------

def run(cmd):
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        print(r.stderr[-2000:])
        raise RuntimeError("ffmpeg error")


def render_segment(seg, i, work, audio, words, art=None, arts=()):
    text = for_voice(seg["voice"])
    speech = ffprobe_duration(audio) if audio else max(3.0, len(text) / 15)
    dur = speech + 0.45
    bg = os.path.join(work, f"bg{i}.png")
    fg = os.path.join(work, f"fg{i}.png")
    background(seg, art, arts).save(bg)
    foreground(seg, art).save(fg)
    subs = subtitle_chunks(text, words, speech)
    inputs = ["-loop", "1", "-framerate", str(FPS), "-t", f"{dur:.2f}", "-i", bg, "-i", fg]
    for k, (_, _, ch) in enumerate(subs):
        p = os.path.join(work, f"s{i}_{k}.png")
        subtitle_png(ch, p)
        inputs += ["-i", p]
    if audio:
        inputs += ["-i", audio]
    else:
        inputs += ["-f", "lavfi", "-t", f"{dur:.2f}", "-i", "anullsrc=r=44100:cl=stereo"]
    a_idx = 2 + len(subs)
    frames = int(dur * FPS)
    zexpr = f"1+0.08*on/{frames}" if i % 2 == 0 else f"1.08-0.08*on/{frames}"
    fc = [f"[0:v]scale={W * 2}:{H * 2},zoompan=z='{zexpr}':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)'"
          f":d=1:s={W}x{H}:fps={FPS}[bg]",
          "[bg][1:v]overlay=0:0[v0]"]
    last = "v0"
    for k, (a, b, _) in enumerate(subs):
        fc.append(f"[{last}][{k + 2}:v]overlay=0:1420:enable='between(t,{a:.2f},{b:.2f})'[v{k + 1}]")
        last = f"v{k + 1}"
    fc.append(f"[{last}]fade=t=in:st=0:d=0.25,format=yuv420p[vout]")
    fc.append(f"[{a_idx}:a]aresample=44100,apad,atrim=0:{dur:.2f}[aout]")
    out = os.path.join(work, f"seg{i}.mp4")
    run(["ffmpeg", "-y", "-hide_banner", *inputs, "-filter_complex", ";".join(fc),
         "-map", "[vout]", "-map", "[aout]", "-t", f"{dur:.2f}", "-r", str(FPS),
         "-c:v", "libx264", "-preset", "veryfast", "-crf", "21", "-pix_fmt", "yuv420p",
         "-c:a", "aac", "-b:a", "160k", "-ar", "44100", "-ac", "2", out])
    return out, bool(audio)


def concat(parts, out):
    lst = out + ".txt"
    with open(lst, "w", encoding="utf-8") as f:
        for p in parts:
            f.write(f"file '{os.path.abspath(p)}'\n")
    run(["ffmpeg", "-y", "-hide_banner", "-f", "concat", "-safe", "0", "-i", lst,
         "-c:v", "copy", "-af", "loudnorm=I=-14:TP=-1.5:LRA=11", "-c:a", "aac", "-b:a", "160k",
         "-ar", "44100", "-movflags", "+faststart", out])
    os.remove(lst)


# ---------- 7. Отправка ----------

def send_video(path, caption):
    token = os.environ.get("TELEGRAM_BOT_TOKEN")
    chat = os.environ.get("TELEGRAM_VIDEO_CHAT")
    if not token or not chat:
        print("TELEGRAM_VIDEO_CHAT не задан: ролик только в ветке videos и в артефактах.")
        return
    boundary = uuid.uuid4().hex
    with open(path, "rb") as f:
        data = f.read()
    body = b""
    fields = {"chat_id": chat, "caption": caption[:1024], "supports_streaming": "true",
              "width": str(W), "height": str(H)}
    for k, v in fields.items():
        body += f"--{boundary}\r\nContent-Disposition: form-data; name=\"{k}\"\r\n\r\n{v}\r\n".encode()
    body += (f"--{boundary}\r\nContent-Disposition: form-data; name=\"video\"; filename=\"{os.path.basename(path)}\"\r\n"
             "Content-Type: video/mp4\r\n\r\n").encode() + data + f"\r\n--{boundary}--\r\n".encode()
    req = urllib.request.Request(f"https://api.telegram.org/bot{token}/sendVideo", data=body,
                                 headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})
    try:
        urllib.request.urlopen(req, timeout=180)
        print("Видео отправлено в Telegram.")
    except urllib.error.HTTPError as e:
        print(f"Telegram {e.code}: {e.read().decode('utf-8', 'ignore')[:300]}")


def main():
    news = gather_news()
    if not news:
        print("Нет новостей для видео.")
        return
    date = datetime.now(MSK)
    segments = build_script(news, date)
    os.makedirs(OUT_DIR, exist_ok=True)
    work = os.path.join(OUT_DIR, "work")
    os.makedirs(work, exist_ok=True)
    voices = synth_all([for_voice(s["voice"]) for s in segments], work)
    arts = [download_image(p.get("image")) for p in news]
    good = [a for a in arts if a is not None]
    parts, voiced = [], True
    for i, seg in enumerate(segments):
        print(f"Сегмент {i + 1}/{len(segments)}: {seg['title'][:60]}")
        art = arts[seg["index"] - 1] if seg["kind"] == "news" else None
        part, has_voice = render_segment(seg, i, work, *voices[i], art=art, arts=good)
        parts.append(part)
        voiced = voiced and has_voice
    out = os.path.join(OUT_DIR, f"igro_tema_{date:%Y%m%d}_{INDEX}.mp4")
    concat(parts, out)
    caption = build_caption(news)
    if not os.environ.get("VIDEO_NEWS_FILE") and os.environ.get("VIDEO_REMAKE") != "1":
        save_used(news)
        with open(os.path.join(ROOT, "data", f"video_last_{INDEX}.json"), "w", encoding="utf-8") as f:
            json.dump(news, f, ensure_ascii=False, indent=1)
    with open(os.path.join(OUT_DIR, f"caption_{INDEX}.txt"), "w", encoding="utf-8") as f:
        f.write(caption)
    if not os.environ.get("VIDEO_KEEP_WORK"):
        shutil.rmtree(work, ignore_errors=True)
    print(f"Готово: {out}, {ffprobe_duration(out):.1f} с, озвучка: {'да' if voiced else 'НЕТ'}")
    print(caption)
    if os.environ.get("VIDEO_SEND", "1") == "1":
        send_video(out, caption)


if __name__ == "__main__":
    main()
    sys.exit(0)
