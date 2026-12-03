"""График отключений с сайтов облэнерго.

ДТЭК: страница «Відключення» сама несёт график всех очередей на сегодня и завтра (DisconSchedule.fact).
Запорожьеоблэнерго: страница со статьями «N грудня … ГПВ» и строками «2.1: 00:00 – 04:30, …».
Адрес дома не нужен и никуда не отправляется — берётся только общая таблица очередей.
Один запрос страницы не чаще раза в MIN_GAP секунд.
"""
from __future__ import annotations

import datetime as dt
import html as html_lib
import json
import logging
import os
import re
import ssl
import subprocess
import time
import urllib.error
import urllib.request

log = logging.getLogger(__name__)

# Одинаковый движок сайта у всех областей ДТЭК; вживую проверена только Одесская.
SOURCES = {
    "oem": ("Одесская область (ДТЭК)", "https://www.dtek-oem.com.ua/ua/shutdowns"),
    "kem": ("Киев (ДТЭК)", "https://www.dtek-kem.com.ua/ua/shutdowns"),
    "krem": ("Киевская область (ДТЭК)", "https://www.dtek-krem.com.ua/ua/shutdowns"),
    "dnem": ("Днепропетровская область (ДТЭК)", "https://www.dtek-dnem.com.ua/ua/shutdowns"),
    "dem": ("Донецкая область (ДТЭК)", "https://www.dtek-dem.com.ua/ua/shutdowns"),
    "zoe": ("Запорожская область (Запорожьеоблэнерго)", "https://www.zoe.com.ua/outage/"),
}
UK_MONTHS = ["січня", "лютого", "березня", "квітня", "травня", "червня", "липня", "серпня", "вересня", "жовтня",
             "листопада", "грудня"]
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


def parse_zoe(html: str, today: dt.date | None = None) -> dict:
    """Запорожьеоблэнерго: статьи с заголовком «… 4 ГРУДНЯ … (оновлено 08:44)» и строками очередей.

    На один день бывает несколько статей (обновления) — берётся верхняя: страница идёт от новых к старым.
    (По времени «оновлено» выбирать нельзя: обновление на завтра часто выходит накануне вечером.)
    """
    today = today or dt.date.today()
    best: dict[str, tuple] = {}                      # дата -> (время обновления, очереди)
    for art in re.findall(r"<article\b.*?</article>", html, re.S | re.I):
        head = re.search(r"<h[1-4][^>]*>(.*?)</h[1-4]>", art, re.S | re.I)
        if not head:
            continue
        title = html_lib.unescape(re.sub(r"<[^>]+>", " ", head.group(1))).lower()
        m = re.search(r"(\d{1,2})\s+(" + "|".join(UK_MONTHS) + r")", title)
        if not m:
            continue
        day_n, month = int(m.group(1)), UK_MONTHS.index(m.group(2)) + 1
        day = None
        for year in (today.year, today.year + 1, today.year - 1):
            try:
                cand = dt.date(year, month, day_n)
            except ValueError:
                continue
            if abs((cand - today).days) <= 60:
                day = cand
                break
        if day is None:
            continue
        text = html_lib.unescape(re.sub(r"<[^>]+>", "\n", art))
        groups: dict[str, list] = {}
        for g, body in re.findall(r"^\s*([1-6]\.[12])\s*:\s*(.+)$", text, re.M):
            iv = []
            for h1, m1, h2, m2 in re.findall(r"(\d{1,2})[:.](\d{2})\s*[–—-]\s*(\d{1,2})[:.](\d{2})", body):
                a, b = int(h1) * 60 + int(m1), int(h2) * 60 + int(m2)
                if 0 <= a < b <= 1440:
                    iv.append([a, b])
            groups.setdefault(g, sorted(iv))
        if len(groups) < 6:                           # статья не про график по очередям
            if not groups and re.search(r"скасован|не застосов", text.lower()):
                groups = {}                           # отключения на этот день отменены
            else:
                continue
        u = re.search(r"оновлено\s*(?:о|об)?\s*(\d{1,2})[:.](\d{2})", title)
        stamp = int(u.group(1)) * 60 + int(u.group(2)) if u else -1
        key = day.isoformat()
        if key not in best:
            best[key] = (stamp, groups)
    if not best:
        raise DtekError("на сайте Запорожьеоблэнерго сейчас нет графика (или страница изменилась)")
    days = {k: v[1] for k, v in best.items() if abs((dt.date.fromisoformat(k) - today).days) <= 2}
    if not days:
        raise DtekError("на сайте Запорожьеоблэнерго нет графика на ближайшие дни")
    stamps = {}
    for k in days:
        if best[k][0] >= 0:                          # день обновления не пишут: если время ещё не наступило — это вчера
            when = dt.datetime.combine(dt.date.fromisoformat(k), dt.time(best[k][0] // 60 % 24, best[k][0] % 60))
            while when > dt.datetime.now() + dt.timedelta(minutes=5) or when.date() > dt.date.fromisoformat(k):
                when -= dt.timedelta(days=1)
            stamps[k] = when.strftime("%Y-%m-%d %H:%M")
    return {"days": days, "updated": None, "updated_days": stamps, "maybe": False}


def _download(url: str, timeout: float) -> bytes:
    """Страница целиком. Если Python не доверяет сертификату сайта, а Windows доверяет
    (корневые сертификаты Windows подгружает сама, Python их может не видеть) — качаем средствами Windows."""
    req = urllib.request.Request(url, headers={"User-Agent": AGENT, "Accept-Language": "uk,ru"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.read(MAX_PAGE + 1)
    except urllib.error.URLError as e:
        if not isinstance(e.reason, ssl.SSLCertVerificationError):
            raise
    curl = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "curl.exe")
    out = subprocess.run([curl, "-sS", "--fail", "--compressed", "--max-time", str(int(timeout)),
                          "--max-filesize", str(MAX_PAGE), "-A", AGENT, "-H", "Accept-Language: uk,ru", url],
                         capture_output=True, timeout=timeout + 5, creationflags=0x08000000)
    if out.returncode != 0:                           # сертификат проверяет сама Windows; не прошёл — не качаем
        raise OSError(f"curl: {out.returncode}")
    return out.stdout


def fetch(source: str, timeout: float = 25, force: bool = False) -> dict:
    """Скачать и разобрать график. DtekError — с понятным текстом."""
    global _last_try
    if source not in SOURCES:
        raise DtekError("источник графика не выбран")
    now = time.time()
    if not force and now - _last_try < MIN_GAP:
        raise DtekError("только что проверяли — попробуй через пару минут")
    _last_try = now
    try:
        raw = _download(SOURCES[source][1], timeout)
    except Exception as e:  # noqa: BLE001
        raise DtekError("сайт с графиком не ответил") from e
    if len(raw) > MAX_PAGE:
        raise DtekError("страница с графиком неожиданно большая")
    text = raw.decode("utf-8", "replace")
    return parse_zoe(text) if source == "zoe" else parse(text)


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
            schedule.save_day(day, groups, (res.get("updated_days") or {}).get(day) or res["updated"], "dtek")
            saved.append(day)
    return {"ok": True, "days": saved, "updated": res["updated"], "error": ""}
