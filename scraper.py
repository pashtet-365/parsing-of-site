"""
scraper.py — збір подій з internet-bilet.ua
Відповідальні: учасники 1 і 2.

Що робить:
  * fetch()           — завантажує сторінку з повторними спробами, таймаутом і затримкою;
  * parse_cards()     — витягує з HTML-сторінки список подій (словників);
  * scrape_genre()    — проходить усі сторінки жанру (пагінація через <link rel="next">).

Кожна картка події на сайті містить вбудований JSON (schema.org, <script type="application/ld+json">)
з точною датою, id події, цінами, адресою і статусом. Його ми й беремо як основне джерело,
а з HTML картки додатково витягуємо "Залишилось квитків: N" і мітки СКАСОВАНА / ПЕРЕНЕСЕНО / продано.
"""

import json
import logging
import random
import re
import time
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup

log = logging.getLogger("tracker")

BASE_URL = "https://internet-bilet.ua"
HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (student project; UCU concert tracker) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"
    ),
    "Accept-Language": "uk-UA,uk;q=0.9",
}

MONTHS = {
    "січня": 1, "лютого": 2, "березня": 3, "квітня": 4, "травня": 5, "червня": 6,
    "липня": 7, "серпня": 8, "вересня": 9, "жовтня": 10, "листопада": 11, "грудня": 12,
}

_session = requests.Session()
_session.headers.update(HEADERS)


class FetchError(Exception):
    """Сторінку не вдалося завантажити навіть після всіх повторних спроб."""


def polite_sleep(delay_range):
    """Затримка між запитами, щоб не навантажувати сайт."""
    low, high = delay_range
    time.sleep(random.uniform(low, high))


def fetch(url, retries=3, timeout=20, delay_range=(1.0, 2.5)):
    """Завантажити сторінку. Повертає HTML або кидає FetchError."""
    last_error = None
    for attempt in range(1, retries + 1):
        try:
            polite_sleep(delay_range)
            resp = _session.get(url, timeout=timeout)
            if resp.status_code == 200:
                resp.encoding = resp.encoding or "utf-8"
                return resp.text
            # 404 — повторювати немає сенсу
            if resp.status_code == 404:
                raise FetchError(f"404 Not Found: {url}")
            last_error = f"HTTP {resp.status_code}"
            log.warning("Спроба %d/%d: %s для %s", attempt, retries, last_error, url)
        except requests.RequestException as exc:
            last_error = repr(exc)
            log.warning("Спроба %d/%d: помилка мережі %s для %s", attempt, retries, exc, url)
        time.sleep(2 ** attempt)  # експоненційна пауза перед наступною спробою
    raise FetchError(f"Не вдалося завантажити {url}: {last_error}")


# ---------------------------------------------------------------- парсинг

def _to_float(value):
    try:
        return float(str(value).replace(" ", "").replace(",", "."))
    except (TypeError, ValueError):
        return None


def _parse_ua_date(text, now=None):
    """'5 грудня, 17:00' -> '2026-12-05T17:00:00' (запасний варіант, якщо немає JSON-LD)."""
    import datetime as dt
    m = re.search(r"(\d{1,2})\s+([а-яіїєґ']+),?\s*(\d{1,2}):(\d{2})", text or "", re.I)
    if not m:
        return None
    day, month_name, hh, mm = m.groups()
    month = MONTHS.get(month_name.lower())
    if not month:
        return None
    now = now or dt.datetime.now()
    year = now.year + (1 if month < now.month - 1 else 0)  # грудень -> січень наступного року
    try:
        return dt.datetime(year, month, int(day), int(hh), int(mm)).isoformat()
    except ValueError:
        return None


def _status_from_card(card_text, ld):
    """Статус події: scheduled / cancelled / postponed / sold_out."""
    text = card_text.lower()
    if "скасован" in text:
        return "cancelled"
    if "перенесено" in text:
        return "postponed"
    if "продано" in text:
        return "sold_out"
    ld_status = (ld.get("eventStatus") or "")
    if "Cancelled" in ld_status:
        return "cancelled"
    if "Postponed" in ld_status or "Rescheduled" in ld_status:
        return "postponed"
    offers = ld.get("offers") or {}
    if isinstance(offers, list):
        offers = offers[0] if offers else {}
    if "SoldOut" in (offers.get("availability") or ""):
        return "sold_out"
    return "scheduled"


def _find_card(script):
    """Знайти HTML-контейнер картки, у якому лежить JSON-LD цієї події."""
    li = script.find_parent("li")
    if li is not None:
        return li
    # запасний варіант: піднімаємося, доки не знайдемо блок з назвою події
    node = script.parent
    for _ in range(4):
        if node is None:
            break
        if node.find("span", class_="tickets") or node.find("div", class_="event-date"):
            return node
        node = node.parent
    return script.parent


def parse_cards(html, genre, page_url=""):
    """Повертає список подій зі сторінки. Поля, яких немає, = None (і пишемо warning)."""
    soup = BeautifulSoup(html, "html.parser")
    events = []
    for script in soup.find_all("script", type="application/ld+json"):
        try:
            ld = json.loads(script.string or script.get_text() or "{}")
        except json.JSONDecodeError:
            log.warning("Битий JSON-LD на %s — пропускаю картку", page_url)
            continue
        if not isinstance(ld, dict) or "Event" not in str(ld.get("@type", "")):
            continue  # це не подія (наприклад, Organization)

        card = _find_card(script)
        card_text = card.get_text(" ", strip=True) if card else ""

        location = ld.get("location") or {}
        address = location.get("address") or {}
        offers = ld.get("offers") or {}
        if isinstance(offers, list):
            offers = offers[0] if offers else {}

        url = ld.get("url") or ""
        m = re.search(r"/events/(\d+)", url)
        event_id = m.group(1) if m else None

        title_a = None
        if card:
            for a in card.find_all("a", href=True):
                if "order-btn" not in (a.get("class") or []) and a.get_text(strip=True):
                    title_a = a
                    break
        page_link = title_a["href"] if title_a else url

        tickets_tag = card.find("span", class_="tickets") if card else None
        tickets_left = None
        if tickets_tag:
            tm = re.search(r"(\d+)", tickets_tag.get_text())
            tickets_left = int(tm.group(1)) if tm else None

        price_tag = card.find("span", class_="price") if card else None
        date_tag = card.find("div", class_="event-date") if card else None

        start = ld.get("startDate") or _parse_ua_date(date_tag.get_text() if date_tag else "")
        title = (ld.get("name") or (title_a.get_text(strip=True) if title_a else "")).strip()

        if not title or not start:
            log.warning("Картка без назви або дати на %s — пропускаю", page_url)
            continue

        event = {
            "event_key": f"{event_id or page_link}|{start}",
            "event_id": event_id,
            "title": title,
            "genre": genre,
            "city": (address.get("addressLocality") or "").strip() or None,
            "venue": (location.get("name") or "").strip() or None,
            "address": (address.get("streetAddress") or "").strip() or None,
            "start": start,
            "price_min": _to_float(offers.get("lowPrice") or offers.get("price")),
            "price_max": _to_float(offers.get("highPrice")),
            "price_text": price_tag.get_text(strip=True) if price_tag else None,
            "tickets_left": tickets_left,
            "status": _status_from_card(card_text, ld),
            "url": urljoin(BASE_URL, page_link),
        }
        for field in ("city", "venue", "price_min"):
            if event[field] is None:
                log.debug("Відсутнє поле %s у '%s'", field, title)
        events.append(event)
    return events


def next_page_url(html, current_url):
    """URL наступної сторінки з <link rel="next"> або None."""
    soup = BeautifulSoup(html, "html.parser")
    link = soup.find("link", rel="next")
    if link and link.get("href"):
        return urljoin(current_url, link["href"])
    return None


def scrape_genre(name, url, max_pages=30, delay_range=(1.0, 2.5)):
    """
    Пройти всі сторінки одного жанру.
    Повертає (events, pages_ok, pages_failed).
    """
    events, pages_ok, pages_failed = [], 0, 0
    current = url
    seen_urls = set()
    while current and pages_ok + pages_failed < max_pages and current not in seen_urls:
        seen_urls.add(current)
        try:
            html = fetch(current, delay_range=delay_range)
        except FetchError as exc:
            log.error("[%s] %s", name, exc)
            pages_failed += 1
            break  # без цієї сторінки не знаємо адресу наступної
        page_events = parse_cards(html, name, current)
        pages_ok += 1
        log.info("[%s] сторінка %d: %d подій", name, pages_ok, len(page_events))
        if not page_events:
            break
        events.extend(page_events)
        current = next_page_url(html, current)
    return events, pages_ok, pages_failed
