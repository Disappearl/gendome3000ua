"""Проверка gendome/schedule.py: разбор картинки графика и хранение по дням.

Запуск:  .venv\\Scripts\\python.exe tools\\test_schedule.py [картинка-образец]
Без образца таблица рисуется здесь же по EXPECT (в духе таблицы ДТЭК: сетка, тёмные и жёлто-тёмные значки).
В настоящую папку data ничего не пишет — хранение проверяется во временной папке.
"""
from __future__ import annotations

import asyncio
import datetime as dt
import io
import json
import random
import sys
import tempfile
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8")
    except (AttributeError, ValueError):
        pass

from PIL import Image  # noqa: E402

from gendome import events, schedule  # noqa: E402

EXPECT = {
    "1.1": [[480, 930], [1110, 1350]], "1.2": [[480, 720], [780, 930], [1110, 1350]],
    "2.1": [[480, 720], [1110, 1350]], "2.2": [[480, 720], [1110, 1350]],
    "3.1": [[690, 1140], [1320, 1440]], "3.2": [[690, 1140]],
    "4.1": [[690, 930], [1320, 1440]], "4.2": [[690, 930], [1320, 1440]],
    "5.1": [[900, 1350]], "5.2": [[360, 510], [900, 1230]],
    "6.1": [[360, 720], [900, 1140]], "6.2": [[360, 510], [900, 1140]],
}
EXPECT_DATE, EXPECT_UPDATED = "2026-12-04", "2026-12-03 21:27"
failed = 0


def check(name: str, ok: bool, note: str = "") -> None:
    global failed
    failed += not ok
    print(("PASS" if ok else "FAIL"), name, note)


def as_jpeg(raw: bytes, side: int, quality: int = 80) -> bytes:
    im = Image.open(io.BytesIO(raw)).convert("RGB")
    k = side / max(im.size)
    im = im.resize((round(im.width * k), round(im.height * k)), Image.LANCZOS)
    out = io.BytesIO()
    im.save(out, "JPEG", quality=quality)
    return out.getvalue()


def synth_sample() -> bytes:
    """Таблица 12 групп × 24 часа по EXPECT, с заголовком-датой и строкой «Оновлено» для распознавания."""
    from PIL import ImageDraw, ImageFont
    cw, ch, lw, top = 56, 56, 110, 170
    W, H = lw + 24 * cw + 30, top + 13 * ch + 120
    im = Image.new("RGB", (W, H), "white")
    d = ImageDraw.Draw(im)
    try:
        font = ImageFont.truetype(r"C:\Windows\Fonts\segoeui.ttf", 40)
        small = ImageFont.truetype(r"C:\Windows\Fonts\segoeui.ttf", 22)
    except OSError:
        font = small = ImageFont.load_default()
    d.text((lw, 40), "Графік відключень на 4 грудня 2026", fill=(20, 20, 20), font=font)
    y0 = top + ch                                  # шапка с часами — строка над группами
    for h in range(24):
        d.text((lw + h * cw + 8, top + 14), f"{h:02d}", fill=(60, 60, 60), font=small)
    dark, yellow = (35, 35, 35), (255, 200, 0)
    for r, g in enumerate(schedule.GROUPS):
        d.text((14, y0 + r * ch + 14), g, fill=(40, 40, 40), font=small)
        for h in range(24):
            a, b = h * 60, h * 60 + 60
            off = [max(a, x) for x, y in EXPECT[g] if x < b and y > a] and \
                  sum(min(b, y) - max(a, x) for x, y in EXPECT[g] if x < b and y > a)
            if not off:
                continue
            first = any(x <= a and y >= a + 30 for x, y in EXPECT[g])
            cx, cy = lw + h * cw + cw // 2, y0 + r * ch + ch // 2
            box = (cx - 15, cy - 18, cx + 15, cy + 18)
            if off >= 60:
                d.rectangle(box, fill=dark)
            else:                                  # тёмное — сначала: первые полчаса = тёмный верх, жёлтый низ
                top_c, bot_c = (dark, yellow) if first else (yellow, dark)
                d.rectangle((box[0], box[1], box[2], cy), fill=top_c)
                d.rectangle((box[0], cy, box[2], box[3]), fill=bot_c)
    grid = (190, 190, 190)
    for i in range(14):                            # шапка + 12 групп
        y = top + i * ch
        d.line((0, y, W - 30, y), fill=grid, width=2)
    for i in range(25):
        x = lw + i * cw
        d.line((x, top, x, top + 13 * ch), fill=grid, width=2)
    d.line((0, top, 0, top + 13 * ch), fill=grid, width=2)
    d.text((lw, top + 13 * ch + 40), "Оновлено: 03.12.2026 21:27", fill=(60, 60, 60), font=small)
    return png(im)


def png(im: Image.Image) -> bytes:
    out = io.BytesIO()
    im.save(out, "PNG")
    return out.getvalue()


def raises(data: bytes) -> str | None:
    try:
        schedule.parse_image(data)
    except ValueError as e:
        return str(e)
    return None


def test_parse(raw: bytes) -> None:
    for name, data in (("образец", raw), ("JPEG 1280", as_jpeg(raw, 1280)), ("JPEG 900", as_jpeg(raw, 900))):
        t = time.perf_counter()
        try:
            res = schedule.parse_image(data)
        except ValueError as e:
            check(f"{name}: разбор", False, str(e))
            continue
        ms = (time.perf_counter() - t) * 1000
        bad = [g for g in schedule.GROUPS if res["groups"].get(g) != EXPECT[g]]
        check(f"{name}: 12 групп", not bad and list(res["groups"]) == schedule.GROUPS,
              f"{ms:.0f} мс" + (f", не сошлись {bad}: {[res['groups'].get(g) for g in bad]}" if bad else ""))
        check(f"{name}: быстрее 1 с", ms < 1000, f"{ms:.0f} мс")
        if res["date"] is None and res["updated"] is None:
            print("SKIP", f"{name}: дата — распознавание текста недоступно")
        else:
            check(f"{name}: дата", res["date"] == EXPECT_DATE, str(res["date"]))
            check(f"{name}: обновлено", res["updated"] == EXPECT_UPDATED, str(res["updated"]))

    # вызов из рабочего потока, пока в другом потоке крутится цикл asyncio
    loop = asyncio.new_event_loop()
    lt = threading.Thread(target=loop.run_forever, daemon=True)
    lt.start()
    box: dict = {}
    wt = threading.Thread(target=lambda: box.update(res=schedule.parse_image(raw)))
    wt.start()
    wt.join(20)
    loop.call_soon_threadsafe(loop.stop)
    check("разбор из потока при работающем asyncio", box.get("res", {}).get("groups") == EXPECT)

    # не таблицы
    msg = raises(png(Image.new("RGB", (1200, 900), "white")))
    check("белый лист → ValueError", msg is not None, msg or "")
    rnd = random.Random(7)
    small = Image.frombytes("RGB", (40, 30), bytes(rnd.randrange(256) for _ in range(40 * 30 * 3)))
    msg = raises(png(small.resize((1200, 900), Image.BICUBIC)))
    check("«фотография» → ValueError", msg is not None, msg or "")
    msg = raises(b"not a picture at all")
    check("мусор вместо файла → ValueError", msg is not None, msg or "")
    half = Image.open(io.BytesIO(raw)).convert("RGB")
    msg = raises(png(half.crop((0, 0, half.width // 2, half.height))))
    check("половина таблицы → ValueError", msg is not None, msg or "")


def test_dates() -> None:
    upd = schedule._parse_updated("Свет есть\nОбновлено\n03.12.2026 21:27")
    check("отметка «Обновлено»", upd == dt.datetime(2026, 12, 3, 21, 27), str(upd))
    f = schedule._parse_title
    check("месяц по-русски", f("График отключений 4 декабря 2026", None) == dt.date(2026, 12, 4))
    check("месяц по-украински", f("Графік відключень 4 грудня 2026", None) == dt.date(2026, 12, 4))
    check("месяц с опечаткой", f("График 4 дека6ря 2026", None) == dt.date(2026, 12, 4))
    check("месяц нечитаем → по «Обновлено»", f("Fpacbnk 4 aeKa6pR 2026", upd) == dt.date(2026, 12, 4))
    check("через границу месяца", f("xx 1 ?????? 2027", dt.datetime(2026, 12, 31, 20, 0)) == dt.date(2027, 1, 1))
    check("число дальше 3 дней → None", f("xx 9 ?????? 2026", upd) is None)
    check("без «Обновлено» и месяца → None", f("xx 4 ?????? 2026", None) is None)


def test_storage(tmp: Path) -> None:
    real = events.DATA / "schedule.json"
    before = real.stat().st_mtime_ns if real.exists() else None
    events.DATA = tmp
    schedule.FILE = tmp / "schedule.json"
    check("пустое хранилище", schedule.load() == {"days": {}})
    schedule.FILE.write_text("{broken", encoding="utf-8")
    check("битый файл → пусто", schedule.load() == {"days": {}})

    today = dt.date.today()
    yest, tomo, old = today - dt.timedelta(days=1), today + dt.timedelta(days=1), today - dt.timedelta(days=schedule.KEEP_DAYS + 5)
    seed = {"days": {d.isoformat(): {"groups": {g: [] for g in schedule.GROUPS}, "updated": None,
                                     "source": "seed", "saved": 1} for d in (old, yest)}}
    seed["days"][yest.isoformat()]["groups"]["3.1"] = [[1200, 1440]]
    schedule.FILE.write_text(json.dumps(seed), encoding="utf-8")

    schedule.save_day(today.isoformat(), EXPECT, EXPECT_UPDATED, "test")
    tg = {g: [] for g in schedule.GROUPS}
    tg["3.1"] = [[0, 120], [600, 660]]
    tg["1.1"] = [[540, 600], [480, 540], [900, 930]]        # склеится и отсортируется
    schedule.save_day(tomo.isoformat(), tg, None, "test")
    data = schedule.load()
    check("дни: вчера, сегодня, завтра; старый убран",
          sorted(data["days"]) == [yest.isoformat(), today.isoformat(), tomo.isoformat()], str(sorted(data["days"])))
    day = data["days"][today.isoformat()]
    check("поля дня", day["updated"] == EXPECT_UPDATED and day["source"] == "test"
          and abs(day["saved"] - time.time()) < 60 and list(day["groups"]) == schedule.GROUPS)
    check("нет временного файла", not (tmp / "schedule.json.tmp").exists())

    check("intervals: сегодня", schedule.intervals("1.2", today) == EXPECT["1.2"])
    check("intervals: склейка при сохранении", schedule.intervals("1.1", tomo, data) == [[480, 600], [900, 930]])
    check("intervals: дня нет → None", schedule.intervals("1.1", today + dt.timedelta(days=2)) is None)
    check("intervals: пустой список", schedule.intervals("5.1", tomo) == [])
    check("intervals: чужая группа → None", schedule.intervals("9.9", today) is None)

    def at(day: dt.date, h: int, m: int = 0, s: int = 0) -> dt.datetime:
        return dt.datetime.combine(day, dt.time(h, m, s))

    n = schedule.next_off
    check("next_off: до первого", n("1.1", at(today, 7)) == at(today, 8))
    check("next_off: ровно в начало", n("1.1", at(today, 8)) == at(today, 8))
    check("next_off: внутри отключения → следующее", n("1.1", at(today, 9)) == at(today, 18, 30))
    check("next_off: секунда после начала", n("1.1", at(today, 18, 30, 1)) == at(tomo, 8))
    check("next_off: вечером → завтра", n("1.1", at(today, 23)) == at(tomo, 8))
    check("next_off: завтра с 00:00 — продолжение", n("3.1", at(today, 22, 30)) == at(tomo, 10))
    check("next_off: завтра без отключений → None", n("5.1", at(today, 23)) is None)
    check("next_off: нет графика → None", n("1.1", at(today + dt.timedelta(days=3), 5)) is None)
    check("next_off: только завтрашний", n("3.1", at(yest - dt.timedelta(days=1), 12), data) == at(yest, 20))

    c = schedule.current_off
    check("current_off: внутри", c("1.1", at(today, 9)) == (at(today, 8), at(today, 15, 30)))
    check("current_off: начало входит", c("1.1", at(today, 8)) == (at(today, 8), at(today, 15, 30)))
    check("current_off: конец не входит", c("1.1", at(today, 15, 30)) is None)
    check("current_off: свет есть", c("1.1", at(today, 16)) is None)
    check("current_off: до 24:00 и дальше завтра", c("3.1", at(today, 23)) == (at(today, 22), at(tomo, 2)))
    check("current_off: после полуночи, началось вчера", c("3.1", at(tomo, 1)) == (at(today, 22), at(tomo, 2)))
    check("current_off: до 24:00 без завтрашнего продолжения",
          c("4.1", at(today, 23)) == (at(today, 22), at(tomo, 0)))
    check("current_off: вчерашнее до 24:00", c("3.1", at(yest, 21)) == (at(yest, 20), at(today, 0)))
    check("current_off: нет графика → None", c("1.1", at(today + dt.timedelta(days=4), 9)) is None)

    fmt = schedule.fmt_intervals
    check("fmt: два отрезка", fmt([[480, 720], [1110, 1350]]) == "08:00–12:00, 18:30–22:30")
    check("fmt: до 24:00", fmt([[1320, 1440]]) == "22:00–24:00")
    check("fmt: пусто", fmt([]) == "без отключений")
    try:
        schedule.save_day("04.12.2026", EXPECT, None, "test")
        check("save_day: плохая дата → ValueError", False)
    except ValueError:
        check("save_day: плохая дата → ValueError", True)
    after = real.stat().st_mtime_ns if real.exists() else None
    check("настоящая папка data не тронута", before == after)


def test_shift() -> None:
    """Часы ПК не по Украине: график переезжает на shift минут, хвост — в соседний день."""
    d = dt.date(2026, 12, 5)
    t = d + dt.timedelta(days=1)
    data = {"days": {d.isoformat(): {"groups": {"2.1": [[1050, 1350], [1380, 1440]]}},
                     t.isoformat(): {"groups": {"2.1": [[0, 120], [600, 660]]}}}}
    iv = schedule.intervals
    check("сдвиг 0 — как в файле", iv("2.1", d, data, 0) == [[1050, 1350], [1380, 1440]])
    check("+1 ч: 17:30–22:30 → 18:30–23:30", iv("2.1", d, data, 60) == [[1110, 1410]])
    check("+1 ч: хвост 23:00–24:00 → завтра 00:00", iv("2.1", t, data, 60) == [[0, 180], [660, 720]])
    check("−1 ч: завтрашнее 00:00 → сегодня 23:00", iv("2.1", d, data, -60) == [[990, 1290], [1320, 1440]])
    check("нет графика на день — None", iv("2.1", t + dt.timedelta(days=1), data, 60) is None)


def main() -> int:
    test_shift()
    raw = Path(sys.argv[1]).read_bytes() if len(sys.argv) > 1 else synth_sample()
    test_parse(raw)
    test_dates()
    with tempfile.TemporaryDirectory(prefix="gendome_schedule_") as tmp:
        test_storage(Path(tmp))
    print("ALL OK" if not failed else f"FAILED: {failed}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
