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
        out.append({
            "key": f"epic-free-{g.get('id')}",
            "kind": "free",
            "store": "Epic Games",
            "title": g.get("title"),
            "text": "Забираем бесплатно, игра остаётся в библиотеке навсегда.",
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
            kind, prio, text = "free", 95, "Игру временно отдают бесплатно, успейте забрать."
        else:
            kind, prio, text = "discount", 40 + pct // 2, f"Скидка −{pct}%."
        out.append({
            "key": f"steam-sale-{it['id']}-{it.get('discount_expiration', '')}",
            "kind": kind,
            "store": "Steam",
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
            "store": "Steam",
            "title": it.get("name"),
            "text": "Новинка уже доступна.",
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
            "store": "Steam",
            "title": it.get("name"),
            "text": "Скоро выходит, добавляйте в список желаемого.",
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
    for p in data.get("products", [])[:12]:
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
            "store": "GOG",
            "title": p.get("title"),
            "text": f"Скидка −{pct}%. GOG без DRM, игра навсегда ваша.",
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
    "https://www.playground.ru/rss/news.xml",
    "https://gamemag.ru/rss/feed",
    "https://www.goha.ru/rss/news",
    "https://www.cybersport.ru/rss/materials",
]
# громкие игровые новости без слов «бета/релиз» тоже берём, но реже
HOT_RE = re.compile(r"трейлер|анонс|показал|дата выхода|выйдет|вышел|вышла|обновлени|дополнени|"
                    r"ремейк|ремастер|сиквел|продолжени|бесплатн|раздач|распродаж|скидк", re.I)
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
            if not title or not (BETA_RE.search(title) or HOT_RE.search(title)):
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
                "store": None,
                "title": title,
                "text": desc,
                "url": item.findtext("link"),
                "image": image,
                "price": None,
                "expires": int(time.time()) + 2 * 86400,
                "priority": 70 if is_beta else (55 if BETA_RE.search(title) else 48),
            })
    return out


# ---------- GamerPower: раздачи со всех площадок (Steam, Epic, GOG, itch.io, PlayStation, Xbox…) ----------
GP_PLATFORMS = {"pc": "ПК", "steam": "Steam", "epic-games-store": "Epic Games", "gog": "GOG",
                "itchio": "itch.io", "ubisoft": "Ubisoft", "ea-origin": "EA app", "battlenet": "Battle.net",
                "ps4": "PlayStation", "ps5": "PlayStation", "xbox-one": "Xbox", "xbox-series-xs": "Xbox",
                "nintendo-switch": "Nintendo Switch", "android": "Android", "ios": "iOS"}


def gamerpower_free():
    data = _get("https://www.gamerpower.com/api/giveaways", params={"type": "game", "sort-by": "popularity"}).json()
    out = []
    now = time.time()
    for g in data[:25] if isinstance(data, list) else []:
        if g.get("status") and g["status"].lower() != "active":
            continue
        plats = [x.strip() for x in (g.get("platforms") or "").split(",") if x.strip()]
        store = None
        for name in ("Epic Games Store", "Steam", "GOG", "Itch.io", "Ubisoft", "PlayStation", "Xbox", "Nintendo"):
            if any(name.lower() in pl.lower() for pl in plats):
                store = {"Epic Games Store": "Epic Games", "Itch.io": "itch.io"}.get(name, name)
                break
        end = _iso_to_ts((g.get("end_date") or "").replace(" ", "T")) if g.get("end_date") not in (None, "N/A") else None
        if end and end < now:
            continue
        if store == "GOG":
            continue
        title = re.sub(r"\s*\((Steam|Epic Games|GOG|PC|Xbox|PS\d|IndieGala|itch\.io)[^)]*\)\s*Giveaway$|\s*Giveaway$",
                       "", g.get("title") or "", flags=re.I).strip()
        worth = g.get("worth") or ""
        out.append({
            "key": f"gp-{g.get('id')}",
            "kind": "free",
            "store": store,
            "title": title,
            "text": "Раздают бесплатно, игра остаётся навсегда." + (f" Обычно стоит {worth}." if worth not in ("", "N/A") else ""),
            "url": g.get("open_giveaway_url") or g.get("gamerpower_url"),
            "image": g.get("image") or g.get("thumbnail"),
            "price": "Бесплатно",
            "expires": end,
            "priority": 92,
        })
    return out


# ---------- CheapShark: лучшие скидки сразу в нескольких магазинах ----------
CS_STORES = {"1": "Steam", "7": "GOG", "11": "Humble Store", "15": "Fanatical", "3": "GreenManGaming",
             "25": "Epic Games", "13": "Ubisoft Store"}


def cheapshark_deals():
    data = _get("https://www.cheapshark.com/api/1.0/deals?pageSize=60").json()
    out = []
    for d in data:
        if str(d.get("storeID")) not in CS_STORES:
            continue
        pct = int(float(d.get("savings") or 0))
        if pct < 50:
            continue
        store = CS_STORES.get(str(d.get("storeID")))
        image = None
        if d.get("steamAppID"):
            image = f"https://cdn.cloudflare.steamstatic.com/steam/apps/{d['steamAppID']}/header.jpg"
        image = image or d.get("thumb")
        out.append({
            "key": f"cs-{d.get('gameID')}-{d.get('salePrice')}",
            "kind": "discount",
            "store": store,
            "title": d.get("title"),
            "text": f"Скидка −{pct}%.",
            "url": f"https://www.cheapshark.com/redirect?dealID={d.get('dealID')}",
            "image": image,
            "price": f"${d.get('salePrice')} вместо ${d.get('normalPrice')}",
            "expires": int(time.time()) + 2 * 86400,
            "priority": 38 + pct // 2,
        })
    return out


# cheapshark_deals отключён: сервис отвечает 400 на запросы из GitHub Actions
# GOG убран по просьбе владельца канала (01.12.2026)
ALL_SOURCES = [epic_free, gamerpower_free, steam_featured, rss_news]
