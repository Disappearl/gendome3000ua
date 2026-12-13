"""Настройки, журнал отключений, потребление по часам, история за месяц и события для уведомлений.

Журнал отключений и потребление лежат в «Документы\\Станция Gendome» (CSV для Excel: «;», UTF-8 с BOM),
служебное (настройки, минутная история, состояние) — в data/ проекта.
"""
from __future__ import annotations

import csv
import ctypes
import json
import logging
import os
import time
import uuid
from collections import deque
from dataclasses import asdict, dataclass, fields
from pathlib import Path

from .view import Reading

log = logging.getLogger(__name__)

DATA = Path(__file__).resolve().parent.parent / "data"
SETTINGS = DATA / "settings.json"
STATE = DATA / "state.json"
HISTORY = DATA / "history.csv"
HISTORY_KEEP = 31 * 86400         # минутные точки за месяц
HISTORY_STEP = 60
CONFIRM_SEC = 15                  # смена «свет есть/нет» — если держится 15 с (станция шлёт круг за ~10 с)
MAX_GAP = 90                      # дольше без посылок — энергию за пропуск не считаем
GAP_SHARE = 0.02                  # пропусков меньше 2 % отключения — на замер ёмкости почти не влияют
OBS_GAP = 180                     # дольше без посылок — «не наблюдали» (сон, гибернация, полоска не работала)
HOLE_MIN = 20 * 60                # ПК не видел станцию дольше — что было в это время, берём из графика
NOTE_BY_SCHEDULE = "ПК не видел станцию — время по графику"
QUEUE_MAX = 2000                  # строк журнала, ждущих записи (файл открыт в Excel)
AVG_SEC = 900                     # средняя нагрузка для прогноза — за последние 15 минут
RATED_W = 3000                    # номинал выхода Home 3000
WH_PER_PCT = 21.5                 # Вт·ч на выходе за 1 % заряда, пока нет своих замеров (по оценке самой станции)
INVERTER_HOT = 75                 # °C
CELL_SPREAD_MV = 120
DT_FMT = "%d.%m.%Y %H:%M:%S"
HOUR_FMT = "%d.%m.%Y %H:00"

OUT_HEAD = ["Начало", "Конец", "Длительность, мин", "Заряд в начале, %", "Заряд в конце, %",
            "Потрачено, %", "От батареи, кВт·ч", "Примечание"]
USE_HEAD = ["Час", "Потреблено, Вт·ч", "Из сети, Вт·ч", "От батареи, Вт·ч", "Пик, Вт"]


def documents() -> Path:
    """Папка «Документы» (в том числе перенесённая в OneDrive)."""
    try:
        fid = uuid.UUID("{FDD39AD0-238E-46AF-ADB4-6C85480369C7}")
        guid = (ctypes.c_byte * 16).from_buffer_copy(fid.bytes_le)
        p = ctypes.c_wchar_p()
        if ctypes.windll.shell32.SHGetKnownFolderPath(ctypes.byref(guid), 0, None, ctypes.byref(p)) == 0:
            path = Path(p.value)
            ctypes.windll.ole32.CoTaskMemFree(p)
            return path
    except Exception:  # noqa: BLE001
        pass
    return Path.home() / "Documents"


LOCAL = documents() / "Станция Gendome"
OUTAGES = LOCAL / "отключения.csv"
USAGE = LOCAL / "потребление.csv"


def set_local(folder: Path) -> None:
    """Для проверок: писать журналы в другую папку."""
    global LOCAL, OUTAGES, USAGE
    LOCAL, OUTAGES, USAGE = folder, folder / "отключения.csv", folder / "потребление.csv"


def write_atomic(path: Path, text: str) -> None:
    """Запись через временный файл: другой процесс (окно станции) никогда не прочитает половину файла."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    for i in range(5):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:       # файл в этот миг читают
            time.sleep(0.02 * (i + 1))
    os.replace(tmp, path)


@dataclass
class Settings:
    notify: bool = True           # всплывающие уведомления о свете
    sound: bool = True            # тихий звук вместе с уведомлением
    low_warn: int = 20            # предупредить, когда на батарее осталось ≤ N %
    hibernate: bool = True        # гибернация ПК при разряде
    hibernate_at: int = 10        # … при ≤ N % без света
    hibernate_delay: int = 60     # секунд на «Отмена»
    tg: bool = False              # дублировать в Telegram
    tg_token: str = ""
    tg_chat: str = ""
    offset_x: int = 0             # сдвиг полоски влево, px при 100 % (если закрывает значки)
    alerts: bool = True           # тревоги самой станции: перегруз, перегрев, ячейки, неисправности
    alert_load: int = 90          # перегруз: выход ≥ N % от номинала
    alert_temp: int = 45          # перегрев батареи, °C
    alert_volt_low: int = 200     # напряжение в сети ниже N В держится VOLT_HOLD — предупредить (0 — не следить)
    alert_volt_high: int = 250    # выше N В (0 — не следить)
    tg_commands: bool = True      # бот отвечает на /status и принимает картинку графика
    tg_daily: bool = True         # сводка за день в Telegram
    tg_daily_hour: int = 21       # … в этот час
    tariff: float = 4.32          # грн за кВт·ч
    group: str = ""               # группа отключений по графику, например «2.1»
    sched_warn: int = 30          # предупредить за N минут до отключения по графику (0 — не надо)
    act_power_saver: bool = False  # без света: режим «максимальная экономия» Windows
    act_brightness: int = 0       # без света: яркость монитора, % (0 — не менять)
    act_close: str = ""           # без света: какие программы вежливо закрыть (имена через запятую)
    act_cmd_off: str = ""         # своя команда, когда свет пропал
    act_cmd_on: str = ""          # своя команда, когда свет дали
    sched_source: str = ""        # откуда брать график сам: "" — не брать, иначе ключ из dtek.SOURCES
    tg_quiet: bool = False        # тихие часы в Telegram: ночью обычные сообщения приходят без звука
    tg_quiet_from: int = 23
    tg_quiet_to: int = 7
    tg_monthly: bool = True       # отчёт за месяц в Telegram первого числа
    tg_weekly: bool = True        # итоги недели в Telegram в понедельник
    sched_shift: int = 0          # часы на ПК минус время Украины: график хранится по Украине, показывается по ПК
    tg_sched_card: bool = True    # график изменился — прислать в Telegram картинку-таблицу
    ble_off: bool = False         # ПК отключён от станции вручную — чтобы к ней мог подключиться телефон
    sched_groups: str = ""        # ещё группы для картинки графика, через запятую («4.1, 3.2»)

    @classmethod
    def try_load(cls) -> "Settings | None":
        """Настройки из файла; None — файл есть, но прочитать его не вышло (занят, испорчен)."""
        if not SETTINGS.exists():
            return cls()
        raw = None
        for _ in range(3):
            try:
                raw = json.loads(SETTINGS.read_text(encoding="utf-8"))
                break
            except (OSError, ValueError):
                time.sleep(0.05)
        if not isinstance(raw, dict):
            return None
        s = cls()
        for f in fields(cls):
            if f.name not in raw:
                continue
            try:                      # файл могли править руками — приводим к нужному типу
                setattr(s, f.name, coerce(f.default, raw[f.name]))
            except (TypeError, ValueError):
                pass
        return s

    @classmethod
    def load(cls, fallback: "Settings | None" = None) -> "Settings":
        """fallback — что вернуть, если файл сейчас не читается (иначе настройки по умолчанию)."""
        return cls.try_load() or fallback or cls()

    def save(self) -> None:
        write_atomic(SETTINGS, json.dumps(asdict(self), ensure_ascii=False, indent=1))


@dataclass
class Event:
    kind: str                     # grid_off | grid_on | low | hibernate | alert
    soc: int | None
    minutes: int | None = None    # примерное время работы (для grid_off/low)
    duration: float = 0.0         # длительность отключения, с (для grid_on)
    used: int | None = None       # сколько процентов ушло за отключение
    unseen: bool = False          # конец отключения не наблюдали (ПК спал) — время примерное
    title: str = ""               # для alert: заголовок и текст готовые
    text: str = ""


def fmt_duration(sec: float) -> str:
    m = int(sec // 60)
    h, m = divmod(m, 60)
    if h:
        return f"{h} ч {m:02d} м"
    return f"{m} м" if m else f"{int(sec)} с"


# ---------------------------------------------------------------- CSV в «Документах»
def _append_csv(path: Path, head: list[str], row: list) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    new = not path.exists() or path.stat().st_size == 0
    with open(path, "a", encoding="utf-8-sig" if new else "utf-8", newline="") as f:
        w = csv.writer(f, delimiter=";")
        if new:
            w.writerow(head)
        w.writerow(row)


def _read_csv(path: Path) -> list[list[str]]:
    try:
        with open(path, encoding="utf-8-sig", errors="replace", newline="") as f:
            rows = list(csv.reader(f, delimiter=";"))
    except (OSError, csv.Error):
        return []
    return rows[1:] if rows else []


def _ts(s: str, fmt: str = DT_FMT) -> float | None:
    try:
        return time.mktime(time.strptime(s.strip(), fmt))
    except (ValueError, AttributeError, OverflowError):
        return None


def _num(s: str) -> float | None:
    try:
        return float(s.replace(",", ".").replace(" ", "").strip())
    except (ValueError, AttributeError):
        return None


def _read_state() -> dict:
    try:
        st = json.loads(STATE.read_text(encoding="utf-8"))
        return st if isinstance(st, dict) else {}
    except (OSError, ValueError):
        return {}


def load_outages(since: float = 0) -> list[dict]:
    """Завершённые отключения из CSV (+ идущее из состояния) — новые в конце."""
    out = []
    for r in _read_csv(OUTAGES):
        r += [""] * (len(OUT_HEAD) - len(r))
        start, end = _ts(r[0]), _ts(r[1])
        if start is None or end is None or end < since:
            continue
        soc_s, soc_e = _num(r[3]), _num(r[4])
        out.append({"start": start, "end": end,
                    "soc_start": None if soc_s is None else int(soc_s),
                    "soc_end": None if soc_e is None else int(soc_e),
                    "kwh": _num(r[6]), "note": r[7]})
    try:
        o = _read_state().get("outage")
        if o:
            out.append({"start": float(o["start"]), "end": None, "soc_start": o.get("soc_start"),
                        "soc_end": None, "kwh": round(float(o.get("wh") or 0) / 1000, 2), "note": "идёт сейчас"})
    except (KeyError, TypeError, ValueError):
        pass
    return out


def scheduled_offs(group: str, a: float, b: float) -> list[tuple[float, float]] | None:
    """Отключения по графику группы внутри [a, b] (метки времени ПК). None — графика на эти дни нет."""
    if not group:
        return None
    import datetime as _dt
    try:
        from . import schedule
    except Exception:  # noqa: BLE001
        return None
    data = schedule.load()
    out: list[tuple[float, float]] = []
    day = _dt.date.fromtimestamp(a)
    while True:
        mid = time.mktime(day.timetuple())
        if mid >= b:
            break
        iv = schedule.intervals(group, day, data)
        if iv is None:
            return None
        for s, e in iv:
            s, e = max(a, mid + s * 60), min(b, mid + e * 60)
            if e > s:
                if out and s - out[-1][1] <= 60:
                    out[-1] = (out[-1][0], e)
                else:
                    out.append((s, e))
        day += _dt.timedelta(days=1)
    return out


def split_outage(start: float, end: float, wh_total: float | None, holes: list, offs) -> list[dict]:
    """Отключение с перерывами в наблюдении → отключения по графику.

    holes — [начало, конец, энергия к началу перерыва] (перерыв может быть и до start: тогда свет пропал,
    пока ПК был выключен); offs(a, b) — отключения по графику внутри [a, b] или None (графика нет — считаем,
    что света не было весь перерыв, как раньше).
    Возвращает куски {start, end, wh, seen_start, seen_end, sched, unknown} по порядку.
    """
    parts: list[tuple[float, float, str]] = []      # (от, до, obs | sched | unk)
    wh_at = {start: 0.0, end: wh_total}
    cur = start
    for a, b, w in sorted(holes):
        if b <= start + 1:                            # перерыв до начала: свет пропал, пока не смотрели
            spans = offs(a, start)
            if spans and start - spans[-1][1] <= 60:
                parts.append((spans[-1][0], start, "sched"))
                spans = spans[:-1]
            parts.extend((s, e, "sched") for s, e in spans or [])
            continue
        a, b = max(a, start), min(b, end)
        if b <= a:
            continue
        if a > cur:
            parts.append((cur, a, "obs"))
        wh_at[a] = wh_at[b] = w
        spans = offs(a, b)
        if spans is None:
            parts.append((a, b, "unk"))
        else:
            parts.extend((s, e, "sched") for s, e in spans)
        cur = max(cur, b)
    if end > cur:
        parts.append((cur, end, "obs"))
    parts.sort()
    pieces: list[dict] = []
    for s, e, kind in parts:
        if pieces and s - pieces[-1]["end"] <= 60:
            p = pieces[-1]
            p["end"] = max(p["end"], e)
        else:
            p = {"start": s, "end": e, "wh": None, "sched": False, "unknown": False}
            pieces.append(p)
        if kind == "obs":
            x, y = wh_at.get(s), wh_at.get(e)
            if x is not None and y is not None:
                p["wh"] = (p["wh"] or 0.0) + max(0.0, y - x)
        p["sched"] |= kind == "sched"
        p["unknown"] |= kind == "unk"
    pieces = [p for p in pieces if p["end"] - p["start"] >= 60]
    for p in pieces:
        p["seen_start"] = abs(p["start"] - start) < 1
        p["seen_end"] = abs(p["end"] - end) < 1
    return pieces


NOTE_START_UNSEEN = "начало — при запуске полоски, могло быть раньше"
NOTE_END_UNSEEN = "конец — после перерыва в наблюдении, свет могли дать раньше"


def first_data() -> float | None:
    """С какого момента есть наблюдения: первая точка истории или первый час потребления."""
    cands = []
    try:
        with open(HISTORY, encoding="utf-8") as f:
            cands.append(float(f.readline().split(",")[0]))
    except (OSError, ValueError, IndexError):
        pass
    use = load_usage(0)
    if use:
        cands.append(use[0]["t"])
    outs = load_outages(0)
    if outs:
        cands.append(outs[0]["start"])
    return min(cands) if cands else None


def capacity_points() -> list[dict]:
    """Замеры ёмкости по отключениям: сколько Вт·ч ушло на выход за 1 % заряда.

    Берём только отключения, которые видели целиком и где ушло не меньше 5 % (заряд идёт с шагом 1 %).
    """
    out = []
    for o in load_outages(0):
        if o["end"] is None or o["soc_start"] is None or o["soc_end"] is None or not o["kwh"]:
            continue
        used = o["soc_start"] - o["soc_end"]
        # начало не застали (полоска запустилась, когда света уже не было) — замеру не мешает: заряд в начале
        # и отданная энергия считаются с одной и той же минуты. Мешают перерывы и конец после перерыва.
        bad = [n for n in (o["note"] or "").split("; ") if n and n != NOTE_START_UNSEEN]
        if used < 5 or bad:
            continue
        whpp = o["kwh"] * 1000 / used
        if 8 <= whpp <= 45:                    # иначе это ошибка замера, а не батарея
            out.append({"t": o["end"], "used": used, "wh": round(o["kwh"] * 1000), "whpp": round(whpp, 2)})
    return out


WEAR_MIN_POINTS = 6                   # меньше замеров — о здоровье батареи не судим
WEAR_WARN = (80, 70, 60)              # пороги «ёмкость упала до N % от первых замеров» — по разу на каждый


def battery_health(pts: list[dict] | None = None) -> dict | None:
    """Ёмкость сейчас против первых замеров: медиана трёх последних к медиане трёх первых.

    {"pct", "first_kwh", "last_kwh", "n"}; None — замеров меньше четырёх. Медиана, а не среднее: отдельный
    замер гуляет от нагрузки (при малой нагрузке инвертор тратит заметную долю на себя) и от холода.
    """
    pts = capacity_points() if pts is None else pts
    if len(pts) < 4:
        return None

    def med(vals):
        vals = sorted(vals)
        return vals[len(vals) // 2]
    first, last = med([p["whpp"] for p in pts[:3]]), med([p["whpp"] for p in pts[-3:]])
    return {"pct": round(last / first * 100), "first_kwh": round(first / 10, 2), "last_kwh": round(last / 10, 2),
            "n": len(pts)}


def wear_level(pts: list[dict] | None = None) -> int | None:
    """Самый низкий пройденный порог износа (80/70/60) или None — по достаточному числу замеров."""
    pts = capacity_points() if pts is None else pts
    h = battery_health(pts) if len(pts) >= WEAR_MIN_POINTS else None
    if not h:
        return None
    passed = [w for w in WEAR_WARN if h["pct"] < w]
    return min(passed) if passed else None


def wh_per_pct() -> tuple[float, int]:
    """(Вт·ч на 1 % заряда, по скольким отключениям) — по последним десяти замерам; без замеров — по умолчанию."""
    pts = capacity_points()[-10:]
    if not pts:
        return WH_PER_PCT, 0
    return sum(p["wh"] for p in pts) / sum(p["used"] for p in pts), len(pts)


# Неисправности, о которых сообщает сама станция: регистр -> {номер бита с 1: что это}.
FAULTS = {
    168: {1: "порт USB-A 1", 2: "порт USB-A 2", 3: "порт USB-A 3", 4: "порт USB-A 4", 5: "порт USB-C 1",
          6: "порт USB-C 2", 7: "гнездо прикуривателя", 8: "беспроводная зарядка", 9: "выход DC",
          10: "температура вокруг станции"},
    170: {2: "износ батареи", 3: "низкое напряжение ячеек", 4: "перегрузка батареи", 5: "превышен ток батареи",
          6: "превышен ток медленной зарядки", 7: "превышен ток быстрой зарядки", 8: "перегрев батареи при разряде",
          9: "батарея слишком холодная для разряда", 10: "перегрев батареи при зарядке",
          11: "батарея слишком холодная для зарядки", 12: "большой разброс температур ячеек",
          13: "большой разброс напряжений ячеек", 14: "перенапряжение ячейки", 15: "просадка напряжения ячейки",
          16: "слишком высокое напряжение от солнечных панелей"},
    171: {1: "слишком высокое напряжение от ветрогенератора", 2: "повышенное напряжение на входе переменного тока",
          3: "пониженное напряжение на входе переменного тока", 4: "короткое замыкание на выходе AC", 5: "перегрев инвертора",
          6: "сбой связи между блоками", 7: "сбой предзаряда"},
    176: {3: "батарея близка к перегреву", 4: "нагрузка близка к пределу", 5: "ток близок к пределу"},
}


def coerce(default, v):
    """Значение настройки к типу её значения по умолчанию; bool("false") было бы True — разбираем строки сами."""
    if isinstance(default, bool):
        if isinstance(v, str):
            low = v.strip().lower()
            if low in ("1", "true", "yes", "on", "да"):
                return True
            if low in ("0", "false", "no", "off", "нет", ""):
                return False
            raise ValueError(v)
        return bool(v)
    if isinstance(default, float) and isinstance(v, str):
        v = v.replace(",", ".").strip() or 0
    return type(default)(v)


VOLT_HOLD = 180                   # сколько секунд напряжение должно держаться за порогом


FAULTS_FILE = DATA / "faults.json"
FAULTS_KEEP = 200


def active_faults(regs: dict) -> list[str]:
    """Что станция сообщает прямо сейчас (по битам регистров неполадок)."""
    out = []
    for reg, bits in FAULTS.items():
        v = regs.get(reg)
        if not v:
            continue
        for bit in bits:
            if v >> (bit - 1) & 1:
                out.append(fault_text(reg, bit, regs))
    return out


def fault_text(reg: int, bit: int, regs: dict) -> str:
    name = FAULTS[reg][bit]
    text = name[0].upper() + name[1:]
    v = regs.get(380)
    if reg == 171 and bit in (2, 3) and v:
        text += f" (в сети {v / 100:.0f} В)"
    return text


def load_faults() -> list[dict]:
    """Журнал сообщений станции: [{key, text, t, end}] — новые в конце; end None — ещё идёт."""
    try:
        data = json.loads(FAULTS_FILE.read_text(encoding="utf-8"))
        return [f for f in data if isinstance(f, dict) and "t" in f] if isinstance(data, list) else []
    except (OSError, ValueError):
        return []


def load_usage(since: float = 0) -> list[dict]:
    """Потребление по часам: {t, out, grid, batt, peak} (Вт·ч), включая текущий незавершённый час."""
    rows = []
    for r in _read_csv(USAGE):
        r += [""] * (len(USE_HEAD) - len(r))
        t = _ts(r[0], HOUR_FMT)
        if t is None or t < since:
            continue
        rows.append({"t": t, "out": _num(r[1]) or 0, "grid": _num(r[2]) or 0,
                     "batt": _num(r[3]) or 0, "peak": _num(r[4]) or 0})
    try:
        h = _read_state().get("hour")
        if h and float(h["t"]) >= since:
            rows.append({k: h.get(k, 0) for k in ("t", "out", "grid", "batt", "peak")} | {"current": True})
    except (KeyError, TypeError, ValueError):
        pass
    return rows


LOADS_NAME = "loads.csv"
LOAD_STEP = 300          # Вт: скачок выхода не меньше этого считается «что-то включили»
LOAD_WINDOW = 4          # столько посылок подряд (≈12 с) должен держаться новый уровень
LOAD_MIN_SEC = 20        # короче — не записываем (пусковые броски)


class LoadWatch:
    """Замечает крупные включения: выход вырос на LOAD_STEP и держится; когда упал обратно — пишет строку.

    data/loads.csv: начало, конец, Вт, Вт·ч. Незакрытые включения при перезапуске теряются — это не учёт, а подсказка.
    """

    def __init__(self):
        self.win: deque = deque(maxlen=LOAD_WINDOW)
        self.base: float | None = None
        self.open: list[dict] = []        # {t, w}
        self._last = 0.0

    def feed(self, now: float, w: float) -> None:
        if now - self._last > MAX_GAP:    # перерыв в данных — начинаем заново
            self.win.clear()
            self.base, self.open = None, []
        self._last = now
        self.win.append(w)
        if len(self.win) < LOAD_WINDOW:
            return
        lo, hi, mean = min(self.win), max(self.win), sum(self.win) / len(self.win)
        if self.base is None:
            if hi - lo < 100:
                self.base = mean
            return
        if lo >= self.base + LOAD_STEP:                       # включили
            self.open.append({"t": now - (LOAD_WINDOW - 1) * 3, "w": round(mean - self.base)})
            self.open = self.open[-8:]
            self.base = mean
        elif hi <= self.base - LOAD_STEP and self.open:       # выключили: закрываем самое похожее по мощности
            drop = self.base - mean
            item = min(self.open, key=lambda o: abs(o["w"] - drop))
            self.open.remove(item)
            end = now - (LOAD_WINDOW - 1) * 3
            if end - item["t"] >= LOAD_MIN_SEC:
                self._write(item["t"], end, item["w"])
            self.base = mean
        elif hi - lo < 100:                                   # спокойно — уровень плавно подстраивается
            self.base = mean
            if not self.open:
                return
            if mean < LOAD_STEP / 2:                          # всё выключено — открытых включений быть не может
                self.open = []

    @staticmethod
    def _write(start: float, end: float, w: int) -> None:
        try:
            with open(DATA / LOADS_NAME, "a", encoding="utf-8", newline="") as f:
                csv.writer(f).writerow([round(start), round(end), w, round(w * (end - start) / 3600)])
        except OSError as e:
            log.warning("loads.csv: %s", e)

    def current(self) -> list[dict]:
        return [dict(o) for o in self.open]


def load_loads(since: float = 0) -> list[dict]:
    """Крупные включения: {start, end, w, wh}."""
    out = []
    try:
        with open(DATA / LOADS_NAME, encoding="utf-8", errors="replace", newline="") as f:
            for r in csv.reader(f):
                try:
                    a, b, w, wh = float(r[0]), float(r[1]), int(float(r[2])), int(float(r[3]))
                except (ValueError, IndexError):
                    continue
                if b >= since:
                    out.append({"start": a, "end": b, "w": w, "wh": wh})
    except OSError:
        pass
    return out


def load_history(since: float) -> list[tuple[float, int | None, int | None, int | None, int | None, int | None]]:
    """Минутные точки (время, заряд, вход, выход, свет, напряжение сети В). Битые строки (обрыв питания) пропускаем."""
    rows = []
    try:
        with open(HISTORY, encoding="utf-8", errors="replace", newline="") as f:
            reader = csv.reader(f)
            while True:
                try:
                    r = next(reader)
                except StopIteration:
                    break
                except csv.Error:
                    continue
                try:
                    t = float(r[0])
                    if t < since:
                        continue
                    vals = [int(float(x)) if x not in ("", "None") else None for x in (r[1:6] + [""] * 5)[:5]]
                except (ValueError, IndexError, OverflowError):
                    continue
                rows.append((t, *vals))
    except OSError:
        pass
    return rows


def hour_start(t: float) -> float:
    lt = time.localtime(t)
    return time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, lt.tm_hour, 0, 0, 0, 0, -1))


# ---------------------------------------------------------------- слежение
class Tracker:
    """Получает показания, ведёт журналы и историю, отдаёт события для уведомлений.

    Запись на диск никогда не должна останавливать слежение: если журнал занят (открыт в Excel),
    строки ждут в очереди и дописываются позже.
    """

    def __init__(self):
        DATA.mkdir(exist_ok=True)
        try:
            LOCAL.mkdir(parents=True, exist_ok=True)
        except OSError:
            pass
        self.grid: bool | None = None     # подтверждённое состояние
        self._pending: bool | None = None  # новое состояние, ждёт подтверждения
        self._pending_t = 0.0
        self._pending_gap = False
        self._pending_soc: int | None = None
        self._last_data = 0.0
        self._seen = 0.0                  # когда пришла предыдущая посылка (переживает перезапуск)
        self._last_hist = 0.0
        self._last_save = 0.0
        self._last_trim = time.time()
        self._last_flush = 0.0
        self._now = time.time()           # время текущей посылки (в проверках — подставное)
        self._dirty = False
        self._warned = False
        self.outage: dict | None = None   # идущее отключение {start, soc_start, wh, seen_start}
        self.hour: dict | None = None     # текущий час потребления {t, out, grid, batt, peak}
        self.queue: list = []             # строки журналов, которые пока не удалось записать
        self.low_sent = False
        self.hib_done = False
        self._power: deque = deque()      # (время, выход Вт) за последние 15 минут — для прогноза
        self._pending_wh = 0.0            # энергия, ушедшая, пока «света нет» ждало подтверждения
        self._pending_from: float | None = None   # смена замечена после перерыва — с какого момента не видели
        self._gap_from: float | None = None
        self._group = ""
        self._al: dict = {}               # состояние тревог
        self._faults: list | None = None  # журнал сообщений станции (читается при первой посылке)
        self._fstate: dict = {}           # с какого момента горит бит неполадки
        self.loads = LoadWatch()          # крупные включения нагрузки
        self._load_state()
        self._migrate_old_journal()
        self._trim_history()
        self.whpp, self.whpp_n = wh_per_pct()
        self._flush()

    # --- состояние между запусками ---
    def _load_state(self) -> None:
        st = _read_state()
        try:
            o, h = st.get("outage"), st.get("hour")
            if isinstance(o, dict) and "start" in o:
                o["start"] = float(o["start"])
                self.outage = o
            if isinstance(h, dict) and "t" in h:
                self.hour = {"t": float(h["t"]), **{k: float(h.get(k) or 0) for k in ("out", "grid", "batt", "peak")}}
            q = st.get("queue")
            if isinstance(q, list):
                self.queue = [x for x in q if isinstance(x, list) and len(x) == 2][-QUEUE_MAX:]
            self._seen = float(st.get("seen") or 0)
        except (TypeError, ValueError):
            pass
        self.low_sent = bool(st.get("low_sent"))
        self.hib_done = bool(st.get("hib_done"))
        if self.outage:
            self.grid = False

    def _save_state(self) -> None:
        self._dirty = False
        try:
            write_atomic(STATE, json.dumps({"outage": self.outage, "hour": self.hour, "low_sent": self.low_sent,
                                            "hib_done": self.hib_done, "queue": self.queue, "seen": self._seen},
                                           ensure_ascii=False))
        except OSError as e:
            log.warning("state not saved: %s", e)

    def _migrate_old_journal(self) -> None:
        old = DATA / "outages.jsonl"
        if not old.exists():
            return
        try:
            for line in old.read_text(encoding="utf-8").splitlines():
                try:
                    o = json.loads(line)
                    self._write_outage(o["start"], o["end"], o.get("soc_start"), o.get("soc_end"), None,
                                       o.get("seen_start", True))
                except (ValueError, KeyError, TypeError):
                    continue
            old.replace(old.with_suffix(".jsonl.migrated"))
        except OSError as e:
            log.warning("old journal: %s", e)

    def _trim_history(self) -> None:
        self._last_trim = time.time()
        try:
            if not HISTORY.exists():
                return
            rows = load_history(time.time() - HISTORY_KEEP)
            tmp = HISTORY.with_name(HISTORY.name + ".tmp")
            with open(tmp, "w", encoding="utf-8", newline="") as f:
                csv.writer(f).writerows([round(t), *["" if v is None else v for v in vals]] for t, *vals in rows)
            os.replace(tmp, HISTORY)
        except OSError as e:               # файл занят — обрежем в другой раз
            log.warning("history trim: %s", e)

    # --- журналы ---
    def _journal(self, kind: str, row: list) -> None:
        self.queue.append([kind, row])
        del self.queue[:-QUEUE_MAX]
        self._dirty = True
        self._flush()

    def _flush(self) -> None:
        """Дописать ждущие строки в CSV. Файл открыт в Excel — оставляем в очереди до следующего раза."""
        self._last_flush = self._now
        while self.queue:
            kind, row = self.queue[0]
            try:
                if kind == "out":
                    _append_csv(OUTAGES, OUT_HEAD, row)
                else:
                    _append_csv(USAGE, USE_HEAD, row)
            except OSError as e:
                if not self._warned:
                    self._warned = True
                    log.warning("journal is busy, %d rows wait: %s", len(self.queue), e)
                return
            self.queue.pop(0)
            self._dirty = True
            if kind == "out":
                self.whpp, self.whpp_n = wh_per_pct()
        self._warned = False

    def _write_outage(self, start, end, soc_s, soc_e, wh, seen_start=True, seen_end=True, gaps=False,
                      extra: str = "") -> None:
        used = soc_s - soc_e if soc_s is not None and soc_e is not None and soc_s >= soc_e else ""
        notes = [extra] if extra else []
        if not seen_start:
            notes.append(NOTE_START_UNSEEN)
        if not seen_end:
            notes.append(NOTE_END_UNSEEN)
        elif gaps:
            notes.append("были перерывы в наблюдении")
        self._journal("out", [
            time.strftime(DT_FMT, time.localtime(start)), time.strftime(DT_FMT, time.localtime(end)),
            round((end - start) / 60), "" if soc_s is None else soc_s, "" if soc_e is None else soc_e, used,
            "" if wh is None else f"{wh / 1000:.3f}".replace(".", ","), "; ".join(notes)])

    def _close_hour(self) -> None:
        h = self.hour
        if h and (h["out"] or h["grid"]):
            self._journal("use", [time.strftime(HOUR_FMT, time.localtime(h["t"])),
                                  round(h["out"]), round(h["grid"]), round(h["batt"]), round(h["peak"])])

    def _energy(self, r: Reading, dt: float, now: float) -> None:
        hs = hour_start(now)
        if self.hour is None or self.hour["t"] != hs:
            self._close_hour()
            self.hour = {"t": hs, "out": 0.0, "grid": 0.0, "batt": 0.0, "peak": 0}
            self._dirty = True             # сразу на диск: иначе после сбоя час запишется дважды
        if dt > MAX_GAP and self.outage is not None:     # энергию за пропуск не знаем — запоминаем, сколько пропущено
            self.outage["gap_s"] = self.outage.get("gap_s", 0) + dt
        if not 0 < dt <= MAX_GAP:
            return
        out = r.output_w or 0
        ac_in = max(0, (r.input_w or 0) - (r.solar_w or 0))
        h = self.hour
        h["out"] += out * dt / 3600
        h["grid"] += ac_in * dt / 3600
        if self.grid is False:
            h["batt"] += out * dt / 3600
            if self.outage is not None:
                self.outage["wh"] = self.outage.get("wh", 0) + out * dt / 3600
        elif self._pending is False:
            self._pending_wh += out * dt / 3600
        h["peak"] = max(h["peak"], out)

    # --- прогноз ---
    def _track_power(self, r: Reading, now: float) -> None:
        if r.output_w is not None:
            self._power.append((now, r.output_w))
            try:
                self.loads.feed(now, r.output_w)
            except Exception:  # noqa: BLE001 — учёт включений не должен мешать остальному
                log.exception("loads")
        while self._power and now - self._power[0][0] > AVG_SEC:
            self._power.popleft()

    def avg_out(self) -> float | None:
        """Средний выход за последние 15 минут, Вт (взвешен по времени; пропуски не считаются)."""
        p = self._power
        if not p:
            return None
        num = den = 0.0
        for (t0, w0), (t1, _w1) in zip(p, list(p)[1:]):
            dt = t1 - t0
            if 0 < dt <= MAX_GAP:
                num += w0 * dt
                den += dt
        return num / den if den >= 30 else float(p[-1][1])

    def left_minutes(self, soc: int | None) -> int | None:
        """На сколько минут хватит заряда при средней нагрузке (по своим замерам ёмкости)."""
        avg = self.avg_out()
        if soc is None or not avg or avg < 5:
            return None
        return round(soc * self.whpp / avg * 60)

    def charge_plan(self, soc: int | None, charging: bool, to_full: int | None, minutes_to_off: float,
                    off_minutes: float) -> tuple[int, int] | None:
        """Свет есть, впереди отключение по графику: (заряд к его началу, %; запас (+) или нехватка (−) минут
        на всё отключение при нынешней средней нагрузке). None — посчитать не из чего.

        to_full — сколько минут до 100 % по словам станции (только когда она заряжается).
        """
        if soc is None or minutes_to_off < 0:
            return None
        if soc >= 100:
            at_off = 100
        elif charging and to_full:
            at_off = min(100, round(soc + (100 - soc) * minutes_to_off / to_full))
        else:
            at_off = soc
        hold = self.left_minutes(at_off)
        if hold is None:
            return None
        return at_off, round(hold - off_minutes)

    # --- тревоги самой станции ---
    def _hold(self, key: str, bad: bool, now: float, hold: float, cooldown: float) -> bool:
        """True один раз, когда условие держится hold секунд; повтор — не раньше чем через cooldown."""
        st = self._al.setdefault(key, {"since": None, "last": 0.0, "on": False})
        if not bad:
            st["since"], st["on"] = None, False
            return False
        if st["since"] is None:
            st["since"] = now
        if not st["on"] and now - st["since"] >= hold and now - st["last"] >= cooldown:
            st["on"], st["last"] = True, now
            return True
        return False

    def _fault_journal(self, regs: dict, now: float) -> None:
        """Записать, когда станция начала и перестала сообщать о неполадке (держится 15 с — не случайный бит)."""
        if self._faults is None:
            self._faults = load_faults()
        changed = False
        for reg, bits in FAULTS.items():
            v = regs.get(reg)
            if v is None:
                continue
            for bit in bits:
                key = f"{reg}_{bit}"
                on = bool(v >> (bit - 1) & 1)
                if on and self._fstate.get(key) is None:
                    self._fstate[key] = now
                elif not on:
                    self._fstate[key] = None
                since = self._fstate.get(key)
                open_ = next((f for f in reversed(self._faults) if f.get("key") == key and f.get("end") is None), None)
                if on and now - since >= 15 and open_ is None:
                    self._faults.append({"key": key, "text": fault_text(reg, bit, regs), "t": round(since), "end": None})
                    changed = True
                elif not on and open_ is not None:
                    open_["end"] = round(now)
                    changed = True
        if changed:
            del self._faults[:-FAULTS_KEEP]
            try:
                tmp = FAULTS_FILE.with_name(FAULTS_FILE.name + ".tmp")
                tmp.write_text(json.dumps(self._faults, ensure_ascii=False), encoding="utf-8")
                os.replace(tmp, FAULTS_FILE)
            except OSError as e:
                log.warning("faults journal: %s", e)

    def _on(self, key: str) -> bool:
        return bool(self._al.get(key, {}).get("on"))

    def _alerts(self, r: Reading, regs: dict, s: Settings, now: float) -> list[Event]:
        ev: list[Event] = []
        g = regs.get

        def alert(title: str, text: str) -> None:
            ev.append(Event("alert", r.soc, title=title, text=text))

        if r.output_w is not None:
            limit = RATED_W * max(10, min(100, int(s.alert_load))) / 100
            if self._hold("load", r.output_w >= limit - (150 if self._on("load") else 0), now, 10, 600):
                alert("Станция перегружена", f"Выход {r.output_w} W из {RATED_W} W — отключи что-нибудь, "
                                             "иначе станция выключит выход")
        v = g(380)
        station_says = any(g(171, 0) >> (b - 1) & 1 for b in (2, 3))   # станция сама сообщает — не дублируем
        if r.grid and v and not station_says:
            volt, lo, hi = v / 100, int(s.alert_volt_low), int(s.alert_volt_high)
            if lo and self._hold("vlow", volt < lo + (3 if self._on("vlow") else 0), now, VOLT_HOLD, 3600):
                alert("Низкое напряжение в сети", f"{volt:.0f} В уже {VOLT_HOLD // 60} мин (норма 207–253 В). "
                                                  "Холодильник и насосы в такой сети работают плохо")
            if hi and self._hold("vhigh", volt > hi - (3 if self._on("vhigh") else 0), now, VOLT_HOLD, 3600):
                alert("Высокое напряжение в сети", f"{volt:.0f} В уже {VOLT_HOLD // 60} мин (норма 207–253 В). "
                                                   "Технику без стабилизатора лучше выключить")
        temps = [v / 10 for v in (g(81), g(86)) if v is not None]
        if temps:
            t = max(temps)
            if self._hold("tbatt", t >= int(s.alert_temp) - (3 if self._on("tbatt") else 0), now, 30, 1800):
                alert("Батарея станции горячая", f"{t:.0f} °C — проверь, не закрыта ли вентиляция")
        if g(33) is not None:
            t = g(33) / 10
            if self._hold("tinv", t >= INVERTER_HOT - (5 if self._on("tinv") else 0), now, 30, 1800):
                alert("Инвертор станции горячий", f"{t:.0f} °C — сними часть нагрузки или дай станции воздуха")
        mv = [g(k) for k in range(64, 80) if g(k)]
        if len(mv) == 16 and r.soc is not None:
            spread = max(mv) - min(mv)
            if self._hold("cells", spread >= CELL_SPREAD_MV and 15 <= r.soc <= 95, now, 120, 12 * 3600):
                alert("Ячейки батареи разошлись", f"Разброс {spread} мВ ({min(mv) / 1000:.3f}–{max(mv) / 1000:.3f} В). "
                                                  "Если повторяется — это повод показать станцию сервису")
        for reg, bits in FAULTS.items():
            v = g(reg)
            if v is None:
                continue
            for bit, name in bits.items():
                if self._hold(f"f{reg}_{bit}", bool(v >> (bit - 1) & 1), now, 15, 3600):
                    log.warning("station fault: reg %s = 0x%04x, bit %s (%s)", reg, v, bit, name)
                    alert("Станция сообщает о неполадке", fault_text(reg, bit, regs))
        return ev

    def _history(self, r: Reading, now: float, regs: dict | None = None) -> None:
        if r.soc is None or r.input_w is None or now - self._last_hist < HISTORY_STEP:
            return
        self._last_hist = now
        try:
            with open(HISTORY, "a", encoding="utf-8", newline="") as f:
                csv.writer(f).writerow([round(now), r.soc, r.input_w, "" if r.output_w is None else r.output_w,
                                        "" if r.grid is None else int(r.grid),
                                        round(regs[380] / 100) if r.grid and regs and regs.get(380) else ""])
        except OSError as e:
            log.warning("history: %s", e)
        if now - self._last_trim >= 6 * 3600:
            self._trim_history()

    # --- основной вход ---
    def feed(self, r: Reading, data_time: float, s: Settings, now: float | None = None,
             regs: dict | None = None) -> list[Event]:
        """Вызывать на каждое обновление; считает только новые посылки станции."""
        now = now or time.time()
        if not r.online or data_time == self._last_data:
            return []
        self._now = now
        dt = data_time - self._last_data if self._last_data else 0
        gap = bool(self._seen) and now - self._seen > OBS_GAP
        self._group = s.group
        self._gap_from = self._seen if gap else None
        if self.outage is not None and self._seen and now - self._seen >= HOLE_MIN:   # ПК не видел станцию
            self.outage.setdefault("holes", []).append([self._seen, now, float(self.outage.get("wh") or 0)])
        if not self._last_data and self._seen and self.outage is not None and now - self._seen > MAX_GAP:
            self.outage["gap_s"] = self.outage.get("gap_s", 0) + now - self._seen   # полоску перезапускали
        self._last_data = data_time
        self._seen = now
        if r.output_w is not None:
            self._energy(r, dt, now)
        self._track_power(r, now)
        self._history(r, now, regs)
        events: list[Event] = []
        if r.grid is not None:
            events += self._grid(r, now, gap)
        if regs is not None:
            try:
                self._fault_journal(regs, now)
            except Exception:  # noqa: BLE001
                log.exception("fault journal")
        if regs is not None and s.alerts:
            try:
                events += self._alerts(r, regs, s, now)
            except Exception:  # noqa: BLE001 — тревоги не должны мешать слежению за светом
                log.exception("alerts")
        if self.grid is False and r.soc is not None:
            if not self.low_sent and r.soc <= max(0, int(s.low_warn)):
                self.low_sent = True
                events.append(Event("low", r.soc, self.left_minutes(r.soc) or r.minutes))
        if self.queue and now - self._last_flush >= 30:
            self._flush()
        if events or self._dirty or abs(now - self._last_save) >= 60:
            self._last_save = now
            self._save_state()
        return events

    def _grid(self, r: Reading, now: float, gap: bool) -> list[Event]:
        g = r.grid
        if g == self.grid:
            self._pending = None
            return []
        if g != self._pending:                     # новое состояние — засекаем, когда увидели впервые
            self._pending, self._pending_t, self._pending_gap, self._pending_soc = g, now, gap, r.soc
            self._pending_from = self._gap_from
            self._pending_wh = 0.0
        if now - self._pending_t < CONFIRM_SEC:
            return []
        t0, was_gap, soc0 = self._pending_t, self._pending_gap, self._pending_soc
        first = self.grid is None                  # первое определение после запуска — без уведомления
        self._pending = None
        self.grid = g
        self._dirty = True
        if g is False:
            self.outage = {"start": t0, "soc_start": soc0 if soc0 is not None else r.soc, "wh": self._pending_wh,
                           "seen_start": not first and not was_gap}
            if was_gap and self._pending_from and t0 - self._pending_from >= HOLE_MIN:
                self.outage["holes"] = [[self._pending_from, t0, 0.0]]     # свет пропал, пока ПК не смотрел
            self.low_sent = self.hib_done = False
            return [] if first else [Event("grid_off", r.soc, self.left_minutes(r.soc) or r.minutes)]
        if first:
            return []
        o = self.outage or {"start": t0, "soc_start": r.soc}
        soc_s = o.get("soc_start")
        holes = list(o.get("holes") or [])
        if was_gap and self._pending_from and t0 - self._pending_from >= HOLE_MIN \
                and not any(abs(h[1] - t0) < 1 for h in holes):
            holes.append([max(self._pending_from, o["start"]), t0, float(o.get("wh") or 0)])
        pieces = None
        if holes:
            try:
                pieces = split_outage(o["start"], t0, o.get("wh"), holes,
                                      lambda a, b: scheduled_offs(self._group, a, b))
            except Exception:  # noqa: BLE001 — не вышло — пишем как раньше, одним куском
                log.exception("split outage")
        if pieces and any(p["sched"] for p in pieces):
            log.info("outage split by schedule into %d", len(pieces))
            for p in pieces:
                first_p, last_p = p["seen_start"], p["seen_end"]
                self._write_outage(p["start"], p["end"], soc_s if first_p else None, r.soc if last_p else None,
                                   p["wh"], first_p and o.get("seen_start", True), last_p and not was_gap,
                                   p["unknown"], NOTE_BY_SCHEDULE if p["sched"] else "")
            o = {"start": pieces[-1]["start"], "soc_start": soc_s if pieces[-1]["seen_start"] else None}
            soc_s = o["soc_start"]
        else:
            self._write_outage(o["start"], t0, soc_s, r.soc, o.get("wh"), o.get("seen_start", True), not was_gap,
                               bool(o.get("gaps")) or o.get("gap_s", 0) > GAP_SHARE * max(1.0, t0 - o["start"]))
        self.outage = None
        self.low_sent = self.hib_done = False
        used = soc_s - r.soc if (soc_s is not None and r.soc is not None and soc_s >= r.soc) else None
        return [Event("grid_on", r.soc, duration=max(0.0, t0 - o["start"]), used=used, unseen=was_gap)]

    def need_hibernate(self, r: Reading, s: Settings) -> bool:
        return bool(s.hibernate and self.grid is False and not self.hib_done and r.online
                    and r.soc is not None and r.soc <= int(s.hibernate_at))

    def mark_hibernate(self) -> None:
        self.hib_done = True
        self._save_state()

    def close(self) -> None:
        self._save_state()


def event_text(e: Event) -> tuple[str, str]:
    """Заголовок и строка для уведомления (и для Telegram)."""
    from .view import fmt_minutes, until_text

    def lasts(m):                      # «до 23:40 (5 ч 10 м)», а если хватит надолго — «на 32 ч»
        return f"{until_text(m)} ({fmt_minutes(m)})" if m < 20 * 60 else f"на {fmt_minutes(m)}"

    if e.kind == "grid_off":
        tail = f", хватит примерно {lasts(e.minutes)}" if e.minutes else ""
        return "Свет пропал", f"Станция на батарее: {e.soc} %{tail}"
    if e.kind == "grid_on":
        used = f", ушло {e.used} %" if e.used is not None else ""
        if e.unseen:
            return "Свет дали", f"Пока ПК не работал. Заряд {e.soc} %"
        return "Свет дали", f"Отключение длилось {fmt_duration(e.duration)}{used}. Заряд {e.soc} %"
    if e.kind == "low":
        tail = f", хватит примерно {lasts(e.minutes)}" if e.minutes else ""
        return "Станция разряжается", f"Заряд {e.soc} %{tail}"
    if e.kind == "hibernate":
        return "Гибернация ПК", f"Заряд {e.soc} %, света нет — ПК уходит в гибернацию"
    if e.kind == "alert":
        return e.title, e.text
    return e.kind, ""
