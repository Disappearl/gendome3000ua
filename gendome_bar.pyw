"""Станция Gendome на панели задач: заряд, вход, выход и примерное время — слева от статы Argus.

Окно встраивается в панель задач (как у Argus Monitor), данные идут по Bluetooth только на чтение.
Щелчок — окно станции, правый щелчок — меню. Второй запуск не плодит полоску, а открывает окно станции.

  gendome_bar.pyw                — обычный запуск
  gendome_bar.pyw --console      — без окна: печатает показатели в консоль (проверка связи)
  gendome_bar.pyw --selftest DIR — окно за пределами экрана, снимки картинок в DIR, выход
"""
from __future__ import annotations

import asyncio
import ctypes
import datetime as dt
import json
import logging
import logging.handlers
import os
import socket
import subprocess
import sys
import threading
import time
from ctypes import wintypes
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from gendome import report, tg  # noqa: E402
from gendome.ble import Station  # noqa: E402
from gendome.events import Event, Settings, Tracker, event_text  # noqa: E402
from gendome.view import BG, Reading, details, reading_from, render  # noqa: E402

LOCK_PORT = 5391
LOG = ROOT / "data" / "bar.log"

u32 = ctypes.windll.user32
V = ctypes.c_void_p
u32.FindWindowW.restype = V
u32.FindWindowW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]
u32.FindWindowExW.restype = V
u32.FindWindowExW.argtypes = [V, V, wintypes.LPCWSTR, wintypes.LPCWSTR]
u32.GetParent.restype = V
u32.GetParent.argtypes = [V]
u32.SetParent.restype = V
u32.SetParent.argtypes = [V, V]
u32.IsWindow.argtypes = [V]
u32.GetWindowRect.argtypes = [V, ctypes.POINTER(wintypes.RECT)]
u32.SetWindowPos.argtypes = [V, V, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_uint]
u32.GetWindowLongPtrW.restype = ctypes.c_ssize_t
u32.GetWindowLongPtrW.argtypes = [V, ctypes.c_int]
u32.SetWindowLongPtrW.restype = ctypes.c_ssize_t
u32.SetWindowLongPtrW.argtypes = [V, ctypes.c_int, ctypes.c_ssize_t]
u32.ShowWindow.argtypes = [V, ctypes.c_int]
u32.SetLayeredWindowAttributes.argtypes = [V, wintypes.DWORD, ctypes.c_ubyte, wintypes.DWORD]
u32.GetDpiForWindow.argtypes = [V]
u32.GetDpiForWindow.restype = ctypes.c_uint
u32.GetDC.restype = V
u32.GetDC.argtypes = [V]
u32.ReleaseDC.argtypes = [V, V]
u32.WindowFromPoint.restype = V
u32.WindowFromPoint.argtypes = [wintypes.POINT]
u32.GetForegroundWindow.restype = V
u32.SetForegroundWindow.argtypes = [V]
u32.GetWindowThreadProcessId.argtypes = [V, ctypes.POINTER(wintypes.DWORD)]
u32.GetAncestor.restype = V
u32.GetAncestor.argtypes = [V, ctypes.c_uint]
gdi32 = ctypes.windll.gdi32
gdi32.GetPixel.restype = wintypes.DWORD
gdi32.GetPixel.argtypes = [V, ctypes.c_int, ctypes.c_int]
WS_EX_LAYERED, LWA_ALPHA = 0x80000, 0x2

GWL_STYLE, GWL_EXSTYLE = -16, -20
WS_CHILD, WS_POPUP, WS_VISIBLE = 0x40000000, 0x80000000, 0x10000000
WS_CLIPSIBLINGS = 0x04000000
WS_EX_TOOLWINDOW, WS_EX_APPWINDOW = 0x80, 0x40000
SWP_NOZORDER, SWP_NOACTIVATE, SWP_SHOWWINDOW, SWP_FRAMECHANGED = 0x4, 0x10, 0x40, 0x20
HWND_TOP = 0


def rect(h) -> wintypes.RECT:
    r = wintypes.RECT()
    u32.GetWindowRect(h, ctypes.byref(r))
    return r


def single_instance(wait: float = 0) -> socket.socket | None:
    """Замок «полоска уже запущена» (занятый порт). wait — сколько секунд ждать, пока прежняя закроется."""
    end = time.time() + wait
    while True:
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            s.bind(("127.0.0.1", LOCK_PORT))
            s.listen(1)
            return s
        except OSError:
            s.close()
            if time.time() >= end:
                return None
            time.sleep(0.3)


class BleThread(threading.Thread):
    """Своя петля asyncio для Bluetooth (отдельный поток — окно не мешает WinRT)."""

    def __init__(self):
        super().__init__(daemon=True)
        self.station = Station(on_status=self._status, remember=ROOT / "data" / "station.txt")
        self._stopping = False
        self.status = "Запуск…"
        self.loop: asyncio.AbstractEventLoop | None = None

    def _status(self, s: str) -> None:
        self.status = s
        logging.info("status: %s", s)

    def run(self) -> None:
        self.loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self.loop)
        while not self._stopping:
            try:
                self.loop.run_until_complete(self.station.run())
            except BaseException:  # noqa: BLE001 — поток связи не должен умирать молча
                logging.exception("ble thread")
                self._status("Связь потеряна, пробую снова…")
            if not self._stopping:
                time.sleep(5)

    def reading(self) -> Reading:
        return reading_from(self.station.regs, self.station.updated_at, self.status)

    def stop(self) -> None:
        self._stopping = True
        if self.loop:
            self.loop.call_soon_threadsafe(self.station.stop)

    def set_paused(self, on: bool) -> None:
        if self.loop:
            self.loop.call_soon_threadsafe(self.station.pause, on)
        else:
            self.station.paused = on

    def reconnect(self) -> None:
        """Разорвать связь и искать станцию заново (в том числе другую, если станцию сменили)."""
        self.status = "Переподключение…"
        if self.loop:
            self.loop.call_soon_threadsafe(self.station.kick, True)


def console() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    t = BleThread()
    t.start()
    try:
        while True:
            time.sleep(5)
            r = t.reading()
            print(time.strftime("%H:%M:%S"), r, flush=True)
    except KeyboardInterrupt:
        t.stop()


class Bar:
    def __init__(self, ble: BleThread | None, offscreen: bool = False, lock: socket.socket | None = None):
        import tkinter as tk
        from PIL import ImageTk

        self.tk, self.ImageTk = tk, ImageTk
        self.ble = ble
        self.offscreen = offscreen
        self.lock = lock
        self.started = time.time()
        self._fg_before = u32.GetForegroundWindow()   # Tk при создании окна забирает фокус — потом вернём
        self.root = tk.Tk()
        # ошибка в обработчике Tk под pythonw показала бы диалог — пишем её в журнал
        self.root.report_callback_exception = lambda *exc: logging.error("tk callback", exc_info=exc)
        self.root.withdraw()
        self.root.overrideredirect(True)
        self.root.configure(bg="#%02x%02x%02x" % BG)
        self.label = tk.Label(self.root, bd=0, highlightthickness=0, bg="#%02x%02x%02x" % BG)
        self.label.pack()
        self.photo = None
        self.size = (0, 0)
        self.hwnd = None
        self.tray = None
        self.menu = tk.Menu(self.root, tearoff=0)
        self.menu.add_command(label="Обзор", command=lambda: self.open_window("overview"))
        self.menu.add_command(label="Отключения света", command=lambda: self.open_window("outages"))
        self.menu.add_command(label="Потребление", command=lambda: self.open_window("usage"))
        self.menu.add_command(label="Настройки", command=lambda: self.open_window("settings"))
        self.menu.add_separator()
        self.menu.add_command(label="Отключиться от станции", command=self.toggle_pause)
        self.menu.add_command(label="Переподключить", command=self.reconnect)
        self.menu.add_command(label="Закрыть полоску", command=self.quit)
        self.label.bind("<Button-3>", self.popup)
        self.label.bind("<Button-1>", lambda e: self.open_window("overview"))
        self.label.bind("<Enter>", self.hover_on)
        self.label.bind("<Leave>", self.hover_off)
        self.last_img = None
        self.last_reading = None
        self.bg = BG
        self.edge = 0                 # высота светлой кромки панели задач сверху, px — её не закрываем
        self._look_candidate = None
        self._win_spawned = 0.0
        self._dumped = 0.0
        self._auto_cancel = False

        from gendome import ui
        self.ui = ui
        self.settings = Settings.load()
        self.tracker = Tracker() if ble else None
        self.toasts = ui.Toasts(self.root, lambda: self.metrics()[1])
        self.tooltip = ui.Tooltip(self.root, lambda: self.metrics()[1])
        self.hovering = False
        self.hover_job = None
        self.countdown = None
        self.settings_mtime = self._settings_mtime()
        self.sched = None                 # модуль графика отключений (None — недоступен)
        self.sched_data: dict = {"days": {}}
        self.sched_mtime = -1.0
        self._sched_warned = None
        self._charge_warned = None        # на какое отключение уже сказали «не успеет зарядиться»
        self._charge_since = None
        self._tg_pending = None           # разобранный график, для которого ждём «сегодня или завтра»
        self._sched_snap = None           # (группа, {дата: отрезки}) — чтобы заметить, что график изменился
        self._margin_state = None         # что уже сказали про «хватит ли до включения» в этом отключении
        self._margin_since = None
        self._fetch_busy = False
        self._fetch_next = time.time() + 20   # когда в следующий раз заглянуть на сайт за графиком
        self._last_chat = None
        self.poller = None
        try:
            from gendome import schedule
            self.sched = schedule
        except Exception:  # noqa: BLE001
            logging.exception("schedule module")
        if ble:
            self.poller = tg.Poller(lambda: (self.settings.tg and self.settings.tg_commands,
                                             self.settings.tg_token, self.settings.tg_chat),
                                    self.tg_text, self.tg_photo, self.tg_remember)
            self.poller.start()

    # --- окно в панели задач ---
    def attach(self) -> None:
        self.root.update_idletasks()
        self.hwnd = int(self.root.wm_frame(), 16)  # внешнее окно Tk
        if self.offscreen:
            self.root.geometry(f"+{-10000}+{-10000}")
            ex = u32.GetWindowLongPtrW(self.hwnd, GWL_EXSTYLE)
            u32.SetWindowLongPtrW(self.hwnd, GWL_EXSTYLE, ex | WS_EX_TOOLWINDOW | 0x08000000)  # WS_EX_NOACTIVATE
            self.root.deiconify()
            return
        tray = u32.FindWindowW("Shell_TrayWnd", None)
        if not tray:
            return
        style = u32.GetWindowLongPtrW(self.hwnd, GWL_STYLE)
        style = (style & ~WS_POPUP) | WS_CHILD | WS_CLIPSIBLINGS
        u32.SetWindowLongPtrW(self.hwnd, GWL_STYLE, style)
        ex = u32.GetWindowLongPtrW(self.hwnd, GWL_EXSTYLE)
        # слоёное окно, как у Argus: иначе Windows 11 рисует свою панель (XAML) поверх него
        u32.SetWindowLongPtrW(self.hwnd, GWL_EXSTYLE,
                              (ex | WS_EX_TOOLWINDOW | WS_EX_LAYERED) & ~WS_EX_APPWINDOW)
        u32.SetParent(self.hwnd, tray)
        u32.SetLayeredWindowAttributes(self.hwnd, 0, 255, LWA_ALPHA)
        self.tray = tray
        self.root.deiconify()
        self.place()

    def give_focus_back(self) -> None:
        """Вернуть фокус окну, с которым человек работал до запуска полоски."""
        fg, pid = u32.GetForegroundWindow(), wintypes.DWORD()
        u32.GetWindowThreadProcessId(fg, ctypes.byref(pid))
        if pid.value == os.getpid() and self._fg_before and u32.IsWindow(self._fg_before):
            u32.SetForegroundWindow(self._fg_before)

    def anchor_right(self, tray) -> int:
        """Правая граница полоски в экранных координатах: левый край Argus, иначе области значков."""
        for cls in ("ArgusTaskbarMonitor", "TrayNotifyWnd"):
            h = u32.FindWindowExW(tray, None, cls, None)
            if h:
                return rect(h).left - 6
        return rect(tray).right - 300

    def place(self) -> None:
        if not self.tray or not self.hwnd:
            return
        tr = rect(self.tray)
        w, h = self.size
        if not w:
            return
        offset = round(max(0, int(self.settings.offset_x)) * self.metrics()[1])
        x = max(0, self.anchor_right(self.tray) - w - tr.left - offset)
        y = self.edge + max(0, ((tr.bottom - tr.top) - self.edge - h) // 2)
        u32.SetWindowPos(self.hwnd, HWND_TOP, x, y, w, h,
                         SWP_NOACTIVATE | SWP_SHOWWINDOW | SWP_FRAMECHANGED)

    def sample_taskbar(self) -> None:
        """Как выглядит панель задач рядом с полоской: цвет фона (тёмная, светлая, цветная) и кромка сверху.

        Полоска рисуется этим цветом и не закрывает кромку — иначе видно «вставленный прямоугольник».
        """
        if not self.tray or not self.hwnd or not self.size[0]:
            return
        from gendome.gdi_text import grab
        tr, b = rect(self.tray), rect(self.hwnd)
        scale = self.metrics()[1]
        step, rows = round(3 * scale), round(3 * scale)      # rows строк сверху — кромка, строка rows — фон
        x0 = b.left - step * 5
        if x0 < tr.left or tr.bottom - tr.top < rows * 4:
            return
        for x in (x0, b.left - 1):                           # поверх панели что-то другое (игра на весь экран)
            if u32.GetAncestor(u32.WindowFromPoint(wintypes.POINT(x, tr.top + rows)), 2) != self.tray:
                return
        img = grab(x0, tr.top, b.left - x0, rows + 1)
        xs = [img.width - step * k for k in range(1, 6)]

        def major(y):
            seen: dict = {}
            for x in xs:
                c = img.getpixel((x, y))
                seen[c] = seen.get(c, 0) + 1
            c = max(seen, key=seen.get)
            return c if seen[c] >= 3 else None               # пёстро — под точками значок, а не панель

        color = major(rows)
        if color is None:
            return
        edge = 0
        for y in range(rows):
            c = major(y)
            if c is None:
                return
            if c == color:
                break
            edge = y + 1
        else:
            edge = 0                                         # сверху не тонкая кромка, а что-то иное
        look = (color, edge)
        if look != (self.bg, self.edge) and look == self._look_candidate:   # дважды подряд — меняем
            self.bg, self.edge = look
            hexc = "#%02x%02x%02x" % color
            self.root.configure(bg=hexc)
            self.label.configure(bg=hexc)
            if self.last_reading is not None:
                self.size = (0, 0)
                self.draw(self.last_reading)
        self._look_candidate = look

    def restart(self, reason: str = "explorer") -> None:
        """Запустить полоску заново: Проводник перезапустился и унёс её окно, либо поставлено обновление."""
        if reason == "explorer":
            logging.warning("strip window is gone (explorer restarted) — starting again")
        try:
            if self.tracker:
                self.tracker.close()
        except Exception:  # noqa: BLE001
            logging.exception("close")
        if self.lock:
            self.lock.close()
        subprocess.Popen([sys.executable, str(ROOT / "gendome_bar.pyw"), "--restart"], cwd=str(ROOT))
        logging.shutdown()
        os._exit(0)

    def watchdog(self) -> None:
        """Проводник перезапустился или Argus сдвинулся — встраиваемся заново."""
        try:
            if self.hwnd and not self.offscreen and not u32.IsWindow(self.hwnd) and time.time() - self.started > 20:
                self.restart()
            tray = u32.FindWindowW("Shell_TrayWnd", None)
            if tray and (tray != self.tray or u32.GetParent(self.hwnd) != tray):
                self.attach()
            else:
                self.place()
            self.sample_taskbar()
        except Exception:  # noqa: BLE001
            logging.exception("watchdog")
        finally:
            self.root.after(3000, self.watchdog)

    # --- содержимое ---
    def metrics(self) -> tuple[int, float]:
        """Высота панели задач в пикселях и масштаб экрана (1.5 при 150 %)."""
        tray = self.tray or u32.FindWindowW("Shell_TrayWnd", None)
        if tray:
            r = rect(tray)
            scale = (u32.GetDpiForWindow(tray) or 96) / 96
            return max(24, r.bottom - r.top), scale
        return 48, 1.0

    def draw(self, reading: Reading) -> None:
        h, scale = self.metrics()
        img = render(reading, height=h, scale=scale, bg=self.bg)
        if 0 < self.edge < h // 4:
            img = img.crop((0, self.edge, img.width, h))     # кромку панели задач оставляем видимой
        self.last_img = img
        self.last_reading = reading
        self.photo = self.ImageTk.PhotoImage(img)
        self.label.configure(image=self.photo)
        if img.size != self.size:
            self.size = img.size
            self.place()

    def tick(self) -> None:
        try:
            self.check_files()
            if self.ble:
                r = self.ble.reading()
                self.track(r)
                self.enrich(r)
                self.draw(r)
                self.dump_regs(r)
                self.schedule_warning(r)
                self.margin_warning(r)
                self.charge_warning(r)
                self.daily_summary()
                self.monthly_summary()
                self.weekly_summary()
                if self.hovering:
                    self.show_tooltip(r)
                self.schedule_fetch()
        except Exception:  # noqa: BLE001 — одна ошибка не должна навсегда остановить обновление
            logging.exception("tick")
        finally:
            self.root.after(2000, self.tick)

    def track(self, r: Reading) -> None:
        try:
            regs = dict(self.ble.station.regs)
            for e in self.tracker.feed(r, self.ble.station.updated_at, self.settings, regs=regs):
                self.on_event(e)
            if self.countdown is None and self.tracker.need_hibernate(r, self.settings):
                self.start_hibernate(r)
            elif self.countdown is not None and self.tracker.grid:
                self._auto_cancel = True             # свет дали во время отсчёта
                try:
                    self.countdown.cancel()
                finally:
                    self._auto_cancel = False
        except Exception:  # noqa: BLE001 — уведомления не должны ронять полоску
            logging.exception("events")

    def enrich(self, r: Reading) -> Reading:
        """Дополнить показания своим прогнозом и графиком отключений."""
        if not r.online or not self.tracker:
            return r
        r.left_min = self.tracker.left_minutes(r.soc)
        avg = self.tracker.avg_out()
        r.avg_w = round(avg) if avg else None
        group = self.settings.group
        if group and self.sched:
            try:
                now = dt.datetime.now()
                if r.grid is False:
                    cur = self.sched.current_off(group, now, self.sched_data)
                    r.back_at = cur[1] if cur else None
                    if r.back_at and r.left_min is not None:
                        r.margin_min = round(r.left_min - (r.back_at - now).total_seconds() / 60)
                else:
                    r.next_off = self.sched.next_off(group, now, self.sched_data)
                    if r.next_off:
                        cur = self.sched.current_off(group, r.next_off + dt.timedelta(minutes=1), self.sched_data)
                        r.off_end = cur[1] if cur else None
                    if r.next_off and r.off_end:
                        plan = self.tracker.charge_plan(
                            r.soc, r.charging, r.minutes, (r.next_off - now).total_seconds() / 60,
                            (r.off_end - r.next_off).total_seconds() / 60)
                        if plan:
                            r.off_soc, r.charge_margin = plan
            except Exception:  # noqa: BLE001
                logging.exception("schedule")
        return r

    def current(self) -> Reading:
        return self.enrich(self.ble.reading())

    def quiet_now(self) -> bool:
        """Идут ли «тихие часы» Telegram."""
        s = self.settings
        if not s.tg_quiet:
            return False
        a, b, h = int(s.tg_quiet_from) % 24, int(s.tg_quiet_to) % 24, dt.datetime.now().hour
        return a <= h < b if a < b else (h >= a or h < b) if a != b else False

    def notify(self, title: str, text: str, accent, icon: str, tg_icon: str, seconds: float | None = 15,
               warn: bool = True, important: bool = False, send_tg: bool = True) -> None:
        """Всплывашка + звук + Telegram — по настройкам. В тихие часы в Telegram со звуком идёт только важное."""
        s = self.settings
        if s.notify:
            self.toasts.show(title, text, accent, icon, seconds=seconds)
            if s.sound:
                self.ui.beep(warn)
        if send_tg and s.tg and s.tg_token and s.tg_chat:
            tg.send_async(s.tg_token, s.tg_chat, f"{tg_icon} {title}\n{text}",
                          silent=not important and self.quiet_now())

    # --- график с сайта и его изменения ---
    def schedule_fetch(self) -> None:
        """Раз в полчаса забрать график с сайта (в отдельном потоке; файл графика перечитается сам)."""
        src = self.settings.sched_source
        if not src or not self.sched or self._fetch_busy or time.time() < self._fetch_next:
            return
        self._fetch_busy = True

        def work():
            period = 600
            try:
                from gendome import dtek
                res = dtek.update(src, force=True)
                if res["ok"]:
                    period = dtek.PERIOD
                    if res["days"]:
                        logging.info("schedule from site: %s (updated %s)", ", ".join(res["days"]), res["updated"])
                else:
                    logging.warning("schedule from site: %s", res["error"])
            except Exception:  # noqa: BLE001
                logging.exception("schedule fetch")
            finally:
                self._fetch_next = time.time() + period
                self._fetch_busy = False

        threading.Thread(target=work, daemon=True).start()

    def card_groups(self) -> list[str]:
        return report.card_groups(self.settings.group, self.settings.sched_groups)

    def schedule_snapshot(self) -> tuple:
        """(группы, {группа: {дата: отрезки}}) на сегодня и завтра — своя группа и группы для картинки."""
        groups, today = tuple(self.card_groups()), dt.date.today()
        snap = {}
        if self.sched:
            for g in groups:
                snap[g] = {day.isoformat(): self.sched.intervals(g, day, self.sched_data)
                           for day in (today, today + dt.timedelta(days=1))}
        return groups, snap

    def schedule_changed(self) -> None:
        """График перечитан: если на сегодня или завтра он стал другим — сказать об этом (своя группа — всплывашкой),
        а в Telegram прислать картинку-таблицу по всем группам из настроек."""
        old, new = self._sched_snap, self.schedule_snapshot()
        self._sched_snap = new
        if old is None or old[0] != new[0] or not new[0]:
            return
        s = self.settings
        card = s.tg_sched_card and s.tg and s.tg_token and s.tg_chat
        notes = []
        for g in new[0]:
            for title, text in self.schedule_diff(g, old[1].get(g) or {}, new[1][g]):
                notes.append(text)
                if g == s.group:
                    self.notify(title, text, self.ui.AMBER, "bolt", "📅", warn=False, send_tg=not card)
        if notes and card:
            try:
                png = report.schedule_png(list(new[0]))
            except Exception:  # noqa: BLE001
                logging.exception("schedule card")
                png = None
            if png:
                title = "📅 График изменился" if any("\nБыло:" in t for t in notes) else "📅 Появился график"
                tg.send_photo_async(s.tg_token, s.tg_chat, png, title + "\n" + "\n".join(notes),
                                    silent=self.quiet_now())
            else:
                tg.send_async(s.tg_token, s.tg_chat, "📅 График изменился\n" + "\n".join(notes),
                              silent=self.quiet_now())

    def schedule_diff(self, group: str, old: dict, new: dict) -> list[tuple[str, str]]:
        """Что поменялось в графике группы с сайта: [(заголовок, текст)]."""
        out = []
        today = dt.date.today()
        for date, iv in new.items():
            if iv is None or date not in old and (self.sched_data["days"].get(date) or {}).get("source") != "dtek":
                continue
            was = old.get(date)
            if date == today.isoformat():             # сегодня важно только то, что ещё впереди
                nm = dt.datetime.now().hour * 60 + dt.datetime.now().minute
                iv = [x for x in iv if x[1] > nm]
                was = [x for x in was if x[1] > nm] if was is not None else None
                if not iv and not was:
                    continue
            if iv == was:
                continue
            if (self.sched_data["days"].get(date) or {}).get("source") != "dtek":
                continue                              # загрузил сам (окно, бот) — ему уже ответили
            name = report.day_name(dt.date.fromisoformat(date), today)
            text = f"{name.capitalize()}, группа {group}: {self.sched.fmt_intervals(iv)}"
            if was is not None:
                text += f"\nБыло: {self.sched.fmt_intervals(was)}"
            logging.info("schedule changed: %s", text.replace("\n", " | "))
            out.append(("График изменился" if was is not None else "Появился график отключений", text))
        return out

    def margin_warning(self, r: Reading) -> None:
        """Без света: один раз сказать, если заряда перестало хватать до включения по графику (и если снова хватает)."""
        if r.grid is not False or r.margin_min is None:
            if r.grid is not False:
                self._margin_state = self._margin_since = None
            return
        want = "short" if r.margin_min < 0 else "ok" if r.margin_min >= 20 else self._margin_state
        if want == self._margin_state or want is None:
            self._margin_since = None
            return
        now = time.time()
        if self._margin_since is None:
            self._margin_since = now
        if now - self._margin_since < 180:            # держится три минуты — не разовый скачок нагрузки
            return
        first, self._margin_state, self._margin_since = self._margin_state is None, want, None
        if want == "short":
            end = dt.datetime.now() + dt.timedelta(minutes=r.left_min or 0)
            self.notify("Заряда не хватит до включения",
                        f"Свет по графику дадут в {r.back_at:%H:%M}, а заряда ({r.soc} %) хватит до {end:%H:%M} "
                        f"при нагрузке {r.avg_w} W. Отключи лишнее.", self.ui.RED, "battery", "⚠️", seconds=None,
                        important=True)
        elif not first:
            self.notify("Заряда снова хватает", f"До включения в {r.back_at:%H:%M} хватит, запас "
                        f"{report.fmt_minutes(r.margin_min)}.", self.ui.GREEN, "battery", "✅", warn=False)

    def charge_warning(self, r: Reading) -> None:
        """Свет есть: один раз на каждое отключение по графику сказать, если к нему не успеет набраться
        заряд на всё отключение. Считаем за 4 часа до него; нехватка должна продержаться 3 минуты."""
        if r.grid is not True or not r.next_off or r.charge_margin is None or r.off_soc is None:
            self._charge_since = None
            return
        left = (r.next_off - dt.datetime.now()).total_seconds() / 60
        if not 0 < left <= 240 or self._charge_warned == r.next_off or r.charge_margin >= 0:
            self._charge_since = None
            return
        now = time.time()
        if self._charge_since is None:
            self._charge_since = now
        if now - self._charge_since < 180:
            return
        self._charge_warned, self._charge_since = r.next_off, None
        end = r.next_off + dt.timedelta(minutes=r.charge_margin + (r.off_end - r.next_off).total_seconds() / 60)
        logging.info("charge warning: %s%% by %s, short %s min", r.off_soc, r.next_off, -r.charge_margin)
        self.notify("Не успеет зарядиться",
                    f"По графику свет выключат в {r.next_off:%H:%M} до {r.off_end:%H:%M}. К этому времени будет "
                    f"около {r.off_soc} % — при нагрузке {r.avg_w} W хватит до {end:%H:%M}, на "
                    f"{report.fmt_minutes(-r.charge_margin)} меньше нужного.", self.ui.AMBER, "battery", "🔌",
                    seconds=None)

    def weekly_summary(self) -> None:
        """Итоги прошлой недели в Telegram — в понедельник (или позже, если ПК был выключен), после 10 утра."""
        s = self.settings
        if not (s.tg and s.tg_weekly and s.tg_token and s.tg_chat):
            return
        now = dt.datetime.now()
        if now.weekday() == 0 and now.hour < 10:
            return
        prev = report.week_start(now.date()) - dt.timedelta(days=7)
        mark = ROOT / "data" / "weekly_sent.txt"
        try:
            seen = mark.read_text(encoding="utf-8").strip()
        except OSError:
            seen = None
        if seen == prev.isoformat():
            return
        try:
            mark.write_text(prev.isoformat(), encoding="utf-8")
        except OSError:
            return
        if seen is None:                              # первый запуск — прошлую неделю программа не видела
            return
        st = report.week_stats(prev, s.group)
        if not st:
            return
        before = report.week_stats(prev - dt.timedelta(days=7), s.group)
        tg.send_async(s.tg_token, s.tg_chat, "📆 " + report.week_text(st, before), silent=self.quiet_now())

    def monthly_summary(self) -> None:
        """Отчёт за прошлый месяц в Telegram — первого числа (или позже, если ПК был выключен), после 10 утра."""
        s = self.settings
        if not (s.tg and s.tg_monthly and s.tg_token and s.tg_chat):
            return
        now = dt.datetime.now()
        if now.hour < 10:
            return
        prev = (now.date().replace(day=1) - dt.timedelta(days=1))
        key = f"{prev.year}-{prev.month:02d}"
        mark = ROOT / "data" / "monthly_sent.txt"
        try:
            seen = mark.read_text(encoding="utf-8").strip()
        except OSError:
            seen = None
        if seen == key:
            return
        try:
            mark.write_text(key, encoding="utf-8")
        except OSError:
            return
        if seen is None:                              # первый запуск — прошлый месяц программа не видела
            return
        tg.send_async(s.tg_token, s.tg_chat, "🗓 Отчёт за месяц\n" + report.month_text(prev.year, prev.month,
                                                                                         float(s.tariff)),
                      silent=self.quiet_now())

    def schedule_warning(self, r: Reading) -> None:
        """«Через полчаса отключат по графику» — один раз на каждое отключение."""
        warn = int(self.settings.sched_warn)
        if warn <= 0 or not r.next_off or r.grid is not True:
            return
        left = (r.next_off - dt.datetime.now()).total_seconds() / 60
        if 0 < left <= warn and self._sched_warned != r.next_off:
            self._sched_warned = r.next_off
            cur = self.sched.current_off(self.settings.group, r.next_off + dt.timedelta(minutes=1), self.sched_data)
            span = f"{cur[0]:%H:%M}–{cur[1]:%H:%M}" if cur else f"с {r.next_off:%H:%M}"
            tail = f" Заряд {r.soc} %" + (f", хватит на {report.fmt_minutes(r.left_min)}." if r.left_min else ".")
            logging.info("schedule warning: %s", span)
            self.notify("Скоро отключат свет", f"По графику {span} — через {max(1, round(left))} мин.{tail}",
                        self.ui.AMBER, "bolt", "⏳")

    def daily_summary(self) -> None:
        """Сводка за день в Telegram — один раз после заданного часа."""
        s = self.settings
        if not (s.tg and s.tg_daily and s.tg_token and s.tg_chat):
            return
        now = dt.datetime.now()
        if now.hour < int(s.tg_daily_hour):
            return
        mark = ROOT / "data" / "daily_sent.txt"
        today = now.date().isoformat()
        try:
            if mark.read_text(encoding="utf-8").strip() == today:
                return
        except OSError:
            pass
        try:
            mark.write_text(today, encoding="utf-8")
        except OSError:
            return                                   # не смогли отметить — не шлём, иначе повторялось бы
        text = report.day_text(now.date(), float(s.tariff))
        if s.group and self.sched:
            iv = self.sched.intervals(s.group, now.date() + dt.timedelta(days=1), self.sched_data)
            if iv is not None:
                text += f"\nЗавтра по графику: {self.sched.fmt_intervals(iv)}"
        tg.send_async(s.tg_token, s.tg_chat, "📊 " + text)

    # --- бот в Telegram: команды и картинка графика (вызывается из потока опроса) ---
    def tg_remember(self, chat: str, name: str) -> None:
        if (chat, name) != self._last_chat:
            self._last_chat = (chat, name)
            try:
                (ROOT / "data" / "tg_last_chat.json").write_text(json.dumps([chat, name]), encoding="utf-8")
            except OSError:
                pass

    def tg_text(self, text: str):
        cmd = text.lower().split("@")[0].strip()
        s = self.settings
        if self._tg_pending and cmd in ("сегодня", "завтра"):
            res, self._tg_pending = self._tg_pending, None
            day = dt.date.today() + dt.timedelta(days=cmd == "завтра")
            return self.save_schedule(res, day.isoformat())
        cmd = cmd.lstrip("🔋📅📊📈🗓🔌📆 ").strip()
        if cmd in ("/start", "/help", "помощь"):
            return "Привет! Я слежу за станцией. " + report.HELP
        if cmd in ("/graph", "заряд за сутки", "график заряда"):
            png = report.graph_png(24)
            return (png, "") if png else "Пока нет точек для графика — они копятся раз в минуту."
        if cmd in ("/month", "месяц"):
            today = dt.date.today()
            return report.month_text(today.year, today.month, float(s.tariff), partial=True)
        if cmd in ("/week", "неделя"):
            mon = report.week_start(dt.date.today())
            cur, prev = report.week_stats(mon, s.group), report.week_stats(mon - dt.timedelta(days=7), s.group)
            parts = [report.week_text(cur, title="Эта неделя (идёт)")] if cur else []
            if prev:
                parts.append(report.week_text(prev, report.week_stats(mon - dt.timedelta(days=14), s.group)))
            return "\n\n".join(parts) or "Наблюдений за неделю пока нет."
        if cmd in ("/loads", "включения"):
            return report.loads_text(dt.date.today(), self.tracker.loads.current() if self.tracker else None)
        if cmd in ("/status", "статус", "/s"):
            r = self.current()
            o = self.tracker.outage if self.tracker else None
            return report.status_text(r, dict(self.ble.station.regs), o["start"] if o else None)
        if cmd in ("/today", "сегодня", "/day"):
            return report.day_text(dt.date.today(), float(s.tariff))
        if cmd in ("/schedule", "/grafik", "график"):
            text = report.schedule_text(s.group)
            groups = self.card_groups()
            png = report.schedule_png(groups) if s.tg_sched_card and groups else None
            return (png, text if s.group else "") if png else text
        return report.HELP

    def tg_photo(self, data: bytes, caption: str) -> str:
        if not self.sched:
            return "В этой версии разбор графика недоступен."
        try:
            res = self.sched.parse_image(data)
        except ValueError as e:
            return f"Не разобрал картинку: {e}"
        except Exception:  # noqa: BLE001
            logging.exception("schedule image")
            return "Не получилось разобрать картинку."
        if not res.get("date"):
            self._tg_pending = res
            return "График разобрал, но не понял, на какой он день. Ответь одним словом: сегодня или завтра."
        return self.save_schedule(res, res["date"])

    def save_schedule(self, res: dict, date: str) -> str:
        self.sched.save_day(date, res["groups"], res.get("updated"), "telegram")
        day = dt.date.fromisoformat(date)
        group = self.settings.group
        logging.info("schedule saved for %s (telegram)", date)
        if not group:
            return f"Запомнил график на {report.day_name(day)}. Группа не выбрана — укажи её в настройках окна станции."
        iv = self.sched.intervals(group, day) or []
        return f"Запомнил график на {report.day_name(day)}. Группа {group}: {self.sched.fmt_intervals(iv)}"

    # --- связь с окном станции (отдельный процесс) через файлы в data/ ---
    @staticmethod
    def _settings_mtime() -> float:
        from gendome.events import SETTINGS
        try:
            return SETTINGS.stat().st_mtime
        except OSError:
            return 0.0

    def check_files(self) -> None:
        m = self._settings_mtime()
        if m != self.settings_mtime:
            self.settings_mtime = m
            was_off = self.settings.ble_off
            self.settings = Settings.load(fallback=self.settings)   # не прочиталось — остаёмся на прежних
            logging.info("settings reloaded")
            if self.settings.ble_off != was_off:
                self.apply_pause()
            self.place()
        if self.sched:
            try:
                m = self.sched.path().stat().st_mtime
            except (OSError, AttributeError):
                m = 0.0
            if m != self.sched_mtime:
                self.sched_mtime = m
                self.sched_data = self.sched.load()
                self.schedule_changed()
        if (ROOT / "data" / "restart.txt").exists():     # окно станции поставило обновление
            try:
                (ROOT / "data" / "restart.txt").unlink()
            except OSError:
                pass
            else:
                logging.info("restart requested (update)")
                self.restart(reason="update")
        demo = ROOT / "data" / "demo_toast.txt"
        if demo.exists():
            try:
                demo.unlink()
            except OSError:
                return                               # файл занят — покажем на следующем круге
            self.toasts.show("Свет пропал", "Так будет выглядеть уведомление. Станция на батарее: 87 %, "
                             "хватит примерно на 9 ч 40 м", self.ui.AMBER, "bolt", seconds=8)
            if self.settings.sound:
                self.ui.beep(True)

    # --- уведомления и защита ПК ---
    def on_event(self, e: Event) -> None:
        title, text = event_text(e)
        logging.info("event %s: %s", title, text)
        if self.ble:                                 # для разбора: какие регистры были в момент события
            g = self.ble.station.regs.get
            logging.info("regs at event: %s", {k: g(k) for k in (24, 42, 53, 80, 82, 165, 166, 380, 381)})
        if e.kind == "grid_off" and self.settings.group and self.sched:
            try:
                cur = self.sched.current_off(self.settings.group, dt.datetime.now() + dt.timedelta(minutes=10),
                                             self.sched_data)
                if cur:
                    text += f". По графику свет дадут около {cur[1]:%H:%M}"
                    left = self.tracker.left_minutes(e.soc) if self.tracker else None
                    if left is not None:
                        m = round(left - (cur[1] - dt.datetime.now()).total_seconds() / 60)
                        text += ". " + report.margin_text(m)
            except Exception:  # noqa: BLE001
                logging.exception("schedule")
        ui = self.ui
        accent = {"grid_off": ui.AMBER, "grid_on": ui.GREEN, "low": ui.RED, "alert": ui.RED}.get(e.kind, ui.TEXT)
        icon = {"low": "battery", "alert": "info"}.get(e.kind, "bolt")
        mark = {"grid_off": "🔌❌", "grid_on": "🔌✅", "low": "🪫", "alert": "⚠️"}.get(e.kind, "")
        self.notify(title, text, accent, icon, mark, seconds=None if e.kind in ("low", "alert") else 15,
                    warn=e.kind != "grid_on", important=e.kind in ("low", "alert", "hibernate"))
        if e.kind in ("grid_off", "grid_on"):
            self.run_actions(e.kind == "grid_off")
        if e.kind == "grid_on":
            self.wear_check()

    def wear_check(self) -> None:
        """После отключения появился новый замер ёмкости — сказать один раз, если она упала ниже 80/70/60 %
        от первых замеров."""
        try:
            from gendome.events import battery_health, wear_level
            level = wear_level()
            mark = ROOT / "data" / "wear_warned.txt"
            try:
                said = int(mark.read_text(encoding="utf-8").strip() or 101)
            except (OSError, ValueError):
                said = 101
            if level is None or level >= said:
                return
            mark.write_text(str(level), encoding="utf-8")
            h = battery_health()
            logging.info("battery wear: %s", h)
            self.notify("Батарея держит меньше",
                        f"По замерам ёмкость упала до {h['pct']} % от первых: было около {report.num(h['first_kwh'], 2)} "
                        f"кВт·ч на полный заряд, сейчас {report.num(h['last_kwh'], 2)}. Бывает и от холода или "
                        f"очень малой нагрузки — посмотри замеры во вкладке «Батарея».", self.ui.AMBER, "battery", "🔋",
                        seconds=None)
        except Exception:  # noqa: BLE001
            logging.exception("wear")

    def run_actions(self, off: bool) -> None:
        """Экономия без света (режим питания, яркость, закрытие программ, своя команда) — в отдельном потоке."""
        s = self.settings

        def work():
            try:
                from gendome import actions
                for line in (actions.apply(s) if off else actions.restore(s)):
                    logging.info("action: %s", line)
            except Exception:  # noqa: BLE001
                logging.exception("actions")

        threading.Thread(target=work, daemon=True).start()

    def start_hibernate(self, r: Reading) -> None:
        logging.info("hibernate countdown at %s%%", r.soc)
        if self.settings.sound:
            self.ui.beep(True)

        def go():
            self.countdown = None
            self.tracker.mark_hibernate()
            s = self.settings
            title, text = event_text(Event("hibernate", r.soc))
            logging.info("hibernate now")
            if s.tg and s.tg_token and s.tg_chat:
                tg.send(s.tg_token, s.tg_chat, f"💤 {title}\n{text}", timeout=5)   # до ухода в сон, ждём недолго
            suspend = ctypes.windll.powrprof.SetSuspendState
            suspend.restype = ctypes.c_ubyte         # BOOLEAN: один байт, иначе «успех» читается из мусора
            suspend.argtypes = [ctypes.c_ubyte] * 3
            t0 = time.time()
            ok = suspend(1, 0, 0)
            if not ok and time.time() - t0 < 20:     # вернулось сразу: гибернация выключена в системе
                logging.warning("hibernate failed, trying sleep")
                suspend(0, 0, 0)

        def cancel():
            self.countdown = None
            if self._auto_cancel:
                logging.info("hibernate cancelled: power is back")
                return
            self.tracker.mark_hibernate()   # отменил человек — до следующего отключения не повторяем
            logging.info("hibernate cancelled")

        self.countdown = self.toasts.countdown(self.settings.hibernate_delay, r.soc, go, cancel)

    # --- подсказка при наведении ---
    def hover_on(self, _e=None) -> None:
        self.hovering = True
        if self.hover_job is None:
            self.hover_job = self.root.after(500, self._hover_show)

    def _hover_show(self) -> None:
        self.hover_job = None
        if self.hovering and self.ble:
            self.show_tooltip(self.current())

    def hover_off(self, _e=None) -> None:
        self.hovering = False
        if self.hover_job is not None:
            self.root.after_cancel(self.hover_job)
            self.hover_job = None
        self.tooltip.hide()

    def show_tooltip(self, r: Reading) -> None:
        st = self.ble.station
        b = rect(self.hwnd)
        head, soc, state, color, rows = tooltip_content(dict(st.regs), r, st.updated_at, self.ui)
        self.tooltip.show(head, soc, state, color, rows, (b.left, b.top, b.right, b.bottom))

    # --- окно станции (WebView2, отдельный процесс) ---
    def open_window(self, tab: str) -> None:
        self.hover_off()
        from gendome import webapp
        h = webapp.find_window()
        if h:
            webapp.focus_window(h, tab)
            return
        if time.time() - self._win_spawned < 4:      # окно ещё открывается — второй щелчок не плодит второе
            return
        self._win_spawned = time.time()
        subprocess.Popen([sys.executable, str(ROOT / "gendome_bar.pyw"), "--window", tab], cwd=str(ROOT))

    def dump_regs(self, r: Reading | None = None) -> None:
        """Последние регистры и свой прогноз в data/regs.json — их читает окно станции."""
        st = self.ble.station
        if st.updated_at and st.updated_at != self._dumped:
            self._dumped = st.updated_at
            from gendome.events import write_atomic
            extra = {}
            if r is not None and self.tracker:
                extra = {"left_min": r.left_min, "avg_w": r.avg_w, "whpp": round(self.tracker.whpp, 2),
                         "whpp_n": self.tracker.whpp_n,
                         "margin_min": r.margin_min, "loads": self.tracker.loads.current(),
                         "next_off": r.next_off.timestamp() if r.next_off else None,
                         "back_at": r.back_at.timestamp() if r.back_at else None,
                         "off_end": r.off_end.timestamp() if r.off_end else None,
                         "off_soc": r.off_soc, "charge_margin": r.charge_margin}
            try:
                write_atomic(ROOT / "data" / "regs.json",
                             json.dumps({"t": st.updated_at, "regs": dict(sorted(dict(st.regs).items())),
                                         "extra": extra}))
            except OSError as e:
                logging.warning("regs.json: %s", e)

    def popup(self, e) -> None:
        off = self.settings.ble_off
        self.menu.entryconfigure(self.menu.index("Переподключить") - 1,
                                 label="Подключиться к станции" if off else "Отключиться от станции")
        self.menu.entryconfigure(self.menu.index("Переподключить"), state="disabled" if off else "normal")
        try:
            self.menu.tk_popup(e.x_root, e.y_root)
        finally:
            self.menu.grab_release()

    def reconnect(self) -> None:
        if self.ble:
            self.ble.reconnect()

    def toggle_pause(self) -> None:
        """Отключиться от станции (чтобы подключился телефон) или подключиться снова; запоминается в настройках."""
        s = Settings.load(fallback=self.settings)
        s.ble_off = not self.settings.ble_off
        s.save()
        self.settings = s
        self.settings_mtime = self._settings_mtime()
        self.apply_pause()

    def apply_pause(self) -> None:
        if self.ble:
            logging.info("ble %s by user", "paused" if self.settings.ble_off else "resumed")
            self.ble.set_paused(self.settings.ble_off)

    def quit(self) -> None:
        try:
            if self.tracker:
                self.tracker.close()
        except Exception:  # noqa: BLE001
            logging.exception("close")
        if self.ble:
            self.ble.stop()
        self.root.destroy()

    def run(self) -> None:
        self.draw(Reading(status="Запуск…"))
        self.attach()
        self.give_focus_back()
        self.root.after(500, self.tick)
        self.root.after(800, self.watchdog)
        self.root.after(1600, self.sample_taskbar_safe)     # вид панели задач — сразу, не через 6 секунд
        self.root.mainloop()

    def sample_taskbar_safe(self) -> None:
        try:
            self.sample_taskbar()
        except Exception:  # noqa: BLE001
            logging.exception("sample_taskbar")


def selftest(out: Path) -> None:
    out.mkdir(parents=True, exist_ok=True)
    bar = Bar(None, offscreen=True)
    states = {
        "discharge": Reading(soc=97, input_w=0, output_w=206, minutes=616, online=True),
        "charge": Reading(soc=43, input_w=1480, output_w=35, minutes=78, charging=True, online=True),
        "offline": Reading(status="нет связи"),
    }
    bar.draw(states["discharge"])
    bar.attach()
    bar.give_focus_back()
    for name, r in states.items():
        bar.draw(r)
        bar.root.update()
        bar.last_img.save(out / f"bar_{name}.png")
    print("selftest ok, hwnd", bar.hwnd, "size", bar.size, "tk scaling", bar.root.tk.call("tk", "scaling"))

    # всплывашки и подсказка — настоящие окна, но за пределами экрана; картинки сохраняем напрямую
    from gendome import ui
    fg_before = u32.GetForegroundWindow()
    bar.toasts.area = (-12000, -12000, -9000, -9000)
    bar.toasts.show("Свет пропал", "Станция на батарее: 81 %, хватит примерно на 9 ч 40 м", ui.AMBER, "bolt", 12)
    bar.toasts.countdown(60, 9, lambda: print("GO!?"), lambda: None)
    regs = {80: 81, 83: 5460, 82: 12257, 42: 1750, 106: 0, 81: 300, 86: 320, 87: 290, 33: 470,
            380: 21030, 381: 50, **{k: 3405 + k % 5 for k in range(64, 80)}}
    rd = Reading(soc=81, input_w=1503, output_w=175, minutes=31, charging=True, online=True, grid=True)
    tc = tooltip_content(regs, rd, time.time() - 4, ui)
    bar.tooltip.show(*tc, (-9000, -8000, -8600, -7930))
    for _ in range(15):
        bar.root.update()
        time.sleep(0.05)
    fg_after = u32.GetForegroundWindow()
    mine = wintypes.DWORD()
    u32.GetWindowThreadProcessId(fg_after, ctypes.byref(mine))
    print("foreground unchanged:", fg_after == fg_before, "| taken by selftest:", mine.value == os.getpid())
    for name, c in (("toast", bar.toasts.items[0]), ("countdown", bar.toasts.items[1]),
                    ("tooltip", bar.tooltip.card)):
        c.render(None)[0].save(out / f"win_{name}.png")
        r = rect(ui.hwnd_of(c.win))
        print(name, "window", (r.left, r.top, r.right - r.left, r.bottom - r.top), "image", c.size)
    bar.root.destroy()


def tooltip_content(regs: dict, r: Reading, updated_at: float, ui):
    """Шапка подсказки (заряд и состояние света) и строки подробностей."""
    rows = [(k, v) for k, v in details(regs, r, updated_at) if k not in ("Свет",)]
    if not r.online:
        return "Станция Gendome", None, "Нет связи", ui.cards.MUTED, rows
    rows = [(k, v.split(" · ", 1)[1] if k == "Батарея" and " · " in v else v) for k, v in rows]
    if r.grid:
        v, hz = regs.get(380), regs.get(381)
        if v and hz:
            rows.insert(0, ("Сеть", f"{v / 100:.0f} В · {hz} Гц"))
        state, color = "Свет есть", ui.GREEN
    elif r.grid is False:
        state, color = "Света нет", ui.AMBER
    else:
        state, color = "—", ui.cards.MUTED
    return "Станция Gendome", r.soc, state, color, rows


def refresh_shortcut_icons() -> None:
    """Один раз: поставить свой значок ярлыкам «Станция Gendome» (на рабочем столе и в автозагрузке).

    Нужно тем, кто обновился: их ярлыки созданы старым установщиком со значком из Windows.
    """
    icon, mark = ROOT / "gendome" / "icon.ico", ROOT / "data" / "icon.done"
    try:
        if not icon.is_file() or mark.exists():
            return
        import base64
        ps = ("$sh = New-Object -ComObject WScript.Shell; "
              "foreach ($d in @([Environment]::GetFolderPath('Desktop'), [Environment]::GetFolderPath('Startup'))) { "
              "$p = Join-Path $d 'Станция Gendome.lnk'; if (Test-Path -LiteralPath $p) { $l = $sh.CreateShortcut($p); "
              f"if ($l.Arguments -like '*gendome_bar.pyw*') {{ $l.IconLocation = '{icon},0'; $l.Save() }} }} }}")
        code = base64.b64encode(ps.encode("utf-16-le")).decode()
        r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-EncodedCommand", code],
                           capture_output=True, timeout=30, creationflags=0x08000000)
        if r.returncode == 0:
            mark.write_text("1", encoding="utf-8")
            logging.info("shortcut icons updated")
    except Exception:  # noqa: BLE001 — значок ярлыка не важнее запуска
        logging.exception("shortcut icons")


def main() -> None:
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:  # noqa: BLE001
        pass
    if "--selftest" in sys.argv:
        selftest(Path(sys.argv[sys.argv.index("--selftest") + 1]))
        return
    if "--console" in sys.argv:
        console()
        return
    if "--window" in sys.argv:
        from gendome import webapp
        i = sys.argv.index("--window")
        webapp.run(sys.argv[i + 1] if i + 1 < len(sys.argv) else "overview")
        return
    restarted = "--restart" in sys.argv
    lock = single_instance(wait=10 if restarted else 0)
    if lock is None:
        if not restarted:                # полоска уже работает: повторный запуск открывает окно станции
            from gendome import webapp
            h = webapp.find_window()
            if h:
                webapp.focus_window(h, "overview")
            else:
                webapp.run("overview")
        return
    LOG.parent.mkdir(exist_ok=True)
    handler = logging.handlers.RotatingFileHandler(LOG, maxBytes=1_000_000, backupCount=1, encoding="utf-8")
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s", handlers=[handler])
    logging.info("start%s", " (after explorer restart)" if restarted else "")
    threading.Thread(target=refresh_shortcut_icons, daemon=True).start()
    ble = BleThread()
    ble.start()
    Bar(ble, lock=lock).run()


if __name__ == "__main__":
    try:
        main()
    except Exception:  # noqa: BLE001 — pythonw молчит, поэтому ошибку пишем в журнал
        import traceback
        LOG.parent.mkdir(exist_ok=True)
        with open(ROOT / "data" / "bar_error.log", "a", encoding="utf-8") as f:
            f.write(time.strftime("%F %T ") + traceback.format_exc() + "\n")
        raise
