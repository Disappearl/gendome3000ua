"""Тексты для Telegram: состояние станции сейчас, сводка за день, график отключений."""
from __future__ import annotations

import datetime as dt
import time

from . import events as ev
from .view import Reading, clock_text, fmt_minutes, until_text

MONTHS = ["января", "февраля", "марта", "апреля", "мая", "июня", "июля", "августа", "сентября", "октября",
          "ноября", "декабря"]
HELP = ("Что я умею (можно кнопками внизу):\n/status — заряд, свет, вход и выход\n/today — сводка за сегодня\n"
        "/schedule — график отключений\n/graph — заряд за сутки картинкой\n/month — отчёт за месяц\n"
        "/loads — крупные включения за сегодня\n\nКартинку с графиком отключений просто перешли мне — запомню её.")
MONTH_NAMES = ["январь", "февраль", "март", "апрель", "май", "июнь", "июль", "август", "сентябрь", "октябрь",
               "ноябрь", "декабрь"]


def margin_text(margin: int | None) -> str:
    """Хватит ли заряда до включения по графику."""
    if margin is None:
        return ""
    if margin >= 0:
        return f"До включения хватит, запас {fmt_minutes(margin)}" if margin else "До включения хватит впритык"
    return f"До включения НЕ хватит: заряд кончится на {fmt_minutes(-margin)} раньше — отключи лишнее"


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
        if r.margin_min is not None:
            lines.append(("✅ " if r.margin_min >= 0 else "⚠️ ") + margin_text(r.margin_min))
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


def month_text(year: int, month: int, tariff: float, partial: bool = False) -> str:
    """Отчёт за месяц: отключения, потребление, деньги, ёмкость батареи."""
    a_day = dt.date(year, month, 1)
    b_day = dt.date(year + (month == 12), month % 12 + 1, 1)
    a, b = time.mktime(a_day.timetuple()), time.mktime(b_day.timetuple())
    now = time.time()
    lines = [f"{MONTH_NAMES[month - 1].capitalize()} {year}" + (" (месяц ещё идёт)" if partial else "")]
    total, count, longest, days = 0.0, 0, 0.0, set()
    for o in ev.load_outages(a):
        s, e = max(o["start"], a), min(o["end"] or now, b)
        if e > s:
            total += e - s
            count += 1
            longest = max(longest, e - s)
            d = dt.date.fromtimestamp(s)
            while d <= dt.date.fromtimestamp(e - 1):
                days.add(d)
                d += dt.timedelta(days=1)
    if count:
        lines.append(f"Без света: {ev.fmt_duration(total)} за {count} отключений, в {len(days)} днях; "
                     f"самое долгое — {ev.fmt_duration(longest)}")
    else:
        lines.append("Отключений не было")
    rows = [u for u in ev.load_usage(a) if u["t"] < b]
    if rows:
        out, grid, batt = (sum(u[k] for u in rows) for k in ("out", "grid", "batt"))
        lines.append(f"Потреблено {num(out / 1000)} кВт·ч, из них от батареи {num(batt / 1000)}")
        if tariff > 0 and grid >= 10:
            lines.append(f"Из сети взято {num(grid / 1000)} кВт·ч ≈ {money(grid, tariff)}")
    pts = [p for p in ev.capacity_points() if a <= p["t"] < b]
    if len(pts) >= 2:
        first, last = pts[0]["whpp"], pts[-1]["whpp"]
        lines.append(f"Ёмкость батареи: {num(last / 10, 2)} кВт·ч на полный заряд "
                     f"(в начале месяца {num(first / 10, 2)}, замеров {len(pts)})")
    elif pts:
        lines.append(f"Ёмкость батареи: {num(pts[0]['whpp'] / 10, 2)} кВт·ч на полный заряд (один замер)")
    return "\n".join(lines)


def loads_text(day: dt.date, open_now: list[dict] | None = None) -> str:
    """Крупные включения за день."""
    a = time.mktime(day.timetuple())
    items = [x for x in ev.load_loads(a) if x["start"] < a + 86400]
    lines = []
    for x in sorted(items, key=lambda x: -x["wh"])[:12]:
        hm = time.strftime("%H:%M", time.localtime(x["start"]))
        lines.append(f"{hm} — {x['w']} W на {ev.fmt_duration(x['end'] - x['start'])} ({x['wh']} Вт·ч)")
    for x in open_now or []:
        lines.append(f"{time.strftime('%H:%M', time.localtime(x['t']))} — {x['w']} W, работает сейчас")
    if not lines:
        return f"{day_name(day).capitalize()} крупных включений (от {ev.LOAD_STEP} W) не было."
    total = sum(x["wh"] for x in items)
    return (f"Крупные включения, {day_name(day)} (всего {len(items)}, {num(total / 1000, 2)} кВт·ч):\n"
            + "\n".join(lines))


def graph_png(hours: float = 24) -> bytes | None:
    """Картинка «заряд за сутки»: линия заряда, выход, полосы «без света». None — данных нет."""
    import io

    from PIL import Image, ImageDraw, ImageFont
    now = time.time()
    t0 = now - hours * 3600
    rows = ev.load_history(t0)
    if len(rows) < 2:
        return None
    k = 2                                        # рисуем вдвое крупнее и сглаживаем уменьшением
    W, H, L, R, T, B = 900 * k, 420 * k, 56 * k, 70 * k, 46 * k, 40 * k
    pw, ph = W - L - R, H - T - B
    img = Image.new("RGB", (W, H), (22, 22, 22))
    d = ImageDraw.Draw(img, "RGBA")

    def font(size, bold=False):
        for name in (("seguisb.ttf" if bold else "segoeui.ttf"), "arial.ttf"):
            try:
                return ImageFont.truetype(name, size * k)
            except OSError:
                continue
        return ImageFont.load_default()

    f, fb = font(13), font(16, True)
    x = lambda t: L + (t - t0) / (now - t0) * pw             # noqa: E731
    ys = lambda v: T + ph - v / 100 * ph                      # noqa: E731
    pmax = max(500, max((r[3] or 0) for r in rows))
    pmax = (int(pmax / 500) + 1) * 500
    yp = lambda v: T + ph - min(v, pmax) / pmax * ph          # noqa: E731
    for o in ev.load_outages(t0):
        a, b = max(o["start"], t0), min(o["end"] or now, now)
        if b > a:
            d.rectangle([x(a), T, max(x(a) + 2, x(b)), T + ph], fill=(255, 184, 77, 46))
    for i in range(5):
        y = T + ph - i * ph / 4
        d.line([L, y, L + pw, y], fill=(255, 255, 255, 22), width=k)
        d.text((L - 8 * k, y), f"{i * 25}%", font=f, fill=(150, 150, 150), anchor="rm")
        d.text((L + pw + 8 * k, y), f"{pmax * i // 4} W", font=f, fill=(150, 150, 150), anchor="lm")
    step = 3 if hours <= 30 else 24
    t = dt.datetime.fromtimestamp(t0).replace(minute=0, second=0, microsecond=0) + dt.timedelta(hours=1)
    while t.timestamp() <= now:
        if t.hour % step == 0:
            d.text((x(t.timestamp()), T + ph + 10 * k), f"{t:%H:%M}", font=f, fill=(150, 150, 150), anchor="mt")
        t += dt.timedelta(hours=1)

    def line(idx, yf, color, width):
        seg, prev = [], None
        for r in rows:
            v = r[idx]
            if v is None or (prev is not None and r[0] - prev > 600):
                if len(seg) > 1:
                    d.line(seg, fill=color, width=width * k, joint="curve")
                seg = []
            if v is not None:
                seg.append((x(r[0]), yf(v)))
                prev = r[0]
        if len(seg) > 1:
            d.line(seg, fill=color, width=width * k, joint="curve")

    line(3, yp, (106, 169, 255, 230), 1)
    line(1, ys, (94, 214, 130, 255), 2)
    last = next((r for r in reversed(rows) if r[1] is not None), None)
    title = "Заряд за сутки" + (f" · сейчас {last[1]} %" if last else "")
    d.text((L, 14 * k), title, font=fb, fill=(235, 235, 235))
    d.text((W - R, 18 * k), "зелёная — заряд · синяя — выход · жёлтое — без света", font=f, fill=(150, 150, 150),
           anchor="ra")
    out = io.BytesIO()
    img.resize((W // k, H // k), Image.LANCZOS).save(out, "PNG")
    return out.getvalue()
