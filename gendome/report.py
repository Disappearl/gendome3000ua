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
        "/loads — крупные включения за сегодня\n/week — неделя: часы без света и сверка с графиком\n\nКартинку с графиком отключений просто перешли мне — запомню её.")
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


def plural(n: int, one: str, few: str, many: str) -> str:
    n = abs(int(n))
    if n % 10 == 1 and n % 100 != 11:
        return one
    return few if 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14 else many


def num(v: float, digits: int = 1) -> str:
    return f"{v:.{digits}f}".replace(".", ",")


def money(wh: float, tariff: float) -> str:
    return f"{num(wh / 1000 * tariff, 2 if wh < 100000 else 0)} грн"


def grid_split(rows: list[dict]) -> dict:
    """Куда ушла энергия из сети (Вт·ч): напрямую в розетки и на зарядку батареи; потери станции —
    сколько зарядка взяла сверх того, что батарея потом отдала (заряд-разряд, инвертор, сама станция)."""
    grid = sum(u["grid"] for u in rows)
    direct = sum(max(0.0, u["out"] - u["batt"]) for u in rows)
    charge = max(0.0, grid - direct)
    batt = sum(u["batt"] for u in rows)
    return {"grid": grid, "direct": min(direct, grid), "charge": charge, "batt": batt, "loss": max(0.0, charge - batt)}


def status_text(r: Reading, regs: dict, outage_start: float | None = None) -> str:
    """Что сейчас со станцией — несколько коротких строк."""
    if not r.online:
        return f"Нет связи со станцией ({r.status or 'нет данных'})."
    lines = []
    if r.grid:
        v = regs.get(380)
        volt = f" ({v / 100:.0f} В" + (", низкое ⚠️" if v < 20700 else ", высокое ⚠️" if v > 25300 else "") + ")" if v else ""
        lines.append(f"🔋 {r.soc} % · свет есть ✅{volt}")
    elif r.grid is False:
        since = f", уже {ev.fmt_duration(time.time() - outage_start)}" if outage_start else ""
        lines.append(f"🔋 {r.soc} % · света нет ❌{since}")
    else:
        lines.append(f"🔋 {r.soc} %")
    lines.append(f"Вход {r.input_w if r.input_w is not None else '—'} W · выход {r.output_w if r.output_w is not None else '—'} W")
    faults = ev.active_faults(regs)
    if faults:
        lines.append("⚠️ Станция сообщает: " + "; ".join(faults))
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
            lines.append(f"По графику отключат: {clock_text(r.next_off)}" + (f"–{r.off_end:%H:%M}" if r.off_end else ""))
        if r.off_soc is not None and r.charge_margin is not None:
            cm = r.charge_margin
            lines.append(("✅ " if cm >= 0 else "⚠️ ") + f"К отключению будет {r.off_soc} % — "
                         + (f"хватит, запас {fmt_minutes(cm)}" if cm > 0 else "хватит впритык" if cm == 0
                            else f"не хватит {fmt_minutes(-cm)}"))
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
        lines = [f"{head}: света не было {ev.fmt_duration(total)} ({len(spans)} {plural(len(spans), 'раз', 'раза', 'раз')}: {parts})"]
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


def card_groups(own: str, extra: str) -> list[str]:
    """Группы для картинки графика: своя первой, потом дополнительные из настроек («4.1, 3.2»)."""
    out = []
    for g in [own] + extra.replace(";", ",").replace(" ", ",").split(","):
        g = g.strip()
        if g and g not in out:
            out.append(g)
    return out


def schedule_png(groups: list[str], today: dt.date | None = None, now: dt.datetime | None = None) -> bytes | None:
    """Картинка графика отключений: на каждую группу таблица «сегодня / завтра» по часам, половинки часа видны.
    None — графика на сегодня и завтра нет ни для одной группы."""
    import io

    from PIL import Image, ImageDraw

    from . import schedule
    from .cards import font
    today = today or dt.date.today()
    now = now or dt.datetime.now()
    data = schedule.load()
    days = [today, today + dt.timedelta(days=1)]
    table = {g: [schedule.intervals(g, d, data) for d in days] for g in groups}
    days_ok = [i for i in range(2) if any(table[g][i] is not None for g in groups)]
    if not groups or not days_ok:
        return None
    shift = schedule.shift_minutes()
    k = 2
    W, PAD = 1000 * k, 28 * k
    LBL = 150 * k                                    # колонка с названиями строк
    CW = (W - 2 * PAD - LBL) / 24                    # ширина часа
    HEAD, ROW = 66 * k, 46 * k                       # шапка с часами, строка дня
    PILL = 64 * k                                    # плашка «Очередь 2.1»
    block = PILL + HEAD + ROW * len(days_ok) + 24 * k
    TOP = 104 * k
    H = TOP + block * len(groups) + 84 * k
    WHITE, INK, SOFT, GRID = (255, 255, 255), (20, 20, 20), (95, 99, 104), (206, 208, 212)
    GRAY, YEL, NOW = (208, 210, 214), (255, 228, 0), (226, 60, 50)
    img = Image.new("RGB", (W, H), WHITE)
    d = ImageDraw.Draw(img, "RGBA")
    f_title, f_sub = font("segoeui.ttf", 34 * k), font("segoeui.ttf", 14 * k)
    f_pill, f_row, f_hour, f_leg = (font("seguisb.ttf", 22 * k), font("seguisb.ttf", 14 * k),
                                    font("segoeui.ttf", 12 * k), font("segoeui.ttf", 15 * k))

    def bolt(cx, cy, s, fill, cross):
        pts = [(0.15, -0.5), (-0.3, 0.08), (0.0, 0.08), (-0.15, 0.5), (0.3, -0.1), (0.0, -0.1), (0.15, -0.5)]
        d.polygon([(cx + x * s, cy + y * s) for x, y in pts], fill=fill, outline=INK, width=max(1, k))
        if cross:
            d.line([cx - 0.38 * s, cy - 0.42 * s, cx + 0.38 * s, cy + 0.42 * s], fill=INK, width=2 * k)

    d.text((W / 2, 26 * k), "График отключений", font=f_title, fill=INK, anchor="mt")
    tz = ("время по Украине" if not shift else
          f"время ПК ({'+' if shift > 0 else '−'}{abs(shift) // 60} ч к Украине)")
    upd = max(((data["days"].get(x.isoformat()) or {}).get("updated") or "") for x in days)
    d.text((W / 2, 74 * k), tz + (f" · обновлён {upd[11:16]} {upd[8:10]}.{upd[5:7]}" if len(upd) >= 16 else ""),
           font=f_sub, fill=SOFT, anchor="mt")
    y = TOP
    for g in groups:
        pw = d.textlength(f"Очередь {g}", font=f_pill) + 48 * k
        d.rounded_rectangle([W / 2 - pw / 2, y, W / 2 + pw / 2, y + 46 * k], radius=23 * k, fill=YEL)
        d.text((W / 2, y + 23 * k), f"Очередь {g}", font=f_pill, fill=INK, anchor="mm")
        y += PILL
        x0, x1 = PAD, W - PAD
        y1 = y + HEAD + ROW * len(days_ok)
        d.rounded_rectangle([x0, y, x1, y1], radius=10 * k, outline=GRID, width=k)
        d.multiline_text((x0 + 12 * k, y + HEAD / 2), "Часовые\nпромежутки", font=f_row, fill=INK, anchor="lm",
                         spacing=2 * k)
        for h in range(24):                          # подписи часов вертикально
            lab = Image.new("RGBA", (int(HEAD - 12 * k), int(CW)), (0, 0, 0, 0))
            ImageDraw.Draw(lab).text((lab.width / 2, lab.height / 2), f"{h:02d}-{h + 1:02d}", font=f_hour,
                                     fill=INK, anchor="mm")
            lab = lab.rotate(90, expand=True)
            cx = x0 + LBL + h * CW
            img.paste(lab, (int(cx + (CW - lab.width) / 2), int(y + (HEAD - lab.height) / 2)), lab)
        for r, di in enumerate(days_ok):
            ry = y + HEAD + r * ROW
            day = days[di]
            d.text((x0 + 12 * k, ry + ROW / 2), f"{'Сегодня' if di == 0 else 'Завтра'} {day:%d.%m}", font=f_row,
                   fill=INK, anchor="lm")
            iv = table[g][di]
            if iv is None:
                d.text((x0 + LBL + 12 * CW, ry + ROW / 2), "графика пока нет", font=f_leg, fill=SOFT, anchor="mm")
            for h in range(24 if iv is not None else 0):
                a, b = h * 60, h * 60 + 60
                cx = x0 + LBL + h * CW
                parts = [(max(a, s), min(b, e)) for s, e in iv if s < b and e > a]
                for s, e in parts:
                    d.rectangle([cx + (s - a) / 60 * CW, ry, cx + (e - a) / 60 * CW, ry + ROW], fill=GRAY)
                off = sum(e - s for s, e in parts)
                if off >= 60:
                    bolt(cx + CW / 2, ry + ROW / 2, 15 * k, (255, 255, 255), True)
                elif off > 0:
                    bolt(cx + CW / 2, ry + ROW / 2, 15 * k, YEL, False)
            if di == 0 and iv is not None:           # где мы сейчас
                nx = x0 + LBL + (now.hour * 60 + now.minute) / 60 * CW
                d.line([nx, ry + 3 * k, nx, ry + ROW - 3 * k], fill=NOW, width=2 * k)
        for r in range(len(days_ok) + 1):            # сетка
            yy = y + HEAD + r * ROW
            if r < len(days_ok):
                d.line([x0, yy, x1, yy], fill=GRID, width=k)
        for h in range(25):
            xx = x0 + LBL + h * CW
            if h < 24:
                d.line([xx, y, xx, y1], fill=GRID, width=k)
        y = y1 + 24 * k

    lx, ly = PAD, H - 62 * k                          # легенда
    for kind, text in (("on", "Свет есть"), ("off", "Света нет"), ("first", "Света не будет\nпервые 30 мин"),
                       ("second", "Света не будет\nвторые 30 мин"), ("now", "Сейчас")):
        bw, bh = 30 * k, 40 * k
        d.rectangle([lx, ly, lx + bw, ly + bh], fill=WHITE, outline=GRID, width=k)
        if kind == "off":
            d.rectangle([lx, ly, lx + bw, ly + bh], fill=GRAY)
            bolt(lx + bw / 2, ly + bh / 2, 15 * k, (255, 255, 255), True)
        elif kind in ("first", "second"):
            d.rectangle([lx + (0 if kind == "first" else bw / 2), ly, lx + (bw / 2 if kind == "first" else bw),
                         ly + bh], fill=GRAY)
            bolt(lx + bw / 2, ly + bh / 2, 15 * k, YEL, False)
        elif kind == "now":
            d.line([lx + bw / 2, ly + 3 * k, lx + bw / 2, ly + bh - 3 * k], fill=NOW, width=2 * k)
        d.multiline_text((lx + bw + 12 * k, ly + bh / 2), text, font=f_leg, fill=SOFT, anchor="lm", spacing=2 * k)
        lx += bw + 24 * k + d.multiline_textbbox((0, 0), text, font=f_leg)[2]
    out = io.BytesIO()
    img.resize((W // k, H // k), Image.LANCZOS).save(out, "PNG")
    return out.getvalue()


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
        lines.append(f"Без света: {ev.fmt_duration(total)} за {count} {plural(count, 'отключение', 'отключения', 'отключений')}, "
                     f"в {len(days)} {plural(len(days), 'дне', 'днях', 'днях')}; "
                     f"самое долгое — {ev.fmt_duration(longest)}")
    else:
        lines.append("Отключений не было")
    rows = [u for u in ev.load_usage(a) if u["t"] < b]
    if rows:
        out, grid, batt = (sum(u[k] for u in rows) for k in ("out", "grid", "batt"))
        lines.append(f"Потреблено {num(out / 1000)} кВт·ч, из них от батареи {num(batt / 1000)}")
        if tariff > 0 and grid >= 10:
            lines.append(f"Из сети взято {num(grid / 1000)} кВт·ч ≈ {money(grid, tariff)}")
            sp = grid_split(rows)
            if sp["charge"] >= 100:
                lines.append(f"Из них на зарядку и работу самой станции {num(sp['charge'] / 1000)} кВт·ч ≈ "
                             f"{money(sp['charge'], tariff)}"
                             + (f"; через батарею назад не вернулось ≈ {num(sp['loss'] / 1000)} кВт·ч "
                                f"({money(sp['loss'], tariff)})" if sp["batt"] >= 100 and sp["loss"] >= 50 else ""))
    pts = [p for p in ev.capacity_points() if a <= p["t"] < b]
    if len(pts) >= 2:
        first, last = pts[0]["whpp"], pts[-1]["whpp"]
        lines.append(f"Ёмкость батареи: {num(last / 10, 2)} кВт·ч на полный заряд "
                     f"(в начале месяца {num(first / 10, 2)}, замеров {len(pts)})")
    elif pts:
        lines.append(f"Ёмкость батареи: {num(pts[0]['whpp'] / 10, 2)} кВт·ч на полный заряд (один замер)")
    return "\n".join(lines)


def week_start(day: dt.date) -> dt.date:
    return day - dt.timedelta(days=day.weekday())


def _plan_spans(group: str, a: float, b: float) -> tuple[list[list[float]], set[str]]:
    """Отключения по графику (секунды, склеены через полночь) и дни, на которые график был, — для [a, b)."""
    from . import schedule
    data = schedule.load()
    spans, known = [], set()
    d = dt.date.fromtimestamp(a) - dt.timedelta(days=1)
    while time.mktime(d.timetuple()) < b + 86400:
        iv = schedule.intervals(group, d, data)
        if iv is not None:
            known.add(d.isoformat())
            base = time.mktime(d.timetuple())
            spans += [[base + x * 60, base + y * 60] for x, y in iv]
        d += dt.timedelta(days=1)
    spans.sort()
    merged: list[list[float]] = []
    for s in spans:
        if merged and s[0] - merged[-1][1] <= 60:
            merged[-1][1] = max(merged[-1][1], s[1])
        else:
            merged.append(list(s))
    return merged, known


def week_stats(monday: dt.date, group: str = "", now: float | None = None) -> dict | None:
    """Неделя с понедельника: сколько не было света и как это сходится с графиком. None — наблюдений ещё не было."""
    now = now or time.time()
    a = time.mktime(monday.timetuple())
    b = time.mktime((monday + dt.timedelta(days=7)).timetuple())
    first = ev.first_data()
    if first is None or first >= b or a > now:
        return None
    lo, hi = max(a, first), min(b, now)
    outs = [o for o in ev.load_outages(lo) if o["start"] < hi and (o["end"] or now) > lo]
    off = [(max(o["start"], lo), min(o["end"] or now, hi), o) for o in outs]
    off = [x for x in off if x[1] > x[0]]
    st = {"monday": monday.isoformat(), "partial": lo > a or hi < b, "off_s": sum(e - s for s, e, _ in off),
          "count": len(off), "longest_s": max((e - s for s, e, _ in off), default=0), "plan_s": None,
          "outside": 0, "outside_s": 0, "start_delay": None, "end_delay": None, "missed": 0, "planned": 0}
    if not group:
        return st
    try:
        plans, known = _plan_spans(group, a, b)
    except Exception:  # noqa: BLE001
        return st
    day_of = lambda t: dt.date.fromtimestamp(t).isoformat()  # noqa: E731
    if not any(day_of(t) in known for t in range(int(lo), int(hi), 3600)):
        return st                                   # на эти дни графика нет — сверять не с чем
    st["plan_s"] = sum(max(0.0, min(p[1], hi) - max(p[0], lo)) for p in plans)
    starts, ends, hit = [], [], set()
    for s, e, o in off:
        if day_of(o["start"]) not in known:
            continue
        over = [i for i, p in enumerate(plans) if min(e, p[1]) - max(s, p[0]) > 0]
        inside = sum(max(0.0, min(e, plans[i][1]) - max(s, plans[i][0])) for i in over)
        st["outside_s"] += max(0.0, (e - s) - inside)
        if not over:
            st["outside"] += 1
            continue
        p = plans[over[0]]
        hit.update(over)
        note = o.get("note") or ""
        if o["start"] >= lo and abs(o["start"] - p[0]) <= 2 * 3600 and ev.NOTE_START_UNSEEN not in note:
            starts.append((o["start"] - p[0]) / 60)
        if o["end"] and abs(o["end"] - p[1]) <= 2 * 3600 and ev.NOTE_END_UNSEEN not in note:
            ends.append((o["end"] - p[1]) / 60)
    # «обещали, но свет был» — только если полоска в это время видела свет (ПК был включён)
    lit = [t for t, _s, _i, _o, g, *_v in ev.load_history(lo) if g and t < hi]
    for i, p in enumerate(plans):
        if p[0] >= lo and p[1] <= hi and day_of(p[0]) in known:
            st["planned"] += 1
            if i not in hit and sum(p[0] <= t < p[1] for t in lit) * 60 >= (p[1] - p[0]) / 2:
                st["missed"] += 1
    st["start_delay"] = round(sum(starts) / len(starts)) if starts else None
    st["end_delay"] = round(sum(ends) / len(ends)) if ends else None
    return st


def weeks_stats(group: str = "", n: int = 8) -> list[dict]:
    """Последние n недель, свежая первой; недели до начала наблюдений пропускаются."""
    mon = week_start(dt.date.today())
    out = []
    for i in range(n):
        st = week_stats(mon - dt.timedelta(days=7 * i), group)
        if st is None:
            break
        out.append(st)
    return out


def _delay(v: int | None, what: str) -> str:
    if v is None:
        return ""
    return f"{what} " + ("минута в минуту" if abs(v) < 2 else f"в среднем на {abs(v)} мин {'позже' if v > 0 else 'раньше'}")


def week_text(st: dict, prev: dict | None = None, title: str = "") -> str:
    """Неделя одним сообщением."""
    mon = dt.date.fromisoformat(st["monday"])
    sun = mon + dt.timedelta(days=6)
    head = title or f"Неделя {mon:%d.%m}–{sun:%d.%m}"
    lines = [head + (" (не целиком)" if st["partial"] and not title else "")]
    if st["count"]:
        line = f"Без света: {ev.fmt_duration(st['off_s'])}, отключений {st['count']}, самое долгое — " \
               f"{ev.fmt_duration(st['longest_s'])}"
        if prev and not prev["partial"] and not st["partial"]:
            diff = st["off_s"] - prev["off_s"]
            if abs(diff) >= 1800:
                line += f" ({'на ' + ev.fmt_duration(abs(diff)) + (' больше' if diff > 0 else ' меньше')}, чем неделей раньше)"
        lines.append(line)
    else:
        lines.append("Отключений не было")
    if st["plan_s"] is not None:
        lines.append(f"По графику должны были отключить на {ev.fmt_duration(st['plan_s'])}" if st["plan_s"]
                     else "По графику отключений не было")
        parts = [x for x in (_delay(st["start_delay"], "выключали"), _delay(st["end_delay"], "включали")) if x]
        if parts:
            lines.append(", ".join(parts).capitalize())
        if st["outside"] or st["outside_s"] >= 600:
            lines.append(f"Вне графика: {ev.fmt_duration(st['outside_s'])}"
                         + (f" (отключений целиком вне графика — {st['outside']})" if st["outside"] else ""))
        if st["missed"]:
            lines.append(f"По графику обещали отключить, но свет был: {st['missed']} из {st['planned']}")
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
    vs = [r[5] for r in rows if r[5]]
    VH, VG = (80 * k, 24 * k) if vs else (0, 0)  # полоса напряжения сети под основным графиком
    W, H, L, R, T, B = 900 * k, 420 * k + VH + VG, 56 * k, 70 * k, 46 * k, 40 * k
    pw, ph = W - L - R, H - T - B - VH - VG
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
            d.text((x(t.timestamp()), T + ph + VG + VH + 10 * k), f"{t:%H:%M}", font=f, fill=(150, 150, 150), anchor="mt")
        t += dt.timedelta(hours=1)
    if vs:
        vlo = min(200, (min(vs) - 5) // 10 * 10)
        vhi = max(250, -(-(max(vs) + 5) // 10) * 10)
        VT = T + ph + VG
        yv = lambda v: VT + VH - (min(max(v, vlo), vhi) - vlo) / (vhi - vlo) * VH   # noqa: E731
        for v in (vlo, 230, vhi):
            d.line([L, yv(v), L + pw, yv(v)], fill=(255, 255, 255, 40 if v == 230 else 22), width=k)
            d.text((L + pw + 8 * k, yv(v)), f"{v} В", font=f, fill=(150, 150, 150), anchor="lm")
        for v in (207, 253):
            if vlo < v < vhi:
                for xx in range(L, L + pw, 8 * k):
                    d.line([xx, yv(v), min(xx + 3 * k, L + pw), yv(v)], fill=(255, 107, 94, 110), width=k)
        d.text((L - 8 * k, VT + VH / 2), "Сеть", font=f, fill=(150, 150, 150), anchor="rm")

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
    if vs:
        line(5, yv, (180, 140, 255, 255), 1)
    last = next((r for r in reversed(rows) if r[1] is not None), None)
    title = "Заряд за сутки" + (f" · сейчас {last[1]} %" if last else "")
    d.text((L, 14 * k), title, font=fb, fill=(235, 235, 235))
    legend = "зелёная — заряд · синяя — выход · " + ("фиолетовая — напряжение · " if vs else "") + "жёлтое — без света"
    d.text((W - R, 18 * k), legend, font=f, fill=(150, 150, 150), anchor="ra")
    out = io.BytesIO()
    img.resize((W // k, H // k), Image.LANCZOS).save(out, "PNG")
    return out.getvalue()
