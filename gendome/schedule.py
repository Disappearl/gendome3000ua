"""График отключений по группам: разбор картинки-таблицы и хранение по дням.

Картинка — таблица 12 групп × 24 часа. Пустая клетка — свет есть, тёмный якорь — света нет весь час,
якорь с жёлтой частью — света нет полчаса. Таблицу ищем по линиям сетки, клетки различаем по доле
тёмных и жёлтых точек (только Pillow). Дату из заголовка читает распознавание текста Windows,
если оно есть; нет — дата None, и её спросят у пользователя.
"""
from __future__ import annotations

import datetime as dt
import difflib
import io
import json
import logging
import re
import threading
import time
from pathlib import Path

from . import events

log = logging.getLogger(__name__)

GROUPS = ["1.1", "1.2", "2.1", "2.2", "3.1", "3.2", "4.1", "4.2", "5.1", "5.2", "6.1", "6.2"]
FILE: Path | None = None          # для проверок: другой файл вместо data/schedule.json
DAY = 1440

NOT_TABLE = "На картинке не найден график: нужна таблица на 12 групп и 24 часа"
BAD_IMAGE = "Не удалось открыть картинку с графиком"

# --- разбор картинки: пороги с запасом на сжатие JPEG ---
MAX_SIDE = 2000                   # крупнее — уменьшаем, чтобы не тратить время
MIN_CELL = 10                     # клетка мельче (px) — картинка слишком маленькая
INK_L = 244                       # темнее — «не белое» (линии сетки ~190, после сжатия светлее)
DARK_L = 120                      # темнее — точка якоря
YELLOW_D = 70                     # min(R, G) − B больше — жёлтая точка
LINE_FILL = 0.85                  # линия сетки закрашивает такую долю длины
SPACING_TOL = 0.12                # разброс ширины столбцов / высоты строк
CELL_INSET = 0.12                 # отступ от линий внутрь клетки
EMPTY_MAX = 0.012                 # тёмных + жёлтых не больше — клетка пустая
ICON_MIN = 0.035                  # тёмных + жёлтых не меньше — в клетке якорь (между порогами — не разобрать)
YELLOW_MIN = 0.2                  # доля жёлтого в якоре: больше — «полчаса»
OCR_TIMEOUT = 6.0
KEEP_DAYS = 40                    # столько дней хранится прошлый график

MONTHS = {
    1: ("января", "январь", "січня", "січень"), 2: ("февраля", "февраль", "лютого", "лютий"),
    3: ("марта", "март", "березня", "березень"), 4: ("апреля", "апрель", "квітня", "квітень"),
    5: ("мая", "май", "травня", "травень"), 6: ("июня", "июнь", "червня", "червень"),
    7: ("июля", "июль", "липня", "липень"), 8: ("августа", "август", "серпня", "серпень"),
    9: ("сентября", "сентябрь", "вересня", "вересень"), 10: ("октября", "октябрь", "жовтня", "жовтень"),
    11: ("ноября", "ноябрь", "листопада", "листопад"), 12: ("декабря", "декабрь", "грудня", "грудень"),
}


# ---------------------------------------------------------------- сетка таблицы
def _profile(mask, rows: bool) -> list[float]:
    """Доля закрашенных точек маски в каждой строке (или столбце) — усреднением средствами Pillow."""
    from PIL import Image
    w, h = mask.size
    data = mask.resize((1, h) if rows else (w, 1), Image.BOX).tobytes()
    return [v / 255 for v in data]


def _lines(profile: list[float], level: float, thick: int) -> list[float]:
    """Середины тонких линий: подряд идущие строки с долей ≥ level, не толще thick."""
    out, i, n = [], 0, len(profile)
    while i < n:
        if profile[i] < level:
            i += 1
            continue
        j = i
        while j < n and profile[j] >= level:
            j += 1
        if j - i <= thick:
            total = sum(profile[i:j])
            out.append(sum((k + 0.5) * profile[k] for k in range(i, j)) / total)
        i = j
    return out


def _run(lines: list[float], count: int) -> list[float] | None:
    """Последние count + 1 линий с равным шагом (count клеток) или None."""
    for end in range(len(lines), count, -1):
        part = lines[end - count - 1:end]
        gaps = [b - a for a, b in zip(part, part[1:])]
        mid = sorted(gaps)[len(gaps) // 2]
        if mid >= MIN_CELL and all(abs(g - mid) <= max(1.5, SPACING_TOL * mid) for g in gaps):
            return part
    return None


def _grid(ink) -> tuple[list[float], list[float]]:
    """Границы 24 столбцов-часов и 12 строк-групп: (xs из 25 чисел, ys из 13 чисел)."""
    w, h = ink.size
    rough = _lines(_profile(ink, True), 0.5, max(4, h // 150))     # всё, что похоже на горизонтальную линию
    if len(rough) < 13:
        raise ValueError(NOT_TABLE)
    top, bottom = int(rough[0]), min(h, int(rough[-1]) + 1)
    if bottom - top < 13 * MIN_CELL:
        raise ValueError(NOT_TABLE)
    cols = _lines(_profile(ink.crop((0, top, w, bottom)), False), LINE_FILL, max(4, w // 150))
    xs = _run(cols, 24)
    if xs is None:
        raise ValueError(NOT_TABLE)
    left, right = int(xs[0]), min(w, int(xs[-1]) + 1)
    # строки считаем заново только по столбцам часов: линия закрашена целиком, ряд якорей — нет
    rows = _lines(_profile(ink.crop((left, 0, right, h)), True), LINE_FILL, max(4, h // 150))
    ys = _run(rows, 12)
    if ys is None:
        raise ValueError(NOT_TABLE)
    return xs, ys


# ---------------------------------------------------------------- клетки
def _center(mask) -> float | None:
    """Средняя высота закрашенных точек маски (в долях высоты) или None, если их нет."""
    prof = _profile(mask, True)
    total = sum(prof)
    if total <= 0:
        return None
    return sum((i + 0.5) * v for i, v in enumerate(prof)) / total / len(prof)


def _cells(img) -> tuple[list[list[tuple[float, float, float]]], tuple[list[float], list[float]]]:
    """Признаки клеток 12 × 24: (доля тёмных, доля жёлтых, насколько жёлтое ниже тёмного) и сама сетка."""
    from PIL import ImageChops
    r, g, b = img.split()
    grey = img.convert("L")
    ink = grey.point([255 if v < INK_L else 0 for v in range(256)])
    xs, ys = _grid(ink)
    dark = grey.point([255 if v < DARK_L else 0 for v in range(256)])
    yellow = ImageChops.subtract(ImageChops.darker(r, g), b).point([255 if v > YELLOW_D else 0 for v in range(256)])
    table = []
    for y0, y1 in zip(ys, ys[1:]):
        row = []
        for x0, x1 in zip(xs, xs[1:]):
            dx, dy = (x1 - x0) * CELL_INSET, (y1 - y0) * CELL_INSET
            box = (round(x0 + dx), round(y0 + dy), round(x1 - dx), round(y1 - dy))
            area = (box[2] - box[0]) * (box[3] - box[1])
            cd, cy = dark.crop(box), yellow.crop(box)
            nd, ny = cd.histogram()[255], cy.histogram()[255]
            shift = 0.0
            if nd and ny:
                shift = _center(cy) - _center(cd)
            row.append((nd / area, ny / area, shift))
        table.append(row)
    return table, (xs, ys)


def _classify(dark: float, yellow: float, shift: float) -> str:
    """'' — свет есть, 'full' — нет весь час, 'first' / 'second' — нет первые / вторые полчаса.

    По легенде образца: якорь, у которого жёлтый НИЗ (кольцо сверху тёмное) — «света нема первые полчаса»,
    якорь с жёлтым ВЕРХОМ (кольцо жёлтое, лапы тёмные) — «вторые полчаса». Тёмная часть идёт первой,
    как и само отключение: жёлтое ниже тёмного → первые полчаса, жёлтое выше → вторые.
    """
    total = dark + yellow
    if total <= EMPTY_MAX:
        return ""
    if total < ICON_MIN:
        raise ValueError(NOT_TABLE)
    if yellow / total < YELLOW_MIN:
        return "full"
    return "first" if shift > 0 else "second"


def _merge(iv: list[list[int]]) -> list[list[int]]:
    out: list[list[int]] = []
    for a, b in sorted([int(a), int(b)] for a, b in iv):
        a, b = max(0, a), min(DAY, b)
        if b <= a:
            continue
        if out and a <= out[-1][1]:
            out[-1][1] = max(out[-1][1], b)
        else:
            out.append([a, b])
    return out


def _open(data: bytes):
    from PIL import Image
    try:
        img = Image.open(io.BytesIO(data))
        img.load()
        if img.mode in ("RGBA", "LA", "P"):        # прозрачный фон считаем белым
            rgba = img.convert("RGBA")
            img = Image.new("RGB", rgba.size, "white")
            img.paste(rgba, mask=rgba.getchannel("A"))
        else:
            img = img.convert("RGB")
    except Exception as e:  # noqa: BLE001 — Pillow бросает что угодно на битых файлах
        raise ValueError(BAD_IMAGE) from e
    if max(img.size) > MAX_SIDE:
        k = MAX_SIDE / max(img.size)
        img = img.resize((max(1, round(img.width * k)), max(1, round(img.height * k))), Image.LANCZOS)
    return img


def parse_image(data: bytes) -> dict:
    """Картинка графика (webp/png/jpeg) → {"groups": {"1.1": [[начало, конец], …], …}, "date", "updated"}.

    Время — минуты от полуночи, соседние отрезки склеены. date — "ГГГГ-ММ-ДД" или None, updated —
    "ГГГГ-ММ-ДД ЧЧ:ММ" или None (если текст прочитать не удалось). ValueError — картинка не график.
    """
    img = _open(data)
    table, (xs, ys) = _cells(img)
    groups = {}
    for name, row in zip(GROUPS, table):
        iv = []
        for hour, cell in enumerate(row):
            kind = _classify(*cell)
            if kind == "full":
                iv.append([hour * 60, hour * 60 + 60])
            elif kind == "first":
                iv.append([hour * 60, hour * 60 + 30])
            elif kind == "second":
                iv.append([hour * 60 + 30, hour * 60 + 60])
        groups[name] = _merge(iv)
    date = updated = None
    try:
        date, updated = _read_dates(img, xs, ys)
    except Exception as e:  # noqa: BLE001 — дата необязательна, её можно спросить
        log.warning("schedule date: %s", e)
    return {"groups": groups, "date": date, "updated": updated}


# ---------------------------------------------------------------- дата: распознавание текста Windows
def _ocr_engine():
    from winrt.windows.globalization import Language
    from winrt.windows.media.ocr import OcrEngine
    have = {x.language_tag.lower(): x for x in OcrEngine.available_recognizer_languages}
    for want in ("ru", "uk"):                      # кириллица нужна для названия месяца
        for tag, lang in have.items():
            if tag == want or tag.startswith(want + "-"):
                eng = OcrEngine.try_create_from_language(lang)
                if eng:
                    return eng
    # другой язык прочитает хотя бы цифры: день, год и «Обновлено ДД.ММ.ГГГГ»
    return OcrEngine.try_create_from_user_profile_languages() or next(
        (e for e in (OcrEngine.try_create_from_language(x) for x in have.values()) if e), None)


def _ocr_now(images: list) -> list[str]:
    from winrt.windows.graphics.imaging import BitmapPixelFormat, SoftwareBitmap
    from winrt.windows.storage.streams import DataWriter
    eng = _ocr_engine()
    if eng is None:
        return ["" for _ in images]
    out = []
    for im in images:
        im = im.convert("L")
        w = DataWriter()
        w.write_bytes(im.tobytes())
        bmp = SoftwareBitmap.create_copy_from_buffer(w.detach_buffer(), BitmapPixelFormat.GRAY8, im.width, im.height)
        res = eng.recognize_async(bmp).get()       # ждём без asyncio: цикл событий не нужен
        out.append("\n".join(line.text for line in res.lines))
    return out


def _ocr(images: list) -> list[str] | None:
    """Текст с картинок или None, если распознавания нет.

    Работает в своём коротком потоке: не зависит от того, есть ли у вызывающего потока цикл asyncio
    и в каком режиме COM он живёт (поток окна Tk — STA, там ждать операцию WinRT нельзя).
    """
    box: dict = {}

    def work() -> None:
        try:
            box["out"] = _ocr_now(images)
        except Exception as e:  # noqa: BLE001 — нет пакетов winrt, нет языка, сбой системы
            box["err"] = e

    t = threading.Thread(target=work, name="schedule-ocr", daemon=True)
    t.start()
    t.join(OCR_TIMEOUT)
    if "out" not in box:
        log.info("schedule ocr unavailable: %s", box.get("err", "timeout"))
        return None
    return box["out"]


def _month(word: str) -> int | None:
    word = word.lower().strip(".,")
    names = {n: m for m, group in MONTHS.items() for n in group}
    if word in names:
        return names[word]
    near = difflib.get_close_matches(word, list(names), n=1, cutoff=0.7)   # «декабpя», «дека6ря»
    return names[near[0]] if near else None


def _parse_updated(text: str) -> dt.datetime | None:
    for m in re.finditer(r"(\d{1,2})\s*[.,/]\s*(\d{1,2})\s*[.,/]\s*(20\d{2})\D{1,4}(\d{1,2})\s*[:.]\s*(\d{2})", text):
        d, mo, y, h, mi = map(int, m.groups())
        try:
            return dt.datetime(y, mo, d, h, mi)
        except ValueError:
            continue
    return None


def _parse_title(text: str, updated: dt.datetime | None) -> dt.date | None:
    text = text.replace("\n", " ")
    for m in re.finditer(r"(?<!\d)(\d{1,2})\s+(\S{3,}?)\.?\s+(20\d{2})(?!\d)", text):   # 4 декабря 2026
        month = _month(m.group(2))
        if month:
            try:
                return dt.date(int(m.group(3)), month, int(m.group(1)))
            except ValueError:
                pass
    for m in re.finditer(r"(?<!\d)(\d{1,2})\s*[./]\s*(\d{1,2})\s*[./]\s*(20\d{2})(?!\d)", text):   # 04.12.2026
        try:
            return dt.date(int(m.group(3)), int(m.group(2)), int(m.group(1)))
        except ValueError:
            pass
    if updated is None:
        return None
    # месяц не прочитался: берём первый день с таким числом, начиная с даты «Обновлено» (в пределах 3 дней)
    for m in re.finditer(r"(?<!\d)(\d{1,2})\s+\S+\s+(20\d{2})(?!\d)", text):
        for add in range(4):
            day = updated.date() + dt.timedelta(days=add)
            if day.day == int(m.group(1)) and day.year == int(m.group(2)):
                return day
    return None


def _read_dates(img, xs: list[float], ys: list[float]) -> tuple[str | None, str | None]:
    """Дата графика из заголовка над таблицей и отметка «Обновлено» под ней."""
    from PIL import Image
    w, h = img.size
    cell = ys[1] - ys[0]
    head = int(ys[0] - cell * 1.2)                 # над строками групп ещё шапка с часами; берём с запасом
    foot = int(ys[-1] + 2)
    parts = []
    for box in ((0, 0, w, max(0, head)), (0, foot, w, h)):
        if box[3] - box[1] < 8:
            parts.append(None)
            continue
        part = img.crop(box)
        k = 2 if cell < 60 else 1                  # мелкий текст (картинка из Telegram) читается лучше увеличенным
        if k > 1:
            part = part.resize((part.width * k, part.height * k), Image.LANCZOS)
        parts.append(part)
    real = [p for p in parts if p is not None]
    if not real:
        return None, None
    texts = _ocr(real)
    if texts is None:
        return None, None
    it = iter(texts)
    title, bottom = ((next(it) if p is not None else "") for p in parts)
    updated = _parse_updated(bottom) or _parse_updated(title)
    date = _parse_title(title, updated)
    return (date.isoformat() if date else None,
            updated.strftime("%Y-%m-%d %H:%M") if updated else None)


# ---------------------------------------------------------------- хранение по дням
def path() -> Path:
    return FILE or events.DATA / "schedule.json"


def load() -> dict:
    """{"days": {"ГГГГ-ММ-ДД": {"groups", "updated", "source", "saved"}}}; при любой беде — пустой."""
    try:
        raw = json.loads(path().read_text(encoding="utf-8"))
        days = raw["days"]
        if isinstance(days, dict):
            return {"days": {k: v for k, v in days.items() if isinstance(v, dict)}}
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return {"days": {}}


def save_day(date: str, groups: dict, updated: str | None, source: str) -> None:
    """Сохранить график на день (заменяет прежний на эту дату); дни старше KEEP_DAYS убираются (прошлые нужны для сверки с фактом)."""
    day = dt.date.fromisoformat(date).isoformat()  # ValueError — если дата не дата
    data = load()
    keep = (dt.date.today() - dt.timedelta(days=KEEP_DAYS)).isoformat()
    days = {k: v for k, v in data["days"].items() if k >= keep}
    days[day] = {"groups": {g: _merge(groups.get(g) or []) for g in GROUPS},
                 "updated": updated, "source": source, "saved": int(time.time())}
    events.write_atomic(path(), json.dumps({"days": dict(sorted(days.items()))}, ensure_ascii=False, indent=1))


_shift_cache: tuple[float, int] = (-1.0, 0)


def shift_minutes() -> int:
    """На сколько минут часы ПК впереди Украины (настройка sched_shift, часы). Перечитывается при смене настроек."""
    global _shift_cache
    try:
        mtime = events.SETTINGS.stat().st_mtime
    except OSError:
        return 0
    if mtime != _shift_cache[0]:
        s = events.Settings.try_load()
        if s is None:
            return _shift_cache[1]
        try:
            hours = max(-12, min(12, int(s.sched_shift)))
        except (TypeError, ValueError):
            hours = 0
        _shift_cache = (mtime, hours * 60)
    return _shift_cache[1]


def _raw(group: str, day: dt.date, data: dict) -> list[list[int]] | None:
    try:
        return _merge(data["days"][day.isoformat()]["groups"][group])
    except (KeyError, TypeError, ValueError):
        return None


def intervals(group: str, day: dt.date, data: dict | None = None, shift: int | None = None) -> list[list[int]] | None:
    """Отключения группы в этот день по часам ПК (минуты от полуночи); None — графика на день нет.

    В файле график по времени Украины; shift (минуты, по умолчанию из настроек) переносит его на часы ПК,
    хвост через полночь переезжает в соседний день.
    """
    data = load() if data is None else data
    shift = shift_minutes() if shift is None else shift
    own = _raw(group, day, data)
    if not shift or own is None:
        return own
    out = []
    for d_off in (-1, 0, 1):                       # соседние дни (по Украине), чьи часы попадают в этот день ПК
        src = own if d_off == 0 else _raw(group, day + dt.timedelta(days=d_off), data)
        for a, b in src or []:
            a, b = a + shift + d_off * DAY, b + shift + d_off * DAY
            a, b = max(a, 0), min(b, DAY)
            if a < b:
                out.append([a, b])
    return _merge(out)


def _at(day: dt.date, minute: int) -> dt.datetime:
    return dt.datetime.combine(day, dt.time()) + dt.timedelta(minutes=minute)


def next_off(group: str, now: dt.datetime, data: dict | None = None) -> dt.datetime | None:
    """Начало ближайшего отключения не раньше now (по графику на сегодня и завтра); None — нет или неизвестно.

    Отрезок завтра с 00:00 — продолжение сегодняшнего до 24:00, новым отключением не считается.
    """
    data = load() if data is None else data
    today, tomorrow = now.date(), now.date() + dt.timedelta(days=1)
    iv = intervals(group, today, data)
    for a, _ in iv or []:
        if _at(today, a) >= now:
            return _at(today, a)
    joined = bool(iv) and iv[-1][1] == DAY
    for a, _ in intervals(group, tomorrow, data) or []:
        if a == 0 and joined:
            continue
        return _at(tomorrow, a)
    return None


def current_off(group: str, now: dt.datetime, data: dict | None = None) -> tuple[dt.datetime, dt.datetime] | None:
    """Отключение по графику, идущее в момент now: (начало, конец). Через полночь отрезки склеиваются."""
    data = load() if data is None else data
    today = now.date()
    for a, b in intervals(group, today, data) or []:
        start, end = _at(today, a), _at(today, b)
        if not start <= now < end:
            continue
        if a == 0:                                 # началось ещё вчера
            prev = intervals(group, today - dt.timedelta(days=1), data)
            if prev and prev[-1][1] == DAY:
                start = _at(today - dt.timedelta(days=1), prev[-1][0])
        if b == DAY:                               # продолжается завтра
            nxt = intervals(group, today + dt.timedelta(days=1), data)
            if nxt and nxt[0][0] == 0:
                end = _at(today + dt.timedelta(days=1), nxt[0][1])
        return start, end
    return None


def fmt_intervals(iv: list[list[int]]) -> str:
    """«08:00–12:00, 18:30–22:30»; пусто — «без отключений»."""
    if not iv:
        return "без отключений"
    return ", ".join(f"{a // 60:02d}:{a % 60:02d}–{b // 60:02d}:{b % 60:02d}" for a, b in iv)
