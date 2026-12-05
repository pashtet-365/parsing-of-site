"""
storage.py — збереження в SQLite і порівняння з попереднім запуском.
Відповідальний: учасник 3.

Таблиці в data/data.db:
  runs       — кожен запуск трекера (час початку/кінця, скільки подій, скільки помилок);
  events     — поточний стан кожної події (first_seen, last_seen, active);
  snapshots  — історія: новий рядок пишемо ЛИШЕ коли подія змінилась (без дублів);
  changes    — журнал змін: new / removed / changed (яке поле, старе → нове значення).
"""

import hashlib
import json
import sqlite3
from datetime import datetime

# Поля, зміни яких відстежуємо (жанр сюди не входить — одна подія буває в кількох жанрах)
TRACKED_FIELDS = ["title", "city", "venue", "start", "price_min", "price_max",
                  "price_text", "tickets_left", "status"]

SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
    run_id       INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at   TEXT NOT NULL,
    finished_at  TEXT,
    n_events     INTEGER,
    pages_ok     INTEGER,
    pages_failed INTEGER,
    n_new        INTEGER,
    n_changed    INTEGER,
    n_removed    INTEGER
);
CREATE TABLE IF NOT EXISTS events (
    event_key    TEXT PRIMARY KEY,
    event_id     TEXT,
    title        TEXT, genres TEXT, city TEXT, venue TEXT, address TEXT, start TEXT,
    price_min    REAL, price_max REAL, price_text TEXT, tickets_left INTEGER,
    status       TEXT, url TEXT,
    first_seen   TEXT, last_seen TEXT, last_run_id INTEGER,
    active       INTEGER DEFAULT 1,
    row_hash     TEXT
);
CREATE TABLE IF NOT EXISTS snapshots (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id       INTEGER, scraped_at TEXT, event_key TEXT,
    title        TEXT, genres TEXT, city TEXT, venue TEXT, start TEXT,
    price_min    REAL, price_max REAL, price_text TEXT, tickets_left INTEGER,
    status       TEXT, row_hash TEXT
);
CREATE TABLE IF NOT EXISTS changes (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id       INTEGER, ts TEXT, event_key TEXT, title TEXT, genres TEXT,
    change_type  TEXT,           -- new / removed / changed
    field        TEXT, old_value TEXT, new_value TEXT
);
CREATE INDEX IF NOT EXISTS idx_snap_key ON snapshots(event_key);
CREATE INDEX IF NOT EXISTS idx_changes_run ON changes(run_id);
"""


def now_iso():
    return datetime.now().replace(microsecond=0).isoformat()


def connect(db_path):
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    return conn


def row_hash(event):
    data = {f: event.get(f) for f in TRACKED_FIELDS}
    return hashlib.md5(json.dumps(data, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def start_run(conn):
    cur = conn.execute("INSERT INTO runs(started_at) VALUES (?)", (now_iso(),))
    conn.commit()
    return cur.lastrowid


def finish_run(conn, run_id, stats):
    conn.execute(
        """UPDATE runs SET finished_at=?, n_events=?, pages_ok=?, pages_failed=?,
           n_new=?, n_changed=?, n_removed=? WHERE run_id=?""",
        (now_iso(), stats["n_events"], stats["pages_ok"], stats["pages_failed"],
         stats["n_new"], stats["n_changed"], stats["n_removed"], run_id),
    )
    conn.commit()


def merge_genres(events):
    """Одна подія може бути в кількох жанрах — об'єднуємо в один запис."""
    merged = {}
    for ev in events:
        key = ev["event_key"]
        if key in merged:
            merged[key]["_genres"].add(ev["genre"])
        else:
            ev = dict(ev)
            ev["_genres"] = {ev["genre"]}
            merged[key] = ev
    for ev in merged.values():
        ev["genres"] = " | ".join(sorted(ev.pop("_genres")))
        ev.pop("genre", None)
    return merged


def _fmt(value):
    return None if value is None else str(value)


def save_and_compare(conn, run_id, events, detect_removed=True):
    """
    Зберегти події цього запуску і порівняти з попереднім станом.
    Повертає список змін (словники) — їх далі отримує notifier.
    """
    ts = now_iso()
    current = merge_genres(events)
    previous = {r["event_key"]: dict(r) for r in conn.execute("SELECT * FROM events")}
    changes = []

    for key, ev in current.items():
        h = row_hash(ev)
        old = previous.get(key)

        if old is None:
            changes.append({"change_type": "new", "event_key": key, "title": ev["title"],
                            "genres": ev["genres"], "field": None, "old_value": None,
                            "new_value": None, "event": ev})
        elif old["row_hash"] != h or not old["active"]:
            if not old["active"]:
                changes.append({"change_type": "changed", "event_key": key, "title": ev["title"],
                                "genres": ev["genres"], "field": "active", "old_value": "0",
                                "new_value": "1", "event": ev})
            for field in TRACKED_FIELDS:
                if _fmt(old.get(field)) != _fmt(ev.get(field)):
                    changes.append({"change_type": "changed", "event_key": key,
                                    "title": ev["title"], "genres": ev["genres"], "field": field,
                                    "old_value": _fmt(old.get(field)),
                                    "new_value": _fmt(ev.get(field)), "event": ev})

        # snapshot пишемо лише для нових або змінених подій -> немає дублів
        if old is None or old["row_hash"] != h:
            conn.execute(
                """INSERT INTO snapshots(run_id, scraped_at, event_key, title, genres, city, venue,
                   start, price_min, price_max, price_text, tickets_left, status, row_hash)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (run_id, ts, key, ev["title"], ev["genres"], ev["city"], ev["venue"], ev["start"],
                 ev["price_min"], ev["price_max"], ev["price_text"], ev["tickets_left"],
                 ev["status"], h),
            )

        first_seen = old["first_seen"] if old else ts
        conn.execute(
            """INSERT OR REPLACE INTO events(event_key, event_id, title, genres, city, venue, address,
               start, price_min, price_max, price_text, tickets_left, status, url,
               first_seen, last_seen, last_run_id, active, row_hash)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,1,?)""",
            (key, ev["event_id"], ev["title"], ev["genres"], ev["city"], ev["venue"], ev["address"],
             ev["start"], ev["price_min"], ev["price_max"], ev["price_text"], ev["tickets_left"],
             ev["status"], ev["url"], first_seen, ts, run_id, h),
        )

    # Зниклі події: були активні, а в цьому запуску їх немає.
    # Якщо частина сторінок не завантажилась — не робимо висновків (detect_removed=False).
    if detect_removed:
        for key, old in previous.items():
            if old["active"] and key not in current:
                reason = "past" if (old["start"] or "") < ts else "disappeared"
                changes.append({"change_type": "removed", "event_key": key, "title": old["title"],
                                "genres": old["genres"], "field": "reason", "old_value": None,
                                "new_value": reason, "event": old})
                conn.execute("UPDATE events SET active=0 WHERE event_key=?", (key,))

    conn.executemany(
        """INSERT INTO changes(run_id, ts, event_key, title, genres, change_type, field,
           old_value, new_value) VALUES (?,?,?,?,?,?,?,?,?)""",
        [(run_id, ts, c["event_key"], c["title"], c["genres"], c["change_type"], c["field"],
          c["old_value"], c["new_value"]) for c in changes],
    )
    conn.commit()
    return changes


def summarize(changes):
    """Скільки нових / змінених / зниклих подій."""
    new = sum(1 for c in changes if c["change_type"] == "new")
    removed = sum(1 for c in changes if c["change_type"] == "removed")
    changed = len({c["event_key"] for c in changes if c["change_type"] == "changed"})
    return new, changed, removed
