import csv
import json
import os
import random
import sys
import time
from datetime import datetime

import requests
from bs4 import BeautifulSoup

# ==================== НАЛАШТУВАННЯ ====================

CONFIG = {
    "interval_minutes": 60,
    "delay_seconds": [1.0, 2.5],
    "max_pages_per_genre": 15,
    "genres": [
        {"name": "Рок, метал", "url": "https://internet-bilet.ua/uk/events-rubric/3/concert/6/rok-metall"},
        {"name": "Поп-музика", "url": "https://internet-bilet.ua/uk/events-rubric/3/concert/20/pop-muzika"},
        {"name": "Реп (Хіп-хоп)", "url": "https://internet-bilet.ua/uk/events-rubric/3/concert/21/rep-hip-hop"},
        {"name": "Електронна музика", "url": "https://internet-bilet.ua/uk/events-rubric/3/concert/19/elektronnaya-muzika"},
        {"name": "Блюз, Джаз", "url": "https://internet-bilet.ua/uk/events-rubric/3/concert/17/blyuz-dzhaz"},
        {"name": "Класична музика", "url": "https://internet-bilet.ua/uk/events-rubric/3/concert/16/klassicheskaya-muzika"},
        {"name": "Клубні концерти", "url": "https://internet-bilet.ua/uk/events-rubric/3/concert/11/klubnie-kontserti"},
        {"name": "Народна музика", "url": "https://internet-bilet.ua/uk/events-rubric/3/concert/15/narodnaya-muzika"},
        {"name": "Естрада", "url": "https://internet-bilet.ua/uk/events-rubric/3/concert/13/estrada"},
        {"name": "Шансон, романс, авторська пісня", "url": "https://internet-bilet.ua/uk/events-rubric/3/concert/18/shanson-romans-avtorskaya-pesnya"},
        {"name": "Хор", "url": "https://internet-bilet.ua/uk/events-rubric/3/concert/46/hor"},
        {"name": "Шоу", "url": "https://internet-bilet.ua/uk/events-rubric/3/concert/8/shou"},
        {"name": "Унікальний", "url": "https://internet-bilet.ua/uk/events-rubric/3/concert/32/unikalniy"},
    ],
    "notify": {
        "watch_keywords": ["Скрябін", "Бумбокс", "Океан Ельзи", "Жадан", "KARNA", "Паліндром"],
        "tickets_low_threshold": 10,
        "fast_sales_threshold": 20,
        "price_change_pct": 10,
    },
}

BASE_URL = "https://internet-bilet.ua"
DATA_DIR = "data"
STATE_FILE = os.path.join(DATA_DIR, "state.json")
SNAPSHOTS_FILE = os.path.join(DATA_DIR, "snapshots.csv")
CHANGES_FILE = os.path.join(DATA_DIR, "changes.csv")
LOG_FILE = os.path.join(DATA_DIR, "logs.txt")
NOTIFY_FILE = os.path.join(DATA_DIR, "notifications.log")

HEADERS = {
    "User-Agent": "Mozilla/5.0 (student project; UCU concert tracker)",
    "Accept-Language": "uk-UA,uk;q=0.9",
}

TRACKED_FIELDS = ["tickets_left", "price_min", "status"]


# ==================== ДОПОМІЖНІ ФУНКЦІЇ ====================

def now_str():
    """Повертає поточну дату й час у форматі 'YYYY-MM-DD HH:MM:SS'."""
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def write_log(text):
    """Виводить рядок із часом у термінал і дописує його у data/logs.txt."""
    os.makedirs(DATA_DIR, exist_ok=True)
    line = f"{now_str()} | {text}"
    print(line)
    with open(LOG_FILE, "a", encoding="utf-8") as f:
        f.write(line + "\n")


def extract_number(text):
    """Повертає перше ціле число з рядка (або None, якщо цифр немає)."""
    digits = ""
    for ch in str(text):
        if ch.isdigit():
            digits += ch
        elif digits:
            break
    return int(digits) if digits else None


def to_float(value):
    """Перетворює значення на float (або None, якщо перетворення неможливе)."""
    if value is None:
        return None
    try:
        return float(str(value).replace(" ", "").replace(",", "."))
    except ValueError:
        return None


# ==================== ЗАВАНТАЖЕННЯ ТА ПАРСИНГ ====================

def fetch_page(url, delay_range, attempt=1):
    """
    Рекурсивно завантажує HTML-сторінку з випадковою затримкою.
    Робить до 3 спроб при помилках мережі або сервера; повертає HTML або None.
    """
    time.sleep(random.uniform(delay_range[0], delay_range[1]))
    try:
        resp = requests.get(url, headers=HEADERS, timeout=20)
        if resp.status_code == 200:
            resp.encoding = resp.encoding or "utf-8"
            return resp.text
        if resp.status_code == 404:
            write_log(f"ПОМИЛКА 404: {url}")
            return None
        write_log(f"Спроба {attempt}/3: статус {resp.status_code} для {url}")
    except requests.RequestException as err:
        write_log(f"Спроба {attempt}/3: помилка мережі ({err}) для {url}")

    if attempt >= 3:
        write_log(f"Не вдалося завантажити сторінку: {url}")
        return None

    time.sleep(2 * attempt)
    return fetch_page(url, delay_range, attempt + 1)


def get_status(card_text):
    """Визначає статус події за текстом картки ('scheduled', 'sold_out', 'cancelled', 'postponed')."""
    text = card_text.lower()
    if "скасован" in text:
        return "cancelled"
    if "перенесено" in text:
        return "postponed"
    if "продано" in text:
        return "sold_out"
    return "scheduled"


def parse_cards(html, genre_name, page_url):
    """
    Генератор: розбирає HTML-сторінку через BeautifulSoup та блоки JSON-LD
    і по черзі видає (yield) словники знайдених подій.
    """
    soup = BeautifulSoup(html, "html.parser")

    for script in soup.find_all("script", type="application/ld+json"):
        try:
            ld = json.loads(script.string or script.get_text() or "{}")
        except json.JSONDecodeError:
            write_log(f"ПОПЕРЕДЖЕННЯ: битий JSON-LD на {page_url}")
            continue

        if type(ld) is not dict or "Event" not in str(ld.get("@type", "")):
            continue

        card = script.find_parent("li") or script.parent
        card_text = card.get_text(" ", strip=True) if card else ""

        location = ld.get("location") or {}
        address = location.get("address") or {}
        offers = ld.get("offers") or {}
        if type(offers) is list:
            offers = offers[0] if offers else {}

        url = ld.get("url") or ""
        full_url = url if url.startswith("http") else (BASE_URL + url if url.startswith("/") else "")

        tickets_tag = card.find("span", class_="tickets") if card else None
        tickets_left = extract_number(tickets_tag.get_text()) if tickets_tag else None

        price_tag = card.find("span", class_="price") if card else None
        price_text = price_tag.get_text(strip=True) if price_tag else None

        title = str(ld.get("name") or "").strip()
        start = str(ld.get("startDate") or "").strip()
        if not title or not start:
            continue

        yield {
            "event_key": f"{url}|{start}",
            "title": title,
            "genre": genre_name,
            "city": str(address.get("addressLocality") or "").strip() or None,
            "venue": str(location.get("name") or "").strip() or None,
            "start": start,
            "price_min": to_float(offers.get("lowPrice") or offers.get("price")),
            "price_max": to_float(offers.get("highPrice")),
            "price_text": price_text,
            "tickets_left": tickets_left,
            "status": get_status(card_text),
            "url": full_url,
        }


def get_next_page(html):
    """Шукає тег <link rel="next"> і повертає URL наступної сторінки або None."""
    soup = BeautifulSoup(html, "html.parser")
    link = soup.find("link", rel="next")
    if link and link.get("href"):
        href = link["href"]
        return href if href.startswith("http") else BASE_URL + href
    return None


def scrape_genre(name, url, max_pages, delay_range):
    """Обходить сторінки одного жанру (до max_pages) і повертає (події, ок, помилок)."""
    events, pages_ok, pages_failed = [], 0, 0
    current_url = url

    while current_url and (pages_ok + pages_failed) < max_pages:
        html = fetch_page(current_url, delay_range)
        if html is None:
            pages_failed += 1
            break
        page_events = list(parse_cards(html, name, current_url))
        pages_ok += 1
        write_log(f"[{name}] сторінка {pages_ok}: {len(page_events)} подій")
        if not page_events:
            break
        events.extend(page_events)
        current_url = get_next_page(html)

    return events, pages_ok, pages_failed


# ==================== ЗБЕРЕЖЕННЯ ТА СПОВІЩЕННЯ ====================

def merge_genres(events):
    """Об'єднує дублікати подій із різних рубрик, склеюючи їхні жанри через ' | '."""
    merged = {}
    for ev in events:
        key = ev["event_key"]
        if key in merged:
            if ev["genre"] not in merged[key]["genres_list"]:
                merged[key]["genres_list"].append(ev["genre"])
        else:
            copy_ev = dict(ev)
            copy_ev["genres_list"] = [ev["genre"]]
            merged[key] = copy_ev

    for ev in merged.values():
        ev["genres"] = " | ".join(sorted(ev.pop("genres_list")))
        ev.pop("genre", None)
    return merged


def append_csv(path, fieldnames, rows):
    """Дописує список словників у CSV-файл; додає заголовки, якщо файл новий."""
    if not rows:
        return
    file_exists = os.path.exists(path)
    with open(path, "a", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        if not file_exists:
            writer.writeheader()
        writer.writerows(rows)


def load_state():
    """Завантажує останній збережений стан і номер запуску з data/state.json."""
    if not os.path.exists(STATE_FILE):
        return {"run_id": 0, "events": {}}
    with open(STATE_FILE, "r", encoding="utf-8") as f:
        return json.load(f)


def save_state(state):
    """Зберігає актуальний стан і номер запуску у data/state.json."""
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=2)


def notify(changes, notify_cfg):
    """Перевіряє зміни за правилами, виводить сповіщення в термінал і data/notifications.log."""
    low = notify_cfg["tickets_low_threshold"]
    fast = notify_cfg["fast_sales_threshold"]
    pct = notify_cfg["price_change_pct"]
    keywords = notify_cfg["watch_keywords"]
    messages = []

    for c in changes:
        title = c["title"]
        if c["change_type"] == "new":
            if any(kw.lower() in title.lower() for kw in keywords):
                messages.append(f"Нова подія улюбленого гурту: «{title}»")
        elif c["change_type"] == "changed":
            field, old_val, new_val = c["field"], c["old_value"], c["new_value"]
            if field == "status" and new_val in ("sold_out", "cancelled", "postponed"):
                messages.append(f"Статус «{title}»: {new_val}")
            elif field == "tickets_left":
                o, n = to_float(old_val), to_float(new_val)
                if o is not None and n is not None:
                    if o >= low > n:
                        messages.append(f"Мало квитків «{title}»: лишилось {int(n)}")
                    elif (o - n) >= fast:
                        messages.append(f"Швидкі продажі «{title}»: -{int(o - n)} квитків")
            elif field == "price_min":
                o, n = to_float(old_val), to_float(new_val)
                if o and n and abs(n - o) / o * 100 >= pct:
                    messages.append(f"Зміна ціни «{title}»: {int(o)} -> {int(n)} грн")

    if not messages:
        print("Немає важливих змін для сповіщення.")
        return

    stamp = now_str()
    print(f"\n===== СПОВІЩЕННЯ ({stamp}): {len(messages)} =====")
    for msg in messages:
        print("  *", msg)
    print("=============================================\n")

    with open(NOTIFY_FILE, "a", encoding="utf-8") as f:
        for msg in messages:
            f.write(f"{stamp}\t{msg}\n")


# ==================== ГОЛОВНИЙ ЦИКЛ ====================

def run_once(cfg):
    """Виконує один запуск: збирає жанри, фіксує зміни, зберігає CSV/JSON і сповіщає."""
    state = load_state()
    run_id = state["run_id"] + 1
    previous = state["events"]
    ts = now_str()

    write_log(f"===== Запуск #{run_id} почався =====")
    t0 = time.time()

    all_events, pages_ok, pages_failed = [], 0, 0
    for genre in cfg["genres"]:
        evs, ok, failed = scrape_genre(
            genre["name"], genre["url"], cfg["max_pages_per_genre"], cfg["delay_seconds"]
        )
        all_events.extend(evs)
        pages_ok += ok
        pages_failed += failed

    current = merge_genres(all_events)
    changes = []
    snapshots_to_save = []

    def add_change(key, ev, change_type, field="", old_val="", new_val=""):
        """Вкладена функція: додає запис про зміну у список changes."""
        changes.append({
            "run_id": run_id, "ts": ts, "event_key": key, "title": ev["title"],
            "genres": ev["genres"], "change_type": change_type,
            "field": field, "old_value": old_val, "new_value": new_val,
        })

    for key, ev in current.items():
        old = previous.get(key)
        is_changed = False

        if old is None:
            is_changed = True
            add_change(key, ev, "new")
        else:
            for field in TRACKED_FIELDS:
                if str(old.get(field)) != str(ev.get(field)):
                    is_changed = True
                    add_change(key, ev, "changed", field, old.get(field), ev.get(field))

        if is_changed:
            snap = dict(ev)
            snap["run_id"] = run_id
            snap["scraped_at"] = ts
            snapshots_to_save.append(snap)

    snap_cols = [
        "run_id", "scraped_at", "event_key", "title", "genres", "city", "venue",
        "start", "price_min", "price_max", "price_text", "tickets_left", "status", "url",
    ]
    change_cols = [
        "run_id", "ts", "event_key", "title", "genres",
        "change_type", "field", "old_value", "new_value",
    ]
    append_csv(SNAPSHOTS_FILE, snap_cols, snapshots_to_save)
    append_csv(CHANGES_FILE, change_cols, changes)

    state["events"].update(current)
    state["run_id"] = run_id
    save_state(state)

    n_new = sum(1 for c in changes if c["change_type"] == "new")
    n_changed = len(set(c["event_key"] for c in changes if c["change_type"] == "changed"))
    duration = int(time.time() - t0)

    write_log(
        f"Запуск #{run_id} завершено за {duration} с | подій: {len(current)} | "
        f"ок: {pages_ok}, помилок: {pages_failed} | нових: {n_new}, змінених: {n_changed}"
    )

    if run_id > 1:
        notify(changes, cfg["notify"])
    else:
        write_log("Перший запуск — базовий стан збережено, сповіщення пропущено")


def main():
    """Точка входу: запускає один прогін (--once) або цикл за розкладом."""
    interval = CONFIG["interval_minutes"]

    if "--once" in sys.argv:
        run_once(CONFIG)
        return

    write_log(f"Трекер запущено в циклі: кожні {interval} хв. Зупинка: Ctrl+C")
    while True:
        try:
            run_once(CONFIG)
        except Exception as err:
            write_log(f"КРИТИЧНА ПОМИЛКА запуску: {err}")
        write_log(f"Чекаємо {interval} хв до наступного запуску...")
        try:
            time.sleep(interval * 60)
        except KeyboardInterrupt:
            write_log("Трекер зупинено користувачем")
            break


if __name__ == "__main__":
    main()
