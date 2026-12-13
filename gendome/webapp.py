"""Окно «Станция Gendome» (WebView2 через pywebview): обзор, отключения, потребление, настройки.

Запускается отдельным процессом: gendome_bar.pyw --window <вкладка>. Данные берёт из файлов,
которые пишет полоска (data/regs.json, data/history.csv, журналы в «Документах»), к станции не подключается.
"""
from __future__ import annotations

import ctypes
import json
import os
import threading
import time
from ctypes import wintypes
from pathlib import Path

from . import events as ev
from . import tg
from .view import reading_from, watts

WEB = Path(__file__).resolve().parent / "web"
TITLE = "Станция Gendome"
TAB_FILE = ev.DATA / "window_tab.txt"
DEMO_FILE = ev.DATA / "demo_toast.txt"
TABS = ("overview", "outages", "usage", "battery", "settings")
GEOMETRY = ev.DATA / "window.json"      # размер и место окна: запоминаются при закрытии
_PARSED: dict | None = None             # разобранный график, для которого ждём «сегодня или завтра»
DEFAULT_SIZE = (1180, 958)              # при 100 %; на экране поменьше ужимается до рабочей области
MIN_SIZE = (900, 620)


def live_snapshot() -> dict:
    extra = {}
    try:
        raw = json.loads((ev.DATA / "regs.json").read_text(encoding="utf-8"))
        regs = {int(k): v for k, v in raw["regs"].items()}
        t = float(raw["t"])
        extra = raw.get("extra") or {}
    except (OSError, ValueError, KeyError, AttributeError):
        regs, t = {}, 0.0
    paused = bool(ev.Settings.load().ble_off)
    r = reading_from(regs, t, "Отключено от станции" if paused else "нет данных от полоски")
    if not r.online:
        extra = {}
    g = regs.get
    mv = [g(k) for k in range(64, 80) if g(k)]

    def tenth(reg):
        v = g(reg)
        return None if v is None else round(v / 10, 1)

    return {
        "online": r.online and not paused, "paused": paused, "status": r.status, "soc": r.soc, "input_w": r.input_w, "output_w": r.output_w,
        "minutes": r.minutes, "charging": r.charging, "grid": r.grid, "solar_w": r.solar_w,
        "grid_v": round(g(380) / 100) if g(380) else None, "grid_hz": g(381) or None,
        "batt_v": round(g(83) / 100, 1) if g(83) else None, "batt_w": watts(g(82)),
        "temp_batt": tenth(81), "temp_cell_lo": tenth(87), "temp_cell_hi": tenth(86), "temp_inv": tenth(33),
        "cell_min": min(mv) if mv else None, "cell_max": max(mv) if mv else None,
        "out_ac": watts(g(42)), "out_dc": watts(g(106)),
        "out_usb": sum(watts(g(k)) or 0 for k in range(99, 105)),
        "ago": round(time.time() - t) if t else None,
        "cells": [g(k) for k in range(64, 80)] if len(mv) == 16 else [],
        "left_min": extra.get("left_min"), "avg_w": extra.get("avg_w"),
        "next_off": extra.get("next_off"), "back_at": extra.get("back_at"),
        "margin_min": extra.get("margin_min"), "off_end": extra.get("off_end"), "off_soc": extra.get("off_soc"),
        "charge_margin": extra.get("charge_margin"), "loads": extra.get("loads") or [],
        "faults": ev.active_faults(regs) if r.online else [],
    }


def first_data() -> float | None:
    return ev.first_data()


class Api:
    """Методы для страницы: window.pywebview.api.<имя>().

    Никаких полей с объектами (тем более окна): pywebview обходит все поля в поисках методов
    и на окне уходит в бесконечную рекурсию — страница грузится минутами или зависает.
    """

    def live(self):
        return live_snapshot()

    def history(self, hours=24):
        now = time.time()
        since = now - float(hours) * 3600
        rows = [list(r) for r in ev.load_history(since)]
        outs = [{"start": o["start"], "end": o["end"]} for o in ev.load_outages(since)]
        return {"now": now, "since": since, "rows": rows, "outages": outs}

    def outages(self):
        return {"now": time.time(), "folder": str(ev.LOCAL), "items": ev.load_outages(0), "first": first_data(),
                "sched": self._sched_history(), "weeks": self._weeks()}

    @staticmethod
    def _weeks() -> list:
        try:
            from . import report
            return report.weeks_stats(ev.Settings.load().group, 8)
        except Exception:  # noqa: BLE001
            return []

    @staticmethod
    def _sched_history() -> dict:
        """График своей группы по прошлым дням: {"ГГГГ-ММ-ДД": [[с, по], …]} — для сверки с фактом."""
        import datetime as dt
        try:
            from . import schedule
            group = ev.Settings.load().group
            if not group:
                return {}
            out = {}
            data = schedule.load()
            for day in data["days"]:
                iv = schedule.intervals(group, dt.date.fromisoformat(day), data)
                if iv is not None:
                    out[day] = iv
            return out
        except Exception:  # noqa: BLE001
            return {}

    def usage(self, days=31):
        now = time.time()
        rows = ev.load_usage(now - float(days) * 86400)
        return {"now": now, "hours": rows, "folder": str(ev.LOCAL), "loads": ev.load_loads(now - float(days) * 86400),
                "load_step": ev.LOAD_STEP}

    def settings_get(self):
        from dataclasses import asdict
        return asdict(ev.Settings.load())

    def ble_set(self, off):
        """Отключиться от станции / подключиться снова (полоска заметит настройку и сделает это сама)."""
        cur = ev.Settings.try_load() or ev.Settings()
        cur.ble_off = bool(off)
        cur.save()
        return cur.ble_off

    def settings_save(self, data):
        cur = ev.Settings.try_load() or ev.Settings()
        for k, v in (data or {}).items():
            if hasattr(cur, k):
                default = getattr(ev.Settings(), k)
                try:
                    if isinstance(default, float):
                        v = str(v)
                    setattr(cur, k, ev.coerce(default, v))
                except (TypeError, ValueError):
                    pass
        cur.save()
        return True

    def tg_find(self, token):
        def last_chat():                # полоска слушает бота сама и запоминает, кто писал последним
            try:
                chat, name = json.loads((ev.DATA / "tg_last_chat.json").read_text(encoding="utf-8"))
                return str(chat), str(name)
            except (OSError, ValueError, TypeError):
                return None
        chats, err = tg.find_chats(token or "")
        if not chats:
            saved = last_chat()
            if saved:
                chats = [saved]
            elif not err:
                err = "боту пока никто не писал — отправь ему /start и нажми ещё раз"
        return {"chats": [{"id": c, "name": n} for c, n in chats], "error": "" if chats else err}

    # --- батарея ---
    def faults(self):
        """Последние сообщения станции, новые сверху."""
        return [{"text": f.get("text", ""), "t": f["t"], "end": f.get("end")} for f in ev.load_faults()[-30:]][::-1]

    def battery(self):
        pts = ev.capacity_points()
        whpp, n = ev.wh_per_pct()
        return {"points": pts, "whpp": round(whpp, 2), "n": n, "usable_kwh": round(whpp / 10, 2),
                "health": ev.battery_health(pts), "wear_min": ev.WEAR_MIN_POINTS}

    # --- график отключений ---
    def schedule_get(self):
        import datetime as dt
        try:
            from . import schedule
        except Exception:  # noqa: BLE001
            return {"available": False}
        from .report import day_name
        group = ev.Settings.load().group
        data = schedule.load()
        today = dt.date.today()
        days = []
        for day in (today, today + dt.timedelta(days=1)):
            info = (data.get("days") or {}).get(day.isoformat()) or {}
            iv = schedule.intervals(group, day, data) if group else None
            days.append({"date": day.isoformat(), "label": day_name(day, today).capitalize(),
                         "known": bool(info), "intervals": iv, "updated": info.get("updated"),
                         "text": schedule.fmt_intervals(iv) if iv is not None else ""})
        try:
            from . import dtek
            sources = [[k, v[0]] for k, v in dtek.SOURCES.items()]
        except Exception:  # noqa: BLE001
            sources = []
        return {"available": True, "group": group, "groups": schedule.GROUPS, "days": days, "now": time.time(),
                "sources": sources, "source": ev.Settings.load().sched_source,
                "shift": schedule.shift_minutes() // 60}

    def schedule_refresh(self):
        """Забрать график с сайта сейчас (не чаще раза в пару минут)."""
        try:
            from . import dtek
            src = ev.Settings.load().sched_source
            if not src:
                return {"ok": False, "error": "в настройках не выбрано, откуда брать график"}
            return dtek.update(src)
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "error": f"не получилось ({type(e).__name__})"}

    def schedule_upload(self, data_url, day=None):
        """Картинка графика из окна (data:image/...;base64,...). day: None | 'today' | 'tomorrow'."""
        import base64
        import datetime as dt
        global _PARSED
        try:
            from . import schedule
        except Exception:  # noqa: BLE001
            return {"ok": False, "error": "разбор графика в этой версии недоступен"}
        if data_url:
            try:
                raw = base64.b64decode(str(data_url).split(",", 1)[-1])
                _PARSED = schedule.parse_image(raw)
            except ValueError as e:
                return {"ok": False, "error": str(e)}
            except Exception as e:  # noqa: BLE001
                return {"ok": False, "error": f"не получилось разобрать картинку ({type(e).__name__})"}
        res = _PARSED
        if not res:
            return {"ok": False, "error": "сначала выбери картинку"}
        date = res.get("date")
        if day in ("today", "tomorrow"):
            date = (dt.date.today() + dt.timedelta(days=day == "tomorrow")).isoformat()
        if not date:
            return {"ok": False, "need_date": True}
        schedule.save_day(date, res["groups"], res.get("updated"), "window")
        _PARSED = None
        from .report import day_name
        return {"ok": True, "date": date, "label": day_name(dt.date.fromisoformat(date))}

    # --- что умеет этот ПК из «действий без света» ---
    def actions_info(self):
        try:
            from . import actions
            return {"available": True, "power": actions.power_mode() is not None, "brightness": actions.brightness()}
        except Exception:  # noqa: BLE001
            return {"available": False}

    # --- версия и обновление ---
    def update_info(self):
        try:
            from . import update
            cur = update.current()
            return {"available": True, "version": cur.get("version", ""), "online": bool(cur.get("update_url"))}
        except Exception:  # noqa: BLE001
            return {"available": False, "version": ""}

    def update_check(self):
        from . import update
        return update.check()

    def update_online(self):
        from . import update
        info = update.check()
        if not info.get("ok") or not info.get("newer"):
            return {"ok": False, "error": info.get("error") or "новой версии нет"}
        return self._after_update(update.apply_online(info))

    def update_from_file(self):
        """Выбрать архив новой версии на диске и поставить его."""
        import webview
        from . import update
        if not webview.windows:
            return {"ok": False, "error": "окно недоступно"}
        picked = webview.windows[0].create_file_dialog(webview.OPEN_DIALOG, allow_multiple=False,
                                                       file_types=("Архив zip (*.zip)",))
        if not picked:
            return {"ok": False, "cancel": True}
        return self._after_update(update.apply_zip(Path(picked[0])))

    @staticmethod
    def _after_update(res):
        from . import update
        if res.get("ok") and res.get("deps_changed"):
            ok, tail = update.install_deps()
            if not ok:
                res = dict(res, deps_error=tail[-400:])
        if res.get("ok"):
            try:                        # полоска увидит файл и запустится заново уже с новым кодом
                (ev.DATA / "restart.txt").write_text("1", encoding="utf-8")
            except OSError:
                pass
        return res

    def restart_window(self):
        """Открыть окно заново (после обновления) и закрыть это."""
        import subprocess
        import sys
        import webview
        root = Path(__file__).resolve().parent.parent
        subprocess.Popen([sys.executable, str(root / "gendome_bar.pyw"), "--window", "settings", "--fresh"],
                         cwd=str(root))
        if webview.windows:             # закрываем чуть позже: изнутри своего же вызова окно закрывать нельзя
            threading.Timer(0.4, webview.windows[0].destroy).start()
        return True

    def tg_test(self, token, chat):
        ok, err = tg.send(token or "", chat or "", "Станция Gendome: проверка уведомлений ✅")
        return {"ok": ok, "error": err}

    def demo_toast(self):
        DEMO_FILE.write_text("1", encoding="utf-8")
        return True

    def open_folder(self):
        ev.LOCAL.mkdir(parents=True, exist_ok=True)
        os.startfile(str(ev.LOCAL))
        return True

    def pending_tab(self):
        """Полоска просит открыть вкладку (окно уже было открыто)."""
        try:
            tab = TAB_FILE.read_text(encoding="utf-8").strip()
            TAB_FILE.unlink()
            return tab if tab in TABS else None
        except OSError:
            return None


# ---------------------------------------------------------------- окно Windows
u32 = ctypes.windll.user32
V = ctypes.c_void_p
u32.FindWindowExW.restype = V
u32.FindWindowExW.argtypes = [V, V, wintypes.LPCWSTR, wintypes.LPCWSTR]
u32.GetClassNameW.argtypes = [V, wintypes.LPWSTR, ctypes.c_int]
u32.GetWindowThreadProcessId.argtypes = [V, ctypes.POINTER(wintypes.DWORD)]
u32.GetWindowRect.argtypes = [V, ctypes.POINTER(wintypes.RECT)]
u32.IsIconic.argtypes = [V]
u32.ShowWindow.argtypes = [V, ctypes.c_int]
u32.SetForegroundWindow.argtypes = [V]
u32.MonitorFromPoint.restype = V
u32.MonitorFromPoint.argtypes = [wintypes.POINT, wintypes.DWORD]


class _Placement(ctypes.Structure):
    _fields_ = [("length", ctypes.c_uint), ("flags", ctypes.c_uint), ("showCmd", ctypes.c_uint),
                ("ptMin", wintypes.POINT), ("ptMax", wintypes.POINT), ("rcNormal", wintypes.RECT)]


u32.GetWindowPlacement.argtypes = [V, ctypes.POINTER(_Placement)]


def find_window(pid: int | None = None) -> int:
    """Окно станции. По одному названию искать нельзя: так же называется окно Проводника
    с папкой журналов «Станция Gendome» — поэтому проверяем ещё и вид окна (WinForms)."""
    h, buf = 0, ctypes.create_unicode_buffer(80)
    while True:
        h = u32.FindWindowExW(None, h, None, TITLE) or 0
        if not h:
            return 0
        u32.GetClassNameW(h, buf, 80)
        if not buf.value.startswith("WindowsForms"):
            continue
        if pid is not None:
            owner = wintypes.DWORD()
            u32.GetWindowThreadProcessId(h, ctypes.byref(owner))
            if owner.value != pid:
                continue
        return h


ICON = Path(__file__).resolve().parent / "icon.ico"


def _set_icon(h: int) -> None:
    """Свой значок у окна и на панели задач (иначе там значок Python)."""
    if not ICON.is_file():
        return
    user = ctypes.WinDLL("user32", use_last_error=True)        # свой экземпляр: чужие argtypes не трогаем
    user.LoadImageW.restype = ctypes.c_void_p
    user.LoadImageW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_uint, ctypes.c_int, ctypes.c_int,
                                ctypes.c_uint]
    user.SendMessageW.restype = ctypes.c_void_p
    user.SendMessageW.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_void_p, ctypes.c_void_p]
    user.GetSystemMetrics.argtypes = [ctypes.c_int]
    for which, cx in ((1, max(32, user.GetSystemMetrics(11))), (0, max(16, user.GetSystemMetrics(49)))):
        icon = user.LoadImageW(None, str(ICON), 1, cx, cx, 0x10)   # IMAGE_ICON, LR_LOADFROMFILE
        if icon:
            user.SendMessageW(h, 0x80, which, icon)              # WM_SETICON: 1 — крупный, 0 — мелкий


def _dark_titlebar() -> None:
    for _ in range(50):
        h = find_window(os.getpid())
        if h:
            val = ctypes.c_int(1)
            ctypes.windll.dwmapi.DwmSetWindowAttribute(V(h), 20, ctypes.byref(val), 4)
            try:
                _set_icon(h)
            except Exception:  # noqa: BLE001 — значок не стоит того, чтобы ронять окно
                pass
            return
        time.sleep(0.1)


def focus_window(h: int, tab: str) -> None:
    """Окно уже открыто: передать вкладку и вывести вперёд."""
    try:
        TAB_FILE.write_text(tab, encoding="utf-8")
    except OSError:
        pass
    if u32.IsIconic(h):
        u32.ShowWindow(h, 9)  # SW_RESTORE
    u32.SetForegroundWindow(h)


# ---------------------------------------------------------------- размер и место окна
def _system_scale() -> float:
    try:
        return (u32.GetDpiForSystem() or 96) / 96
    except Exception:  # noqa: BLE001
        return 1.0


def _work_area() -> tuple[int, int, int, int]:
    r = wintypes.RECT()
    u32.SystemParametersInfoW(0x30, 0, ctypes.byref(r), 0)  # SPI_GETWORKAREA, основной экран
    return r.left, r.top, r.right, r.bottom


def read_geometry() -> dict | None:
    """Сохранённое окно в настоящих пикселях: {x, y, w, h, max}."""
    try:
        g = json.loads(GEOMETRY.read_text(encoding="utf-8"))
        return {"x": int(g["x"]), "y": int(g["y"]), "w": int(g["w"]), "h": int(g["h"]), "max": bool(g.get("max"))}
    except (OSError, ValueError, KeyError, TypeError):
        return None


def save_geometry() -> None:
    """Запомнить размер и место окна этого процесса (свёрнутое/развёрнутое — его обычный размер)."""
    h = find_window(os.getpid())
    if not h:
        return
    pl = _Placement()
    pl.length = ctypes.sizeof(_Placement)
    if not u32.GetWindowPlacement(h, ctypes.byref(pl)):
        return
    if pl.showCmd == 1:                    # обычное окно — берём как стоит на экране
        r = wintypes.RECT()
        u32.GetWindowRect(h, ctypes.byref(r))
        maximized = False
    else:                                  # свёрнуто или развёрнуто — размер, к которому оно вернётся
        r = pl.rcNormal
        maximized = pl.showCmd == 3 or bool(pl.flags & 2)
    g = {"x": r.left, "y": r.top, "w": r.right - r.left, "h": r.bottom - r.top, "max": maximized}
    if g["w"] < 200 or g["h"] < 200 or g == read_geometry():
        return
    try:
        ev.write_atomic(GEOMETRY, json.dumps(g))
    except OSError:
        pass


def window_args() -> dict:
    """Размер и место для pywebview (он считает в «логических» пикселях и сам умножает на масштаб)."""
    scale = _system_scale()
    l, t, r, b = _work_area()
    g = read_geometry()
    if g is None:
        w, h = round(DEFAULT_SIZE[0] * scale), round(DEFAULT_SIZE[1] * scale)
        g = {"x": None, "y": None, "w": w, "h": h, "max": False}
    w = max(round(MIN_SIZE[0] * scale), min(g["w"], r - l))
    h = max(round(MIN_SIZE[1] * scale), min(g["h"], b - t))
    args = {"width": (w + 0.5) / scale, "height": (h + 0.5) / scale, "maximized": g["max"]}
    if g["x"] is not None:
        # место восстанавливаем, только если заголовок окна попадает на какой-нибудь экран
        grip = wintypes.POINT(g["x"] + w // 2, g["y"] + round(12 * scale))
        if u32.MonitorFromPoint(grip, 0):
            args["x"], args["y"] = (g["x"] + 0.5) / scale, (g["y"] + 0.5) / scale
    return args


def run(tab: str = "overview") -> None:
    import webview

    tab = tab if tab in TABS else "overview"
    try:        # свой «паспорт» окна: панель задач не лепит его к Python и берёт значок окна
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(ctypes.c_wchar_p("Gendome.Station"))
    except Exception:  # noqa: BLE001
        pass
    api = Api()
    url = (WEB / "index.html").as_uri() + f"#{tab}"
    win = webview.create_window(TITLE, url=url, js_api=api, min_size=MIN_SIZE,
                                background_color="#161616", **window_args())
    timer: list = []

    def changed(*_a):                      # двигают или растягивают — запомним, когда остановятся
        for t in timer:
            t.cancel()
        timer[:] = [threading.Timer(0.8, save_geometry)]
        timer[0].daemon = True
        timer[0].start()

    def closing():
        for t in timer:
            t.cancel()
        save_geometry()

    if win is not None:                    # обработчики живут здесь, а не в Api (см. его описание)
        win.events.resized += changed
        win.events.moved += changed
        win.events.closing += closing
    threading.Thread(target=_dark_titlebar, daemon=True).start()
    webview.start(private_mode=False, storage_path=str(ev.DATA / "webview"))
