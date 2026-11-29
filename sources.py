"""Сборщики новостей. Каждый возвращает список словарей-постов.

Формат поста:
  key       уникальный ключ (для защиты от дублей)
  kind      free | discount | release | beta | news
  title     название игры
  text      короткое описание события на русском
  url       ссылка
  image     ссылка на картинку
  price     строка с ценой (необязательно)
  expires   unix-время, после которого пост неактуален (необязательно)
  priority  чем больше, тем раньше уйдёт в канал
"""
import re
import time
import html
import logging
import xml.etree.ElementTree as ET
from datetime import datetime, timezone

import requests

log = logging.getLogger("sources")
HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; GameNewsBot/1.0)"}
TIMEOUT = 25


def _get(url, **kw):
    r = requests.get(url, headers=HEADERS, timeout=TIMEOUT, **kw)
    r.raise_for_status()
    return r


def _iso_to_ts(s):
    if not s:
        return None
    try:
        return int(datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp())
    except ValueError:
        return None


def _rub(cents):
    return f"{cents / 100:,.0f} ₽".replace(",", " ")


# ---------- Epic Games Store: бесплатные раздачи ----------
def epic_free():
    url = "https://store-site-backend-static.ak.epicgames.com/freeGamesPromotions?locale=ru&country=RU&allowCountries=RU"
    data = _get(url).json()
    items = data["data"]["Catalog"]["searchStore"]["elements"]
    out = []
    now = time.time()
    for g in items:
        promos = (g.get("promotions") or {}).get("promotionalOffers") or []
        offers = [o for p in promos for o in p.get("promotionalOffers", [])]
        free_now = [o for o in offers
                    if (o.get("discountSetting") or {}).get("discountPercentage") == 0]
        if not free_now:
            continue
        # настоящая раздача: игра обычно платная. Free-to-play и «подарки» внутри игр пропускаем
        orig = ((g.get("price") or {}).get("totalPrice") or {}).get("originalPrice") or 0
        if orig <= 0 or g.get("offerType") not in (None, "BASE_GAME", "BUNDLE", "OTHERS"):
            continue
        end = _iso_to_ts(free_now[0].get("endDate"))
        if end and end < now:
            continue
        slug = (g.get("productSlug") or g.get("urlSlug") or "")
        mappings = g.get("catalogNs", {}).get("mappings") or g.get("offerMappings") or []
        if mappings:
            slug = mappings[0].get("pageSlug") or slug
        link = f"https://store.epicgames.com/ru/p/{slug}" if slug else "https://store.epicgames.com/ru/free-games"
        image = None
        for kind in ("OfferImageWide", "DieselStoreFrontWide", "Thumbnail", "OfferImageTall"):
            image = next((i["url"] for i in g.get("keyImages", []) if i.get("type") == kind), None)
            if image:
                break
        until = datetime.fromtimestamp(end, timezone.utc).astimezone().strftime("%d.%m") if end else None
        out.append({
            "key": f"epic-free-{g.get('id')}",
            "kind": "free",
            "title": g.get("title"),
            "text": "Бесплатная раздача в Epic Games Store! Забираем и игра остаётся навсегда."
                    + (f" Успейте до {until}." if until else ""),
            "url": link,
            "image": image,
            "price": "Бесплатно",
            "expires": end,
            "priority": 100,
        })
    return out


# ---------- Steam: скидки, новинки, скоро выйдет ----------
def steam_featured():
    data = _get("https://store.steampowered.com/api/featuredcategories",
                params={"cc": "ru", "l": "russian"}).json()
    out = []
    for it in (data.get("specials") or {}).get("items", []):
        pct = it.get("discount_percent") or 0
        if pct < 30:
            continue
        price = f"{_rub(it['final_price'])} вместо {_rub(it['original_price'])}" if it.get("final_price") else None
        if it.get("final_price") == 0:
            kind, prio, text = "free", 95, "Игра временно бесплатна в Steam!"
        else:
            kind, prio, text = "discount", 40 + pct // 2, f"Скидка −{pct}% в Steam."
        out.append({
            "key": f"steam-sale-{it['id']}-{it.get('discount_expiration', '')}",
            "kind": kind,
            "title": it.get("name"),
            "text": text,
            "url": f"https://store.steampowered.com/app/{it['id']}/",
            "image": it.get("header_image") or it.get("large_capsule_image"),
            "price": price,
            "expires": it.get("discount_expiration"),
            "priority": prio,
        })
    for it in (data.get("new_releases") or {}).get("items", [])[:10]:
        out.append({
            "key": f"steam-release-{it['id']}",
            "kind": "release",
            "title": it.get("name"),
            "text": "Новинка вышла в Steam.",
            "url": f"https://store.steampowered.com/app/{it['id']}/",
            "image": it.get("header_image") or it.get("large_capsule_image"),
            "price": _rub(it["final_price"]) if it.get("final_price") else None,
            "expires": int(time.time()) + 3 * 86400,
            "priority": 60,
        })
    for it in (data.get("coming_soon") or {}).get("items", [])[:5]:
        out.append({
            "key": f"steam-soon-{it['id']}",
            "kind": "release",
            "title": it.get("name"),
            "text": "Скоро выходит в Steam, добавляйте в список желаемого.",
            "url": f"https://store.steampowered.com/app/{it['id']}/",
            "image": it.get("header_image") or it.get("large_capsule_image"),
            "price": None,
            "expires": int(time.time()) + 5 * 86400,
            "priority": 45,
        })
    return out


# ---------- GOG: скидки ----------
def gog_discounts():
    data = _get("https://catalog.gog.com/v1/catalog", params={
        "limit": 20, "order": "desc:trending", "discounted": "eq:true",
        "productType": "in:game,pack", "countryCode": "RU",
        "locale": "ru-RU", "currencyCode": "RUB",
    }).json()
    out = []
    for p in data.get("products", []):
        price = p.get("price") or {}
        disc = price.get("discount") or ""
        m = re.search(r"(\d+)", disc)
        pct = int(m.group(1)) if m else 0
        if pct < 40:
            continue
        final, base = price.get("final"), price.get("base")
        out.append({
            "key": f"gog-sale-{p.get('id')}-{final}",
            "kind": "discount",
            "title": p.get("title"),
            "text": f"Скидка −{pct}% в GOG (без DRM, игра навсегда ваша).",
            "url": p.get("storeLink") or f"https://www.gog.com/ru/game/{p.get('slug')}",
            "image": p.get("coverHorizontal") or p.get("coverVertical"),
            "price": f"{final} вместо {base}" if final and base else final,
            "expires": int(time.time()) + 2 * 86400,
            "priority": 35 + pct // 2,
        })
    return out


# ---------- RSS игровых СМИ: беты, ранний доступ, релизы ----------
RSS_FEEDS = [
    "https://stopgame.ru/rss/rss_news.xml",
    "https://www.igromania.ru/rss/news.rss",
]
BETA_RE = re.compile(r"\bбет[аыуе]|\bbeta\b|ранн(ий|его|ем) доступ|early access|плейтест|playtest|"
                     r"вышла из|покинула ранний|релиз|вышла на|состоялся выход|дата выхода", re.I)


def _rss_image(item):
    for tag in ("enclosure", "{http://search.yahoo.com/mrss/}content",
                "{http://search.yahoo.com/mrss/}thumbnail"):
        el = item.find(tag)
        if el is not None and el.get("url"):
            return el.get("url")
    desc = item.findtext("description") or ""
    m = re.search(r'<img[^>]+src="([^"]+)"', desc)
    return m.group(1) if m else None


def rss_news():
    out = []
    for feed in RSS_FEEDS:
        try:
            root = ET.fromstring(_get(feed).content)
        except Exception as e:  # noqa: BLE001
            log.warning("RSS %s: %s", feed, e)
            continue
        for item in root.iter("item"):
            title = (item.findtext("title") or "").strip()
            if not title or not BETA_RE.search(title):
                continue
            image = _rss_image(item)
            if not image:
                continue  # без картинки не постим
            desc = re.sub(r"<[^>]+>", " ", item.findtext("description") or "")
            desc = re.sub(r"\s+", " ", html.unescape(desc)).strip()
            if len(desc) > 350:
                desc = desc[:350].rsplit(" ", 1)[0] + "…"
            is_beta = re.search(r"бет|beta|ранн|early|плейтест|playtest", title, re.I)
            out.append({
                "key": "rss-" + (item.findtext("link") or title),
                "kind": "beta" if is_beta else "news",
                "title": title,
                "text": desc,
                "url": item.findtext("link"),
                "image": image,
                "price": None,
                "expires": int(time.time()) + 2 * 86400,
                "priority": 70 if is_beta else 55,
            })
    return out


ALL_SOURCES = [epic_free, steam_featured, gog_discounts, rss_news]
