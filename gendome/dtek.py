"""График отключений с сайта ДТЭК: страница «Відключення» сама несёт график всех очередей на сегодня и завтра.

Адрес дома не нужен и никуда не отправляется — берётся только общая таблица очередей.
Один запрос страницы не чаще раза в MIN_GAP секунд (страница большая, сайт обновляет её раз в 15 минут).
"""
from __future__ import annotations

import datetime as dt
import json
import logging
import re
import time
import urllib.request

log = logging.getLogger(__name__)

# Одинаковый движок сайта у всех областей ДТЭК; вживую проверена только Одесская.
SOURCES = {
    "oem": ("Одесская область (ДТЭК)", "https://www.dtek-oem.com.ua/ua/shutdowns"),
    "kem": ("Киев (ДТЭК)", "https://www.dtek-kem.com.ua/ua/shutdowns"),
    "krem": ("Киевская область (ДТЭК)", "https://www.dtek-krem.com.ua/ua/shutdowns"),
    "dnem": ("Днепропетровская область (ДТЭК)", "https://www.dtek-dnem.com.ua/ua/shutdowns"),
    "dem": ("Донецкая область (ДТЭК)", "https://www.dtek-dem.com.ua/ua/shutdowns"),
}
PERIOD = 30 * 60          # как часто полоска сама заглядывает на сайт
MIN_GAP = 120             # чаще этого страницу не запрашиваем ни при каких условиях
MAX_PAGE = 6 * 1024 * 1024
AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) GendomeMonitor"
_last_try = 0.0


class DtekError(Exception):
    """Текст — готовое объяснение для человека."""


def parse(html: str) -> dict:
    """{"days": {"ГГГГ-ММ-ДД": {группа: [[с, по], …]}}, "updated": "ГГГГ-ММ-ДД ЧЧ:ММ" | None, "maybe": bool}."""
    m = re.search(r"DisconSchedule\.fact\s*=\s*", html)
    if not m:
        raise DtekError("на странице ДТЭК не найден график (сайт изменился?)")
    try:
        fact, _ = json.JSONDecoder().raw_decode(html, m.end())
        data = fact["data"]
    except (ValueError, KeyError, TypeError) as e:
        raise DtekError("график на странице ДТЭК не читается") from e
    days: dict[str, dict] = {}
    maybe = False
    for ts, groups in (data or {}).items():
        try:    # ключ — полночь по Киеву; +6 ч, чтобы пояс ПК не сдвинул дату
            day = dt.datetime.fromtimestamp(int(ts) + 6 * 3600).date().isoformat()
        except (ValueError, OSError, OverflowError):
            continue
        out = {}
        for name, hours in (groups or {}).items():
            g = str(name).removeprefix("GPV")
            iv = []
            for h, state in (hours or {}).items():
                try:
                    a = (int(h) - 1) * 60
                except ValueError:
                    continue
                if not 0 <= a < 1440:
                    continue
                if state == "no":
                    iv.append([a, a + 60])
                elif state == "first":
                    iv.append([a, a + 30])
                elif state == "second":
                    iv.append([a + 30, a + 60])
                elif state != "yes":
                    maybe = True              # «возможно отключение» — в график не берём
            out[g] = sorted(iv)
        if out:
            days[day] = out
    if not days:
        raise DtekError("на сайте ДТЭК сейчас нет графика")
    updated = None
    try:
        updated = dt.datetime.strptime(str(fact.get("update", "")), "%d.%m.%Y %H:%M").strftime("%Y-%m-%d %H:%M")
    except ValueError:
        pass
    return {"days": days, "updated": updated, "maybe": maybe}


def fetch(source: str, timeout: float = 25, force: bool = False) -> dict:
    """Скачать и разобрать график. DtekError — с понятным текстом."""
    global _last_try
    if source not in SOURCES:
        raise DtekError("источник графика не выбран")
    now = time.time()
    if not force and now - _last_try < MIN_GAP:
        raise DtekError("только что проверяли — попробуй через пару минут")
    _last_try = now
    req = urllib.request.Request(SOURCES[source][1], headers={"User-Agent": AGENT, "Accept-Language": "uk,ru"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read(MAX_PAGE + 1)
    except Exception as e:  # noqa: BLE001
        raise DtekError("сайт ДТЭК не ответил") from e
    if len(raw) > MAX_PAGE:
        raise DtekError("страница ДТЭК неожиданно большая")
    return parse(raw.decode("utf-8", "replace"))


def update(source: str, force: bool = False) -> dict:
    """Скачать и сохранить в общий график. -> {"ok", "days": [даты], "updated", "error"}."""
    from . import schedule
    try:
        res = fetch(source, force=force)
    except DtekError as e:
        return {"ok": False, "days": [], "updated": None, "error": str(e)}
    saved = []
    data = schedule.load()
    for day, groups in sorted(res["days"].items()):
        old = (data["days"].get(day) or {}).get("groups")
        new = {g: schedule._merge(groups.get(g) or []) for g in schedule.GROUPS}
        if old != new or (data["days"].get(day) or {}).get("source") != "dtek":
            schedule.save_day(day, groups, res["updated"], "dtek")
            saved.append(day)
    return {"ok": True, "days": saved, "updated": res["updated"], "error": ""}
