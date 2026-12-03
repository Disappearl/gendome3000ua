"""Всплывашки и подсказка полоски (Tk-окна с картинками из cards.py, углы скругляет Windows 11)."""
from __future__ import annotations

import ctypes
import tkinter as tk
from ctypes import wintypes
from typing import Callable

from PIL import ImageTk

from . import cards  # noqa: F401 — ui.cards.MUTED и др. для полоски
from .cards import AMBER, GREEN, RED, TEXT  # noqa: F401 — цвета для полоски

u32 = ctypes.windll.user32
V = ctypes.c_void_p
u32.GetWindowLongPtrW.restype = ctypes.c_ssize_t
u32.GetWindowLongPtrW.argtypes = [V, ctypes.c_int]
u32.SetWindowLongPtrW.restype = ctypes.c_ssize_t
u32.SetWindowLongPtrW.argtypes = [V, ctypes.c_int, ctypes.c_ssize_t]
u32.GetParent.restype = V
u32.GetParent.argtypes = [V]
GWL_EXSTYLE, GWLP_HWNDPARENT = -20, -8
WS_EX_NOACTIVATE, WS_EX_TOOLWINDOW, WS_EX_APPWINDOW = 0x08000000, 0x80, 0x40000


def work_area() -> tuple[int, int, int, int]:
    r = wintypes.RECT()
    u32.SystemParametersInfoW(0x30, 0, ctypes.byref(r), 0)  # SPI_GETWORKAREA
    return r.left, r.top, r.right, r.bottom


def hwnd_of(win: tk.Misc) -> int:
    win.update_idletasks()
    return u32.GetParent(win.winfo_id()) or win.winfo_id()


def popup_style(win: tk.Toplevel) -> None:
    """Без владельца (полоска — дочернее окно панели задач), без фокуса, скруглённые углы и рамка Windows 11."""
    h = hwnd_of(win)
    u32.SetWindowLongPtrW(h, GWLP_HWNDPARENT, 0)
    ex = u32.GetWindowLongPtrW(h, GWL_EXSTYLE)
    u32.SetWindowLongPtrW(h, GWL_EXSTYLE, (ex | WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW) & ~WS_EX_APPWINDOW)
    dwm = ctypes.windll.dwmapi
    for attr, val in ((33, 2), (34, 0x003C3C3C)):   # DWMWA_WINDOW_CORNER_PREFERENCE=ROUND, BORDER_COLOR
        v = ctypes.c_int(val)
        dwm.DwmSetWindowAttribute(V(h), attr, ctypes.byref(v), 4)


def beep(warn: bool) -> None:
    try:
        import winsound
        winsound.MessageBeep(0x30 if warn else 0x40)
    except Exception:  # noqa: BLE001
        pass


class Card:
    """Окно-картинка: перерисовывается по наведению, клики по областям."""

    def __init__(self, root: tk.Tk, render: Callable[[str | None], tuple], on_click: Callable[[str | None], None]):
        self.render, self.on_click = render, on_click
        self.hover: str | None = None
        self.hits: dict = {}
        self.win = tk.Toplevel(root, bg="#262626")
        self.win.withdraw()
        self.win.overrideredirect(True)
        self.win.attributes("-topmost", True)
        self.label = tk.Label(self.win, bd=0, highlightthickness=0, bg="#262626", cursor="arrow")
        self.label.pack()
        self.label.bind("<Motion>", self._motion)
        self.label.bind("<Leave>", lambda e: self._set_hover(None))
        self.label.bind("<Button-1>", lambda e: self.on_click(self._hit(e.x, e.y)))
        self.alive = True
        self.redraw()

    def _hit(self, x, y) -> str | None:
        for k, (x0, y0, x1, y1) in self.hits.items():
            if x0 <= x <= x1 and y0 <= y <= y1:
                return k
        return None

    def _motion(self, e) -> None:
        self._set_hover(self._hit(e.x, e.y) or "card")

    def _set_hover(self, h) -> None:
        if h != self.hover and self.alive:
            self.hover = h
            self.label.configure(cursor="hand2" if h not in (None, "card") else "arrow")
            self.redraw()

    def redraw(self) -> None:
        if not self.alive:
            return
        img, self.hits = self.render(self.hover)
        self.photo = ImageTk.PhotoImage(img)
        self.label.configure(image=self.photo)
        self.size = img.size

    def destroy(self) -> None:
        if not self.alive:
            return
        self.alive = False
        try:
            self.win.destroy()
        except tk.TclError:
            pass


# ---------------------------------------------------------------- уведомления
class Toasts:
    """Всплывашки справа снизу над панелью задач: не забирают фокус, сами исчезают (наведение — пауза).

    Таймеры ставятся на главное окно (root.after): таймер, поставленный на само окошко, после его
    закрытия вызывает ошибку Tk, а pythonw показывает её диалогом.
    """

    def __init__(self, root: tk.Tk, scale: Callable[[], float]):
        self.root, self.scale = root, scale
        self.items: list[Card] = []
        self.area: tuple[int, int, int, int] | None = None   # для проверки: своя «рабочая область»

    def _add(self, card: Card) -> Card:
        popup_style(card.win)
        self.items.append(card)
        self._layout(new=card)
        card.win.deiconify()
        return card

    def _layout(self, new: Card | None = None) -> None:
        s = self.scale()
        l, t, r, b = self.area or work_area()
        y = b - round(14 * s)
        for c in reversed(self.items):
            w, h = c.size
            y -= h
            x = r - w - round(14 * s)
            c.slide_gen = getattr(c, "slide_gen", 0) + 1      # прежний въезд больше не двигает окно
            if c is new:   # въезд снизу
                self._slide(c, x, y + round(18 * s), y, 6)
            else:
                c.win.geometry(f"{w}x{h}+{x}+{y}")
            y -= round(10 * s)

    def _slide(self, c: Card, x: int, y_from: int, y_to: int, steps: int) -> None:
        w, h = c.size
        gen = c.slide_gen

        def step(i):
            if not c.alive or c.slide_gen != gen:
                return
            k = 1 - (1 - i / steps) ** 3
            c.win.geometry(f"{w}x{h}+{x}+{round(y_from + (y_to - y_from) * k)}")
            if i < steps:
                self.root.after(16, step, i + 1)
        step(0)

    def close(self, c: Card) -> None:
        if c in self.items:
            self.items.remove(c)
            c.destroy()
            self._layout()

    def show(self, title: str, text: str, accent=GREEN, icon: str = "bolt", seconds: float | None = 12) -> Card:
        state = {"left": float(seconds or 0)}
        s = self.scale()

        def render(hover):
            prog = state["left"] / seconds if seconds else None
            return cards.toast(title, text, accent, icon, s, progress=prog, hover=hover)

        card = Card(self.root, render, lambda hit: self.close(card))
        self._add(card)
        if seconds:
            def tick():
                if not card.alive:
                    return
                if card.hover is None:
                    state["left"] -= 0.1
                if state["left"] <= 0:
                    self.close(card)
                    return
                card.redraw()
                self.root.after(100, tick)
            self.root.after(100, tick)
        return card

    def countdown(self, seconds: int, soc: int | None, on_go: Callable[[], None],
                  on_cancel: Callable[[], None]) -> Card:
        """Отсчёт до гибернации с кнопками «Отмена» и «Гибернация сейчас»."""
        s = self.scale()
        state = {"left": seconds, "done": False}

        def render(hover):
            text = f"Заряд {soc} %. ПК уйдёт в гибернацию через {state['left']} с — всё открытое сохранится."
            return cards.toast("Света нет, станция почти разряжена", text, RED, "moon", s,
                               progress=state["left"] / seconds, hover=hover,
                               buttons=[("cancel", "Отмена", TEXT), ("go", "Гибернация сейчас", RED)])

        def finish(go: bool):
            if state["done"]:
                return
            state["done"] = True
            self.close(card)
            (on_go if go else on_cancel)()

        def click(hit):
            if hit == "go":
                finish(True)
            elif hit in ("cancel", "close"):
                finish(False)

        card = Card(self.root, render, click)
        self._add(card)

        def tick():
            if state["done"]:
                return
            if state["left"] <= 0:
                finish(True)
                return
            state["left"] -= 1
            card.redraw()
            self.root.after(1000, tick)
        self.root.after(1000, tick)
        card.cancel = lambda: finish(False)
        return card


# ---------------------------------------------------------------- подсказка
class Tooltip:
    def __init__(self, root: tk.Tk, scale: Callable[[], float]):
        self.root, self.scale = root, scale
        self.card: Card | None = None
        self.key = None

    def show(self, head: str, soc, state: str, color, rows, anchor: tuple[int, int, int, int]) -> None:
        """anchor — прямоугольник полоски на экране (left, top, right, bottom)."""
        key = (head, soc, state, color, tuple(rows))
        if self.card is not None and key == self.key:
            return
        self.key = key
        s = self.scale()
        render = lambda hover: (cards.tooltip(head, soc, state, color, rows, s), {})  # noqa: E731
        if self.card is None:
            self.card = Card(self.root, render, lambda hit: self.hide())
            popup_style(self.card.win)
        else:
            self.card.render = render
            self.card.redraw()
        w, h = self.card.size
        l, t, r, b = anchor
        x = min(r - w, work_area()[2] - w - round(8 * s))
        self.card.win.geometry(f"{w}x{h}+{x}+{t - h - round(10 * s)}")
        self.card.win.deiconify()

    def hide(self) -> None:
        if self.card is not None:
            self.card.destroy()
            self.card = None
            self.key = None
