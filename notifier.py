"""
notifier.py — сповіщення про важливі зміни.
Відповідальний: учасник 5.

Правила (налаштовуються в config.json -> "notify"):
  * нова подія улюбленого виконавця (watch_keywords) або жанру (watch_genres);
  * статус змінився: квитки розпродано / подію скасовано / перенесено;
  * квитків лишилось менше за поріг (tickets_low_threshold);
  * за один інтервал продали багато квитків (fast_sales_threshold);
  * ціна змінилась на price_change_pct % або більше.

Канали: термінал (завжди), файл data/notifications.log (завжди), Telegram (за бажанням).
"""

import logging
import os
from datetime import datetime

import requests

log = logging.getLogger("tracker")

STATUS_UA = {"sold_out": "квитки розпродано", "cancelled": "подію СКАСОВАНО",
             "postponed": "подію ПЕРЕНЕСЕНО", "scheduled": "у продажу"}


def _matches_watchlist(change, cfg):
    title = (change.get("title") or "").lower()
    genres = (change.get("genres") or "").lower()
    if any(k.lower() in title for k in cfg.get("watch_keywords", [])):
        return True
    if any(g.lower() in genres for g in cfg.get("watch_genres", [])):
        return True
    return False


def _to_num(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def build_messages(changes, cfg):
    """Перетворити список змін на список текстових сповіщень за правилами з конфігу."""
    messages = []
    low = cfg.get("tickets_low_threshold", 10)
    fast = cfg.get("fast_sales_threshold", 20)
    pct = cfg.get("price_change_pct", 10)

    for c in changes:
        ev = c.get("event") or {}
        name = f"«{c['title']}» ({ev.get('city') or '?'}, {(ev.get('start') or '')[:16].replace('T', ' ')})"
        watched = _matches_watchlist(c, cfg)

        if c["change_type"] == "new" and watched:
            messages.append(f"🆕 Нова подія: {name} — {ev.get('price_text') or ''} {ev.get('url') or ''}")

        elif c["change_type"] == "removed" and watched and c.get("new_value") == "disappeared":
            messages.append(f"❓ Подія зникла з сайту: {name}")

        elif c["change_type"] == "changed":
            field, old, new = c["field"], c["old_value"], c["new_value"]

            if field == "status" and new in ("sold_out", "cancelled", "postponed"):
                messages.append(f"⚠️ {name}: {STATUS_UA.get(new, new)}")

            elif field == "tickets_left":
                o, n = _to_num(old), _to_num(new)
                if o is not None and n is not None:
                    if o >= low > n:
                        messages.append(f"🔥 {name}: лишилось лише {int(n)} квитків!")
                    elif o - n >= fast:
                        messages.append(f"📈 {name}: продали {int(o - n)} квитків з минулої перевірки")
                    elif n != o and any(k.lower() in (c.get("title") or "").lower()
                                        for k in cfg.get("watch_keywords", [])):
                        messages.append(f"🎟 {name}: квитків {int(o)} → {int(n)}")

            elif field == "price_min":
                o, n = _to_num(old), _to_num(new)
                if o and n and abs(n - o) / o * 100 >= pct:
                    arrow = "подешевшало" if n < o else "подорожчало"
                    messages.append(f"💸 {name}: {arrow} {int(o)} → {int(n)} грн")

            elif field == "start" and watched:
                messages.append(f"📅 {name}: дата змінилась {old} → {new}")
    return messages


def send_telegram(text, tg_cfg):
    token = os.environ.get(tg_cfg.get("token_env", "TELEGRAM_BOT_TOKEN"))
    chat_id = os.environ.get(tg_cfg.get("chat_id_env", "TELEGRAM_CHAT_ID"))
    if not token or not chat_id:
        log.warning("Telegram увімкнено, але токен/chat_id не задані у змінних середовища")
        return
    try:
        resp = requests.post(f"https://api.telegram.org/bot{token}/sendMessage",
                             data={"chat_id": chat_id, "text": text}, timeout=15)
        if resp.status_code != 200:
            log.warning("Telegram відповів %s: %s", resp.status_code, resp.text[:200])
    except requests.RequestException as exc:
        log.warning("Не вдалося надіслати в Telegram: %s", exc)


def notify(changes, cfg, log_path="data/notifications.log"):
    """Надіслати всі сповіщення. Повертає кількість надісланих."""
    messages = build_messages(changes, cfg)
    max_n = cfg.get("max_messages_per_run", 30)
    if not messages:
        print("🔕 Немає важливих змін для сповіщення")
        return 0

    stamp = datetime.now().strftime("%Y-%m-%d %H:%M")
    shown = messages[:max_n]
    print(f"\n===== 🔔 СПОВІЩЕННЯ {stamp}: {len(messages)} =====")
    for m in shown:
        print("  " + m)
    if len(messages) > max_n:
        print(f"  ... і ще {len(messages) - max_n} (див. {log_path})")
    print("=" * 45 + "\n")

    with open(log_path, "a", encoding="utf-8") as f:
        for m in messages:
            f.write(f"{stamp}\t{m}\n")

    tg = cfg.get("telegram", {})
    if tg.get("enabled"):
        text = f"🎵 Concert tracker {stamp}\n\n" + "\n".join(shown)
        send_telegram(text[:4000], tg)  # ліміт Telegram — 4096 символів
    return len(messages)
