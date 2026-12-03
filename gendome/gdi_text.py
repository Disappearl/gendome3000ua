"""Текст средствами Windows GDI — так же, как рисует Argus, чтобы буквы совпадали 1 в 1."""
from __future__ import annotations

import ctypes
from ctypes import wintypes

from PIL import Image

gdi = ctypes.windll.gdi32
u32 = ctypes.windll.user32
V = ctypes.c_void_p
gdi.CreateCompatibleDC.restype = V
gdi.CreateCompatibleDC.argtypes = [V]
gdi.CreateDIBSection.restype = V
gdi.CreateDIBSection.argtypes = [V, V, ctypes.c_uint, ctypes.POINTER(V), V, wintypes.DWORD]
gdi.SelectObject.restype = V
gdi.SelectObject.argtypes = [V, V]
gdi.DeleteObject.argtypes = [V]
gdi.DeleteDC.argtypes = [V]
gdi.CreateFontW.restype = V
gdi.CreateFontW.argtypes = [ctypes.c_int] * 5 + [wintypes.DWORD] * 8 + [wintypes.LPCWSTR]
gdi.SetTextColor.argtypes = [V, wintypes.DWORD]
gdi.SetBkColor.argtypes = [V, wintypes.DWORD]
gdi.SetBkMode.argtypes = [V, ctypes.c_int]
gdi.SetTextAlign.argtypes = [V, ctypes.c_uint]
gdi.TextOutW.argtypes = [V, ctypes.c_int, ctypes.c_int, wintypes.LPCWSTR, ctypes.c_int]
gdi.GetTextExtentPoint32W.argtypes = [V, wintypes.LPCWSTR, ctypes.c_int, ctypes.POINTER(wintypes.SIZE)]


class TEXTMETRICW(ctypes.Structure):
    _fields_ = [(n, ctypes.c_long) for n in ("height", "ascent", "descent", "internal", "external",
                                              "ave", "max", "weight", "overhang", "dax", "day")] + \
               [(n, ctypes.c_wchar) for n in ("first", "last", "default", "brk")] + \
               [(n, ctypes.c_byte) for n in ("italic", "underlined", "struck", "pitch", "charset")]


gdi.GetTextMetricsW.argtypes = [V, ctypes.POINTER(TEXTMETRICW)]

FW_SEMIBOLD = 600
CLEARTYPE_QUALITY, ANTIALIASED_QUALITY = 5, 4
TA_LEFT, TA_RIGHT, TA_BASELINE = 0, 2, 24
TRANSPARENT = 1


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [("biSize", wintypes.DWORD), ("biWidth", ctypes.c_long), ("biHeight", ctypes.c_long),
                ("biPlanes", wintypes.WORD), ("biBitCount", wintypes.WORD), ("biCompression", wintypes.DWORD),
                ("biSizeImage", wintypes.DWORD), ("biXPelsPerMeter", ctypes.c_long),
                ("biYPelsPerMeter", ctypes.c_long), ("biClrUsed", wintypes.DWORD), ("biClrImportant", wintypes.DWORD)]


def rgb(c: tuple) -> int:
    return c[0] | (c[1] << 8) | (c[2] << 16)


class Canvas:
    """Картинка W×H с фоном bg, на которой пишем текст через GDI; .image() — результат для PIL."""

    def __init__(self, w: int, h: int, bg: tuple):
        self.w, self.h = w, h
        self.dc = gdi.CreateCompatibleDC(None)
        bi = BITMAPINFOHEADER(ctypes.sizeof(BITMAPINFOHEADER), w, -h, 1, 32, 0, 0, 0, 0, 0, 0)
        self.bits = V()
        self.bmp = gdi.CreateDIBSection(self.dc, ctypes.byref(bi), 0, ctypes.byref(self.bits), None, 0)
        self.old = gdi.SelectObject(self.dc, self.bmp)
        px = bytes((bg[2], bg[1], bg[0], 255))  # DIB хранит BGRA
        ctypes.memmove(self.bits.value, px * (w * h), w * h * 4)
        gdi.SetBkMode(self.dc, TRANSPARENT)
        self.fonts: dict = {}

    def font(self, px: int, weight: int = FW_SEMIBOLD, face: str = "Segoe UI", quality: int = CLEARTYPE_QUALITY):
        key = (px, weight, face, quality)
        if key not in self.fonts:
            self.fonts[key] = gdi.CreateFontW(-px, 0, 0, 0, weight, 0, 0, 0, 1, 0, 0, quality, 0, face)
        gdi.SelectObject(self.dc, self.fonts[key])

    def width(self, s: str) -> int:
        sz = wintypes.SIZE()
        gdi.GetTextExtentPoint32W(self.dc, s, len(s), ctypes.byref(sz))
        return sz.cx

    def metrics(self) -> TEXTMETRICW:
        tm = TEXTMETRICW()
        gdi.GetTextMetricsW(self.dc, ctypes.byref(tm))
        return tm

    def text(self, x: int, baseline: int, s: str, color: tuple, right: bool = False) -> None:
        gdi.SetTextColor(self.dc, rgb(color))
        gdi.SetTextAlign(self.dc, (TA_RIGHT if right else TA_LEFT) | TA_BASELINE)
        gdi.TextOutW(self.dc, x, baseline, s, len(s))

    def image(self) -> Image.Image:
        raw = ctypes.string_at(self.bits.value, self.w * self.h * 4)
        return Image.frombuffer("RGBA", (self.w, self.h), raw, "raw", "BGRA", 0, 1).convert("RGB")

    def close(self) -> None:
        gdi.SelectObject(self.dc, self.old)
        for f in self.fonts.values():
            gdi.DeleteObject(f)
        gdi.DeleteObject(self.bmp)
        gdi.DeleteDC(self.dc)


gdi.BitBlt.argtypes = [V, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, V, ctypes.c_int, ctypes.c_int,
                       wintypes.DWORD]
u32.GetDC.restype = V
u32.GetDC.argtypes = [V]
u32.ReleaseDC.argtypes = [V, V]


def grab(x: int, y: int, w: int, h: int) -> Image.Image:
    """Кусочек экрана w×h (настоящие пиксели). В отличие от ImageGrab не снимает весь экран целиком."""
    screen = u32.GetDC(None)
    dc = gdi.CreateCompatibleDC(screen)
    bi = BITMAPINFOHEADER(ctypes.sizeof(BITMAPINFOHEADER), w, -h, 1, 32, 0, 0, 0, 0, 0, 0)
    bits = V()
    bmp = gdi.CreateDIBSection(dc, ctypes.byref(bi), 0, ctypes.byref(bits), None, 0)
    old = gdi.SelectObject(dc, bmp)
    try:
        gdi.BitBlt(dc, 0, 0, w, h, screen, x, y, 0x00CC0020)       # SRCCOPY
        raw = ctypes.string_at(bits.value, w * h * 4)
        return Image.frombuffer("RGB", (w, h), raw, "raw", "BGRX", 0, 1)
    finally:
        gdi.SelectObject(dc, old)
        gdi.DeleteObject(bmp)
        gdi.DeleteDC(dc)
        u32.ReleaseDC(None, screen)
