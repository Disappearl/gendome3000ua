"""Что показывать и как рисовать полоску (текст через GDI, как у Argus), без окон — проверка картинками."""
from __future__ import annotations

import datetime as dt
import os
import time
from dataclasses import dataclass

from PIL import Image

# Регистры станции (таблица key_* из приложения Gendome).
REG_SOC = 80                 # key_battery_cur_remaining, %
REG_INPUT_TOTAL = 165        # key_input_total_power, ×0.1 Вт
REG_OUTPUT_TOTAL = 166       # key_output_total_power, ×0.1 Вт
REG_DISCHARGE_MIN = 93       # key_discharge_remaining_time, минуты
REG_CHARGE_MIN = 94          # key_charge_remaining_time, минуты

STALE_SEC = 60


@dataclass
class Reading:
    soc: int | None = None
    input_w: int | None = None
    output_w: int | None = None
    minutes: int | None = None
    charging: bool = False
    online: bool = False
    status: str = ""
    grid: bool | None = None     # есть ли свет в сети (вход AC без солнца и ветра > 5 Вт)
    solar_w: int | None = None   # солнце + ветер, Вт
    # дополняет полоска (не из регистров):
    left_min: int | None = None  # свой прогноз: на сколько минут хватит при средней нагрузке
    avg_w: int | None = None     # средняя нагрузка за 15 минут
    next_off: dt.datetime | None = None   # по графику: когда отключат
    back_at: dt.datetime | None = None    # по графику: когда дадут (идёт отключение по графику)
    margin_min: int | None = None  # без света: запас (+) или нехватка (−) минут до включения по графику
    off_end: dt.datetime | None = None    # свет есть: когда по графику дадут свет после ближайшего отключения
    off_soc: int | None = None            # свет есть: сколько будет заряда к отключению по графику
    charge_margin: int | None = None      # свет есть: хватит ли этого заряда на всё отключение (+ запас, − нехватка), мин


def watts(raw: int | None) -> int | None:
    return None if raw is None else int(round(raw * 0.1))


def reading_from(regs: dict[int, int], updated_at: float, status: str = "") -> Reading:
    if not regs or time.time() - updated_at > STALE_SEC:
        return Reading(status=status or "нет связи")
    inp, out = watts(regs.get(REG_INPUT_TOTAL)), watts(regs.get(REG_OUTPUT_TOTAL))
    charging = (inp or 0) > (out or 0)
    minutes = regs.get(REG_CHARGE_MIN if charging else REG_DISCHARGE_MIN)
    solar = (watts(regs.get(53)) or 0) + (watts(regs.get(58)) or 0)
    ac_in = (inp or 0) - solar
    # Свет: из розетки идёт больше 5 Вт. Если не идёт ничего и станция при этом ничего не отдаёт
    # (полная, без нагрузки) — отличить «света нет» от «нечего брать» нельзя, поэтому «неизвестно».
    if inp is None:
        grid = None
    elif ac_in > 5:
        grid = True
    else:
        grid = False if (out or 0) > 5 else None
    return Reading(soc=regs.get(REG_SOC), input_w=inp, output_w=out,
                   minutes=minutes or None, charging=charging, online=True, status=status,
                   grid=grid, solar_w=solar)


def fmt_minutes(m: int | None) -> str:
    if not m:
        return "—"
    h, mm = divmod(int(m), 60)
    return f"{h} ч {mm:02d} м" if h else f"{mm} м"


def until_text(minutes: int | None, now: dt.datetime | None = None) -> str:
    """«до 23:40» — до какого времени хватит; дальше 20 часов — просто «32 ч»."""
    if not minutes:
        return "—"
    if minutes >= 20 * 60:
        return f"{minutes // 60} ч"
    return "до " + ((now or dt.datetime.now()) + dt.timedelta(minutes=int(minutes))).strftime("%H:%M")


def clock_text(when: dt.datetime, now: dt.datetime | None = None) -> str:
    """«18:30», а для другого дня — «завтра 08:00»."""
    now = now or dt.datetime.now()
    days = (when.date() - now.date()).days
    return ("" if days <= 0 else "завтра " if days == 1 else when.strftime("%d.%m ")) + when.strftime("%H:%M")


def details(regs: dict[int, int], r: Reading, updated_at: float) -> list[tuple[str, str]]:
    """Строки подсказки при наведении: (что, значение). Единицы — по живым данным 03.12.2026."""
    if not r.online:
        return [("Связь", r.status or "нет связи")]
    g = regs.get

    def w(reg):
        v = watts(g(reg))
        return "—" if v is None else f"{v} W"

    def t(reg):
        v = g(reg)
        return "—" if v is None else f"{v / 10:.0f} °C"

    out = []
    if r.grid:
        v, hz = g(380), g(381)
        net = f"есть, {v / 100:.0f} В {hz} Гц" if v and hz else "есть"
    else:
        net = "нет — работает батарея" if r.grid is False else "—"
    out.append(("Свет", net))
    try:
        from .events import active_faults
        faults = active_faults(regs)
    except Exception:  # noqa: BLE001
        faults = []
    if faults:
        out.append(("Станция", "; ".join(faults)))
    batt = f"{r.soc} %" if r.soc is not None else "—"
    if g(83):
        batt += f" · {g(83) / 100:.1f} В"
    if g(82) is not None:
        bw = watts(g(82))
        batt += f" · {'заряд' if r.charging else 'разряд'} {bw} W"
    out.append(("Батарея", batt))
    load = f" при {r.avg_w} W" if r.avg_w else ""
    if r.grid is False:
        m = r.left_min or r.minutes
        if m:
            out.append(("Хватит", f"{until_text(m)} ({fmt_minutes(m)}{load})" if m < 20 * 60 else fmt_minutes(m) + load))
        if r.back_at:
            out.append(("По графику", f"свет дадут — {clock_text(r.back_at)}"))
        if r.margin_min is not None:
            out.append(("До включения", f"хватит, запас {fmt_minutes(r.margin_min)}" if r.margin_min > 0
                        else "хватит впритык" if r.margin_min == 0 else f"не хватит {fmt_minutes(-r.margin_min)}"))
    else:
        if r.charging and r.minutes:
            out.append(("До 100 %", fmt_minutes(r.minutes)))
        if r.left_min:
            out.append(("Запас", f"{fmt_minutes(r.left_min)}{load}"))
        if r.next_off:
            out.append(("По графику", f"отключение — {clock_text(r.next_off)}"
                        + (f"–{r.off_end:%H:%M}" if r.off_end else "")))
        if r.off_soc is not None and r.charge_margin is not None:
            tail = (f"хватит, запас {fmt_minutes(r.charge_margin)}" if r.charge_margin > 0
                    else "хватит впритык" if r.charge_margin == 0 else f"не хватит {fmt_minutes(-r.charge_margin)}")
            out.append(("К отключению", f"{r.off_soc} % — {tail}"))
    usb = sum(watts(g(k)) or 0 for k in range(99, 105))
    out.append(("Выход", f"AC {w(42)} · DC {w(106)} · USB {usb} W"))
    if (watts(g(53)) or 0) > 0:
        out.append(("Солнце", w(53)))
    lo, hi = g(87), g(86)
    cells = f" (ячейки {lo / 10:.0f}–{hi / 10:.0f})" if lo is not None and hi is not None else ""
    out.append(("Температура", f"батарея {t(81)}{cells} · инвертор {t(33)}"))
    mv = [g(k) for k in range(64, 80) if g(k)]
    if mv:
        out.append(("Ячейки", f"{min(mv) / 1000:.3f}–{max(mv) / 1000:.3f} В, разброс {max(mv) - min(mv)} мВ"))
    ago = int(time.time() - updated_at)
    out.append(("Обновлено", f"{ago} с назад" if ago < 120 else f"{ago // 60} мин назад"))
    return out


# ---- рисование -------------------------------------------------------------

BG = (28, 28, 28)            # тёмная панель задач Windows 11 без прозрачности


@dataclass(frozen=True)
class Palette:
    bg: tuple
    value: tuple             # значения
    muted: tuple             # нет связи
    green: tuple             # заряд / время
    amber: tuple             # вход / выход
    grid_on: tuple           # черта: свет есть
    grid_off: tuple          # черта: на батарее
    grid_none: tuple         # черта: нет данных


def _mix(a: tuple, b: tuple, t: float) -> tuple:
    return tuple(round(x + (y - x) * t) for x, y in zip(a, b))


def palette_for(bg: tuple = BG) -> Palette:
    """Цвета текста под цвет панели задач: светлые на тёмной, тёмные на светлой."""
    lum = 0.299 * bg[0] + 0.587 * bg[1] + 0.114 * bg[2]
    if lum < 140:
        value = (236, 236, 236)
        return Palette(bg, value, _mix(bg, value, 0.45), (94, 214, 130), (255, 184, 77),
                       (70, 170, 100), (230, 150, 60), _mix(bg, value, 0.25))
    value = (26, 26, 26)
    return Palette(bg, value, _mix(bg, value, 0.5), (20, 125, 60), (170, 95, 0),
                   (30, 150, 75), (215, 125, 20), _mix(bg, value, 0.3))


def cells(r: Reading, p: Palette) -> list[tuple[str, tuple, str]]:
    """Четыре ячейки: (подпись, цвет подписи, значение) — строки сверху вниз, слева направо."""
    if not r.online:
        dash = "—"
        return [("Заряд", p.muted, dash), ("Вход", p.muted, dash),
                ("Время", p.muted, dash), ("Выход", p.muted, dash)]
    soc = "—" if r.soc is None else f"{r.soc}%"
    inp = "—" if r.input_w is None else f"{r.input_w} W"
    out = "—" if r.output_w is None else f"{r.output_w} W"
    def span(m):                                 # сотни часов — без минут, чтобы влезло
        return f"{m // 60} ч" if m and m >= 100 * 60 else fmt_minutes(m)

    if r.grid is False:                          # на батарее: до какого времени хватит
        label, left, color = "Хватит", until_text(r.left_min or r.minutes), p.amber
    elif r.charging and r.minutes:
        label, left, color = "До 100%", span(r.minutes), p.green
    elif r.next_off:                             # свет есть, по графику отключат во столько-то
        label, left, color = "Свет до", r.next_off.strftime("%H:%M"), p.green
    elif r.left_min:                             # свет есть: на сколько хватит, если пропадёт сейчас
        label, left, color = "Запас", span(r.left_min), p.green
    else:
        label, left, color = "Время", span(r.minutes), p.green
    return [("Заряд", p.green, soc), ("Вход", p.amber, inp), (label, color, left), ("Выход", p.amber, out)]


# ширины колонок считаем по самым длинным возможным текстам, чтобы полоска не прыгала
COL_SAMPLES = [
    ["Заряд", "Время", "До 100%", "Хватит", "Свет до", "Запас"],
    ["100%", "99 ч 59 м", "до 23:59"],
    ["Вход", "Выход"],
    ["3000 W"],
]


# Шрифты как у Argus Monitor: GDI, сглаживание в оттенках серого, 23 px при 150 %.
# «Segoe UI Variable» есть только в Windows 11; в Windows 10 берём обычный Segoe UI.
_HAS_VARIABLE = os.path.exists(os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "Fonts", "SegUIVar.ttf"))
LABEL_FACE = "Segoe UI Variable Text" if _HAS_VARIABLE else "Segoe UI"
VALUE_FACE = "Segoe UI Variable Small" if _HAS_VARIABLE else "Segoe UI"
BASELINES = (28 / 72, 59 / 72)   # базовые линии строк Argus на панели высотой 72 px


def render(r: Reading, height: int = 48, scale: float = 1.0, bg=BG,
           label_face: str = LABEL_FACE, value_face: str = VALUE_FACE,
           weight: int = 400) -> Image.Image:
    """height — высота панели задач в настоящих пикселях, scale — масштаб экрана (1.5 при 150 %)."""
    from .gdi_text import ANTIALIASED_QUALITY as AA, Canvas

    p = palette_for(tuple(bg))
    px = round(23 / 1.5 * scale)
    gap_lv, gap_col, pad = round(10 * scale), round(18 * scale), round(6 * scale)
    c = Canvas(2000, height, p.bg)
    try:
        def use(face):
            c.font(px, weight, face=face, quality=AA)

        widths = []
        for i, col in enumerate(COL_SAMPLES):
            use(label_face if i % 2 == 0 else value_face)
            widths.append(max(c.width(s) for s in col))
        cw = widths
        dot = max(2, round(2 * scale))  # индикатор сети: тонкая полоска-разделитель перед Argus
        width = pad + cw[0] + gap_lv + cw[1] + gap_col + cw[2] + gap_lv + cw[3] + gap_lv + dot + pad
        x_label1 = pad
        x_value1_right = pad + cw[0] + gap_lv + cw[1]
        x_label2 = x_value1_right + gap_col
        x_value2_right = x_label2 + cw[2] + gap_lv + cw[3]
        value_color = p.value if r.online else p.muted
        cl = cells(r, p)
        for row in range(2):
            y = round(height * BASELINES[row])
            (l1, c1, v1), (l2, c2, v2) = cl[row * 2], cl[row * 2 + 1]
            use(label_face)
            c.text(x_label1, y, l1, c1)
            c.text(x_label2, y, l2, c2)
            use(value_face)
            c.text(x_value1_right, y, v1, value_color, right=True)
            c.text(x_value2_right, y, v2, value_color, right=True)
        img = c.image().crop((0, 0, width, height))
        # зелёная полоска — свет есть, янтарная — станция на батарее, серая — нет данных
        col = p.grid_on if r.grid else p.grid_off if r.grid is False else p.grid_none
        from PIL import ImageDraw
        x0 = x_value2_right + gap_lv
        bar_h = round(height * 0.6)
        y0 = (height - bar_h) // 2
        ImageDraw.Draw(img).rounded_rectangle((x0, y0, x0 + dot - 1, y0 + bar_h - 1),
                                              radius=dot // 2, fill=col)
        return img
    finally:
        c.close()
