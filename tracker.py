"""
tracker.py — головний фоновий скрипт: запускає збір за розкладом.
Відповідальний: учасник 4 (він же тримає трекер увімкненим 24+ години).

Запуск:
    python tracker.py            # цикл: перевірка кожні interval_minutes хвилин (з config.json)
    python tracker.py --once     # один запуск (для cron / Планувальника завдань Windows)
    python tracker.py --interval 30
"""

import argparse
import json
import logging
import os
import sys
import time
from datetime import datetime, timedelta

import notifier
import scraper
import storage

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(BASE_DIR, "data")
log = logging.getLogger("tracker")


def setup_logging():
    os.makedirs(DATA_DIR, exist_ok=True)
    fmt = logging.Formatter("%(asctime)s | %(levelname)-7s | %(message)s", "%Y-%m-%d %H:%M:%S")
    log.setLevel(logging.INFO)
    log.handlers.clear()
    file_handler = logging.FileHandler(os.path.join(DATA_DIR, "logs.txt"), encoding="utf-8")
    file_handler.setFormatter(fmt)
    console = logging.StreamHandler(sys.stdout)
    console.setFormatter(fmt)
    log.addHandler(file_handler)
    log.addHandler(console)


def load_config(path=os.path.join(BASE_DIR, "config.json")):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def run_once(cfg):
    """Один повний запуск: зібрати всі жанри -> зберегти -> порівняти -> сповістити."""
    conn = storage.connect(os.path.join(DATA_DIR, "data.db"))
    run_id = storage.start_run(conn)
    t0 = time.time()
    log.info("===== Запуск #%d почався =====", run_id)

    all_events, pages_ok, pages_failed = [], 0, 0
    delay = tuple(cfg.get("delay_seconds", [1.0, 2.5]))
    for genre in cfg["genres"]:
        try:
            events, ok, failed = scraper.scrape_genre(
                genre["name"], genre["url"], cfg.get("max_pages_per_genre", 30), delay)
        except Exception as exc:  # непередбачена помилка не повинна зупиняти весь запуск
            log.exception("Жанр %s впав з помилкою: %s", genre["name"], exc)
            events, ok, failed = [], 0, 1
        all_events.extend(events)
        pages_ok += ok
        pages_failed += failed

    # Якщо якісь сторінки не завантажились — не позначаємо події як зниклі (щоб не було хибних тривог)
    detect_removed = pages_failed == 0 and len(all_events) > 0
    if not detect_removed:
        log.warning("Були помилки завантаження (%d сторінок) — зниклі події в цьому запуску не рахуємо",
                    pages_failed)

    changes = storage.save_and_compare(conn, run_id, all_events, detect_removed)
    n_new, n_changed, n_removed = storage.summarize(changes)
    n_unique = len({e["event_key"] for e in all_events})
    storage.finish_run(conn, run_id, {
        "n_events": n_unique, "pages_ok": pages_ok, "pages_failed": pages_failed,
        "n_new": n_new, "n_changed": n_changed, "n_removed": n_removed,
    })
    conn.close()

    log.info("Запуск #%d: %d унікальних подій, сторінок ок=%d, з помилкою=%d, тривалість %.0f с",
             run_id, n_unique, pages_ok, pages_failed, time.time() - t0)
    log.info("Порівняння з попереднім запуском: нових=%d, змінених=%d, зниклих=%d",
             n_new, n_changed, n_removed)
    for c in [c for c in changes if c["change_type"] == "changed"][:15]:
        log.info("   змінено «%s»: %s %s → %s", c["title"], c["field"], c["old_value"], c["new_value"])

    notifier.notify(changes, cfg.get("notify", {}), os.path.join(DATA_DIR, "notifications.log"))
    return run_id


def main():
    parser = argparse.ArgumentParser(description="Трекер концертів internet-bilet.ua")
    parser.add_argument("--once", action="store_true", help="один запуск і вихід")
    parser.add_argument("--interval", type=int, help="інтервал у хвилинах (перекриває config)")
    args = parser.parse_args()

    setup_logging()
    cfg = load_config()
    interval = args.interval or cfg.get("interval_minutes", 60)

    if args.once:
        run_once(cfg)
        return

    log.info("Трекер запущено в режимі розкладу: кожні %d хв. Зупинити: Ctrl+C", interval)
    while True:
        started = datetime.now()
        try:
            run_once(cfg)
        except Exception as exc:  # трекер не повинен падати через один невдалий запуск
            log.exception("Запуск завершився помилкою: %s", exc)
        next_run = started + timedelta(minutes=interval)
        log.info("Наступний запуск о %s (інтервал %d хв)", next_run.strftime("%H:%M:%S"), interval)
        try:
            time.sleep(max(0, (next_run - datetime.now()).total_seconds()))
        except KeyboardInterrupt:
            log.info("Трекер зупинено користувачем")
            break


if __name__ == "__main__":
    main()
