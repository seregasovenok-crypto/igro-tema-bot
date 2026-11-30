"""Автопостинг игровых новостей в Telegram-канал.

Запуск раз в 2 часа (GitHub Actions):
  1) собирает новости из всех источников,
  2) добавляет новые в очередь (без дублей),
  3) публикует POSTS_PER_RUN (по умолчанию 3) самых важных постов с картинкой.

Переменные окружения:
  TELEGRAM_BOT_TOKEN  токен от @BotFather (секрет)
  TELEGRAM_CHANNEL    например @IgRo_Tema
  DRY_RUN=1           ничего не отправлять, только показать пост
  QUIET_HOURS=1-8     ночная пауза по Москве (пусто = без паузы)
  POSTS_PER_RUN=3     сколько постов за один запуск
  POST_GAP_SECONDS=60 пауза между постами

  python bot.py digest   еженедельная подборка «Халява и скидки недели»
"""
import os
import re
import sys
import json
import time
import html
import logging
from datetime import datetime, timedelta, timezone

import requests

from sources import ALL_SOURCES

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
log = logging.getLogger("bot")

STATE_FILE = os.path.join(os.path.dirname(__file__), "data", "state.json")
MSK = timezone(timedelta(hours=3))
POSTED_KEEP_DAYS = 60
QUEUE_MAX = 200

EMOJI = {"free": "🎁", "discount": "🔥", "release": "🚀", "beta": "🧪", "news": "📰"}
TAGS = {"free": "#халява", "discount": "#скидки", "release": "#релизы", "beta": "#бета", "news": "#новости"}
HEAD = {"free": "БЕСПЛАТНО", "discount": "СКИДКА", "release": "РЕЛИЗ", "beta": "БЕТА / РАННИЙ ДОСТУП", "news": "НОВОСТИ"}


def load_state():
    try:
        with open(STATE_FILE, encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return {"queue": [], "posted": {}}


def save_state(state):
    os.makedirs(os.path.dirname(STATE_FILE), exist_ok=True)
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=1)


def title_key(t):
    return "".join(ch for ch in (t or "").lower() if ch.isalnum())[:60]


STOP = {"the", "a", "an", "of", "in", "on", "and", "игра", "новая", "новый"}


def franchise_key(title):
    """Серия игры: «Hitman: Blood Money» и «Hitman 2» → «hitman». Чтобы не было 5 новостей про одну серию."""
    words = re.findall(r"[a-zа-яё0-9]+", (title or "").lower())
    words = [w for w in words if w not in STOP]
    return words[0] if words and len(words[0]) >= 3 else " ".join(words[:2])


def collect(state):
    now = time.time()
    known = set(state["posted"]) | {p["key"] for p in state["queue"]}
    # одна игра не чаще раза в 3 дня, даже из разных магазинов
    recent_titles = {v.get("t") for v in state["posted"].values() if now - v.get("at", 0) < 3 * 86400}
    recent_titles |= {title_key(p["title"]) for p in state["queue"]}
    # одна серия игр в очереди одновременно только один раз (кроме новостей СМИ)
    series = {franchise_key(p["title"]) for p in state["queue"] if p["kind"] != "news"}
    added = 0
    for src in ALL_SOURCES:
        try:
            items = src()
        except Exception as e:  # noqa: BLE001  источник упал, остальные работают
            log.warning("источник %s не ответил: %s", src.__name__, e)
            continue
        log.info("%s: %d шт.", src.__name__, len(items))
        for p in items:
            if not p.get("title") or not p.get("image") or not p.get("url"):
                continue
            tk = title_key(p["title"])
            fk = franchise_key(p["title"])
            if p["key"] in known or tk in recent_titles or (p["kind"] != "news" and fk in series):
                continue
            if p["kind"] != "news":
                series.add(fk)
            p["found"] = int(now)
            state["queue"].append(p)
            known.add(p["key"])
            recent_titles.add(tk)
            added += 1
    log.info("новых в очереди: %d", added)


def cleanup(state):
    now = time.time()
    state["queue"] = [p for p in state["queue"]
                      if not (p.get("expires") and p["expires"] < now + 3600)
                      and now - p.get("found", now) < 4 * 86400]
    state["queue"].sort(key=lambda p: (p["priority"], p.get("found", 0)), reverse=True)
    state["queue"] = state["queue"][:QUEUE_MAX]
    state["posted"] = {k: v for k, v in state["posted"].items()
                       if now - v.get("at", 0) < POSTED_KEEP_DAYS * 86400}


STORE_TAG = {"Steam": "#steam", "Epic Games": "#epic", "GOG": "#gog"}
KEY_STORE = {"epic": "Epic Games", "steam": "Steam", "gog": "GOG"}
CHANNEL_NAME = os.environ.get("CHANNEL_NAME", "Игро Тема")


def store_of(p):
    if "store" in p:
        return p["store"]
    return KEY_STORE.get(p["key"].split("-", 1)[0])


def plural_days(n):
    if n % 10 == 1 and n % 100 != 11:
        return f"{n} день"
    if 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14:
        return f"{n} дня"
    return f"{n} дней"


def countdown(p):
    """«⏳ Осталось 3 дня (до 03.12)» для раздач и скидок с известным сроком."""
    exp = p.get("expires")
    if p["kind"] not in ("free", "discount") or not exp or p["key"].startswith(("gog-",)):
        return None
    left = exp - time.time()
    if left <= 0:
        return None
    until = datetime.fromtimestamp(exp, MSK).strftime("%d.%m")
    if left < 86400:
        return f"⏳ Последний день! До {datetime.fromtimestamp(exp, MSK).strftime('%H:%M')} МСК"
    return f"⏳ Осталось {plural_days(int(left // 86400))} (до {until})"


def channel_link():
    return "https://t.me/" + os.environ.get("TELEGRAM_CHANNEL", "@IgRo_Tema").lstrip("@")


def caption(p):
    e = html.escape
    store = store_of(p)
    head = HEAD[p["kind"]] + (f" · {store}" if store else "")
    lines = [f"{EMOJI[p['kind']]} <b>{e(head)}</b>", "", f"<b>{e(p['title'])}</b>"]
    if p.get("text"):
        lines += ["", e(p["text"])]
    extra = []
    if p.get("price"):
        extra.append(f"💰 {e(p['price'])}")
    cd = countdown(p)
    if cd:
        extra.append(cd)
    if extra:
        lines += [""] + extra
    link_text = "Забрать" if p["kind"] == "free" else ("Открыть в магазине" if store else "Подробнее")
    lines += ["", f'👉 <a href="{e(p["url"], quote=True)}">{link_text}</a>']
    tags = " ".join(t for t in (TAGS[p["kind"]], STORE_TAG.get(store)) if t)
    lines += ["", tags, f'🎮 <a href="{channel_link()}">{e(CHANNEL_NAME)}</a> | подписывайся']
    text = "\n".join(lines)
    if len(text) > 1024:  # лимит подписи к фото
        cut = len(text) - 1020
        return caption(dict(p, text=p["text"][: max(0, len(p["text"]) - cut)] + "…"))
    return text


def tg(method, **kw):
    token = os.environ["TELEGRAM_BOT_TOKEN"]
    r = requests.post(f"https://api.telegram.org/bot{token}/{method}", timeout=60, **kw)
    ok = r.ok and r.json().get("ok")
    if not ok:
        log.warning("Telegram %s отказал (%s): %s", method, r.status_code, r.text[:300])
    return ok


def send(p):
    return tg("sendPhoto", data={
        "chat_id": os.environ.get("TELEGRAM_CHANNEL", "@IgRo_Tema"),
        "photo": p["image"], "caption": caption(p), "parse_mode": "HTML",
    })


# ---------- еженедельная подборка ----------
DIGEST_IMAGE = os.path.join(os.path.dirname(__file__), "assets", "digest.png")


def digest_text(state):
    e = html.escape
    now = time.time()
    week = [v for v in state["posted"].values()
            if now - v.get("at", 0) < 7 * 86400 and v.get("kind") in ("free", "discount") and v.get("url")]
    free = [v for v in week if v["kind"] == "free" and (not v.get("expires") or v["expires"] > now)]
    sales = sorted([v for v in week if v["kind"] == "discount"], key=lambda v: v.get("priority", 0), reverse=True)
    if not free and not sales:
        return None

    def row(v):
        store = f" · {e(v['store'])}" if v.get("store") else ""
        price = f" — {e(v['price'])}" if v.get("price") and v["kind"] == "discount" else ""
        return f'• <a href="{e(v["url"], quote=True)}">{e(v["title"])}</a>{store}{price}'

    lines = ["🗓 <b>ХАЛЯВА И ЛУЧШИЕ СКИДКИ НЕДЕЛИ</b>", ""]
    if free:
        lines += ["🎁 <b>Бесплатно прямо сейчас:</b>"] + [row(v) for v in free[:5]] + [""]
    head = lines[:]
    lines += ["🔥 <b>Топ скидок:</b>"]
    footer = ["", "Сохраняй, чтобы не потерять 📌", "#подборка", f'🎮 <a href="{channel_link()}">{e(CHANNEL_NAME)}</a> | подписывайся']
    for v in sales[:10]:
        candidate = lines + [row(v)]
        if len("\n".join(candidate + footer)) > 1024:
            break
        lines = candidate
    if lines[-1] == "🔥 <b>Топ скидок:</b>":
        lines = head
    return "\n".join(lines + footer)


def digest(dry):
    state = load_state()
    text = digest_text(state)
    if not text:
        log.info("за неделю нечего собрать в подборку")
        return
    if dry:
        print(text)
        return
    with open(DIGEST_IMAGE, "rb") as f:
        tg("sendPhoto", data={"chat_id": os.environ.get("TELEGRAM_CHANNEL", "@IgRo_Tema"),
                              "caption": text, "parse_mode": "HTML"}, files={"photo": f})


def quiet_now():
    spec = os.environ.get("QUIET_HOURS", "1-8").strip()
    if not spec:
        return False
    start, end = (int(x) for x in spec.split("-"))
    if start == end:
        return False
    h = datetime.now(MSK).hour
    return start <= h < end if start < end else (h >= start or h < end)


def main():
    dry = os.environ.get("DRY_RUN") == "1"
    if len(sys.argv) > 1 and sys.argv[1] == "digest":
        return digest(dry)
    state = load_state()
    collect(state)
    cleanup(state)

    if quiet_now() and not dry:
        log.info("ночная пауза, ничего не публикую")
        save_state(state)
        return

    per_run = int(os.environ.get("POSTS_PER_RUN", "3"))
    gap = int(os.environ.get("POST_GAP_SECONDS", "60"))
    posted, attempts = 0, 0
    used_kinds = set()
    # битая картинка или отказ Telegram: берём следующий, но не больше per_run*2 попыток
    while state["queue"] and posted < per_run and attempts < per_run * 2:
        attempts += 1
        # разнообразие: за один запуск стараемся не ставить два поста одного типа подряд
        idx = next((i for i, q in enumerate(state["queue"]) if q["kind"] not in used_kinds), 0)
        p = state["queue"].pop(idx)
        used_kinds.add(p["kind"])
        if dry:
            print(f"\n----- ПОСТ {posted + 1} (DRY RUN) -----\n" + p["image"] + "\n" + caption(p))
            posted += 1
            continue
        if posted:
            time.sleep(gap)  # пауза между постами, чтобы не выглядело как спам
        ok = send(p)
        state["posted"][p["key"]] = {
            "at": int(time.time()), "t": title_key(p["title"]), "title": p["title"], "kind": p["kind"],
            "store": store_of(p), "url": p["url"], "price": p.get("price"),
            "expires": p.get("expires"), "priority": p.get("priority", 0),
            "image": p.get("image"), "text": p.get("text"),
        }
        if ok:
            posted += 1
            log.info("опубликовано: %s", p["title"])
    log.info("опубликовано за запуск: %d, в очереди осталось: %d", posted, len(state["queue"]))

    if not dry:
        save_state(state)


if __name__ == "__main__":
    sys.exit(main())
