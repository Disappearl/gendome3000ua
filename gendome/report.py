"""Тексты для Telegram: состояние станции сейчас, сводка за день, график отключений."""
from __future__ import annotations

import datetime as dt
import time

from . import events as ev
from .view import Reading, clock_text, fmt_minutes, until_text

MONTHS = ["января", "февраля", "марта", "апреля", "мая", "июня", "июля", "августа", "сентября", "октября",
          "ноября", "декабря"]
HELP = ("Что я умею:\n/status — заряд, свет, вход и выход\n/today — сводка за сегодня\n"
        "/schedule — график отключений\n\nКартинку с графиком отключений просто перешли мне — запомню её.")


def day_name(day: dt.date, today: dt.date | None = None) -> str:
    today = today or dt.date.today()
    delta = (day - today).days
    return {0: "сегодня", 1: "завтра", -1: "вчера"}.get(delta, "") or f"{day.day} {MONTHS[day.month - 1]}"


def num(v: float, digits: int = 1) -> str:
    return f"{v:.{digits}f}".replace(".", ",")


def money(wh: float, tariff: float) -> str:
    return f"{num(wh / 1000 * tariff, 2 if wh < 100000 else 0)} грн"


def status_text(r: Reading, regs: dict, outage_start: float | None = None) -> str:
    """Что сейчас со станцией — несколько коротких строк."""
    if not r.online:
        return f"Нет связи со станцией ({r.status or 'нет данных'})."
    lines = []
    if r.grid:
        v = regs.get(380)
        lines.append(f"🔋 {r.soc} % · свет есть ✅" + (f" ({v / 100:.0f} В)" if v else ""))
    elif r.grid is False:
        since = f", уже {ev.fmt_duration(time.time() - outage_start)}" if outage_start else ""
        lines.append(f"🔋 {r.soc} % · света нет ❌{since}")
    else:
        lines.append(f"🔋 {r.soc} %")
    lines.append(f"Вход {r.input_w if r.input_w is not None else '—'} W · выход {r.output_w if r.output_w is not None else '—'} W")
    if r.grid is False:
        m = r.left_min or r.minutes
        if m:
            lines.append(f"Хватит {until_text(m)}" + (f" ({fmt_minutes(m)})" if m < 20 * 60 else ""))
        if r.back_at:
            lines.append(f"По графику свет дадут: {clock_text(r.back_at)}")
    else:
        if r.charging and r.minutes:
            lines.append(f"До полной зарядки {fmt_minutes(r.minutes)}")
        if r.left_min:
            lines.append(f"Если свет пропадёт — хватит на {fmt_minutes(r.left_min)}")
        if r.next_off:
            lines.append(f"По графику отключат: {clock_text(r.next_off)}")
    return "\n".join(lines)


def day_text(day: dt.date, tariff: float) -> str:
    """Сводка за день: отключения и потребление."""
    a = time.mktime(day.timetuple())
    b = time.mktime((day + dt.timedelta(days=1)).timetuple())
    now = time.time()
    spans = []
    for o in ev.load_outages(a):
        s, e = max(o["start"], a), min(o["end"] or now, b)
        if e > s:
            spans.append((s, e, o["end"] is None))
    head = day_name(day).capitalize()
    if spans:
        total = sum(e - s for s, e, _ in spans)
        parts = ", ".join(time.strftime("%H:%M", time.localtime(s)) + "–" +
                          ("сейчас" if live else time.strftime("%H:%M", time.localtime(e))) for s, e, live in spans[:8])
        lines = [f"{head}: света не было {ev.fmt_duration(total)} ({len(spans)} раз: {parts})"]
    else:
        lines = [f"{head}: отключений не было"]
    rows = [u for u in ev.load_usage(a) if u["t"] < b]
    if rows:
        out, grid, batt = (sum(u[k] for u in rows) for k in ("out", "grid", "batt"))
        line = f"Потреблено {num(out / 1000, 2)} кВт·ч"
        if batt >= 10:
            line += f", из них от батареи {num(batt / 1000, 2)}"
        lines.append(line)
        if tariff > 0 and grid >= 10:
            lines.append(f"Из сети взято {num(grid / 1000, 2)} кВт·ч ≈ {money(grid, tariff)}")
    return "\n".join(lines)


def schedule_text(group: str, today: dt.date | None = None) -> str:
    """График на сегодня и завтра для своей группы."""
    try:
        from . import schedule
    except Exception:  # noqa: BLE001
        return "График отключений в этой версии недоступен."
    if not group:
        return "Группа отключений не выбрана — укажи её в настройках окна станции."
    today = today or dt.date.today()
    data = schedule.load()
    lines = []
    for day in (today, today + dt.timedelta(days=1)):
        iv = schedule.intervals(group, day, data)
        if iv is not None:
            lines.append(f"{day_name(day, today).capitalize()}, группа {group}: {schedule.fmt_intervals(iv)}")
    return "\n".join(lines) or "Графика на сегодня и завтра у меня нет — перешли мне картинку с графиком."
