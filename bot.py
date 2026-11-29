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
"""
import os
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


def collect(state):
    now = time.time()
    known = set(state["posted"]) | {p["key"] for p in state["queue"]}
    # одна игра не чаще раза в 3 дня, даже из разных магазинов
    recent_titles = {v.get("t") for v in state["posted"].values() if now - v.get("at", 0) < 3 * 86400}
    recent_titles |= {title_key(p["title"]) for p in state["queue"]}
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
            if p["key"] in known or tk in recent_titles:
                continue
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


def caption(p):
    e = html.escape
    lines = [f"{EMOJI[p['kind']]} <b>{HEAD[p['kind']]}</b>", "", f"<b>{e(p['title'])}</b>"]
    if p.get("text"):
        lines += ["", e(p["text"])]
    if p.get("price"):
        lines += ["", f"💰 {e(p['price'])}"]
    lines += ["", f'👉 <a href="{e(p["url"], quote=True)}">Открыть в магазине</a>' if p["kind"] in ("free", "discount", "release")
              else f'👉 <a href="{e(p["url"], quote=True)}">Подробнее</a>']
    channel = os.environ.get("TELEGRAM_CHANNEL", "@IgRo_Tema")
    lines += ["", f"{TAGS[p['kind']]} · <a href=\"https://t.me/{channel.lstrip('@')}\">Подписаться на {e(channel)}</a>"]
    text = "\n".join(lines)
    if len(text) > 1024:  # лимит подписи к фото
        p = dict(p, text=p["text"][: max(0, len(p["text"]) - (len(text) - 1020))] + "…")
        return caption(p)
    return text


def send(p):
    token = os.environ["TELEGRAM_BOT_TOKEN"]
    channel = os.environ.get("TELEGRAM_CHANNEL", "@IgRo_Tema")
    r = requests.post(f"https://api.telegram.org/bot{token}/sendPhoto", timeout=30, data={
        "chat_id": channel, "photo": p["image"], "caption": caption(p), "parse_mode": "HTML",
    })
    ok = r.ok and r.json().get("ok")
    if not ok:
        log.warning("Telegram отказал (%s): %s", r.status_code, r.text[:300])
    return ok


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
        state["posted"][p["key"]] = {"at": int(time.time()), "t": title_key(p["title"])}
        if ok:
            posted += 1
            log.info("опубликовано: %s", p["title"])
    log.info("опубликовано за запуск: %d, в очереди осталось: %d", posted, len(state["queue"]))

    if not dry:
        save_state(state)


if __name__ == "__main__":
    sys.exit(main())
