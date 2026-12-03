"""Картинки всплывашек и подсказки (PIL, сглаженный текст, значки Segoe Fluent Icons).

Углы скругляет сама Windows 11 (DWM), поэтому карточка рисуется прямоугольной.
"""
from __future__ import annotations

import os

from PIL import Image, ImageDraw, ImageFont

FONTS = os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "Fonts")
# запасные шрифты: в Windows 10 нет Segoe Fluent Icons, значки берём из Segoe MDL2 Assets (коды те же)
FALLBACK = {"SegoeIcons.ttf": ["segmdl2.ttf"], "seguisb.ttf": ["segoeuib.ttf", "segoeui.ttf", "arial.ttf"],
            "segoeui.ttf": ["arial.ttf", "tahoma.ttf"]}
CARD = (38, 38, 38)
CARD_HI = (46, 46, 46)
TEXT = (240, 240, 240)
SOFT = (200, 200, 200)
MUTED = (150, 150, 150)
LINE = (58, 58, 58)
GREEN = (94, 214, 130)
AMBER = (255, 184, 77)
RED = (255, 107, 94)
BLUE = (108, 182, 255)
ICON = {"bolt": "\ue945", "battery": "\ueba0", "moon": "\ue708", "info": "\ue946", "plug": "\ue83e"}
_cache: dict = {}


def font(name: str, px: float) -> ImageFont.FreeTypeFont:
    key = (name, round(px))
    if key not in _cache:
        for cand in [name] + FALLBACK.get(name, []):
            try:
                _cache[key] = ImageFont.truetype(os.path.join(FONTS, cand), max(6, round(px)))
                break
            except OSError:
                continue
        else:
            _cache[key] = ImageFont.load_default()
    return _cache[key]


def mix(a, b, t):
    return tuple(round(x + (y - x) * t) for x, y in zip(a, b))


def wrap(d: ImageDraw.ImageDraw, text: str, f, width: float) -> list[str]:
    out = []
    for para in text.split("\n"):
        line = ""
        for word in para.split(" "):
            test = (line + " " + word).strip()
            if d.textlength(test, font=f) <= width or not line:
                line = test
            else:
                out.append(line)
                line = word
        out.append(line)
    return out


def icon_badge(d: ImageDraw.ImageDraw, x, y, size, icon, color, bg=CARD):
    d.ellipse((x, y, x + size, y + size), fill=mix(bg, color, 0.18))
    d.text((x + size / 2, y + size / 2), ICON[icon], font=font("SegoeIcons.ttf", size * 0.5), fill=color, anchor="mm")


def toast(title: str, text: str, accent, icon: str, s: float = 1.0, progress: float | None = None,
          buttons: list[tuple[str, str, tuple]] | None = None, hover: str | None = None,
          width: float = 380) -> tuple[Image.Image, dict]:
    """Карточка уведомления. buttons: [(id, подпись, цвет)], возвращает (картинка, {id: прямоугольник})."""
    W = round(width * s)
    pad, ic = 16 * s, 38 * s
    ft, fb, fs = font("seguisb.ttf", 14.5 * s), font("segoeui.ttf", 13 * s), font("segoeui.ttf", 11.5 * s)
    probe = ImageDraw.Draw(Image.new("RGB", (1, 1)))
    tx = pad + ic + 12 * s
    tw = W - tx - pad - 18 * s
    lines = wrap(probe, text, fb, tw)
    lh = 19 * s
    h = pad + 20 * s + 4 * s + len(lines) * lh + pad
    bh = 32 * s
    if buttons:
        h += 10 * s + bh
    h += 4 * s if progress is not None else 0
    H = round(max(h, pad * 2 + ic))
    img = Image.new("RGB", (W, H), CARD)
    d = ImageDraw.Draw(img)
    icon_badge(d, pad, pad, ic, icon, accent)
    d.text((tx, pad + 1 * s), title, font=ft, fill=TEXT, anchor="lt")
    close_col = SOFT if hover == "close" else MUTED
    d.text((W - pad, pad + 4 * s), "", font=font("SegoeIcons.ttf", 10 * s), fill=close_col, anchor="rt")
    y = pad + 24 * s
    for ln in lines:
        d.text((tx, y), ln, font=fb, fill=SOFT, anchor="lt")
        y += lh
    hits = {"close": (W - pad - 16 * s, pad - 4 * s, W - pad + 4 * s, pad + 16 * s)}
    if buttons:
        y += 10 * s
        bx = tx
        fbtn = font("seguisb.ttf", 12.5 * s)
        for bid, label, color in buttons:
            bw = probe.textlength(label, font=fbtn) + 28 * s
            k = (0.16, 0.1) if color == TEXT else (0.32, 0.2)
            fill = mix(CARD, color, k[0] if hover == bid else k[1])
            d.rounded_rectangle((bx, y, bx + bw, y + bh), radius=8 * s, fill=fill)
            d.text((bx + bw / 2, y + bh / 2), label, font=fbtn, fill=color, anchor="mm")
            hits[bid] = (bx, y, bx + bw, y + bh)
            bx += bw + 8 * s
    if progress is not None:
        ph = max(2, round(3 * s))
        d.rectangle((0, H - ph, W, H), fill=LINE)
        d.rectangle((0, H - ph, round(W * max(0.0, min(1.0, progress))), H), fill=accent)
    return img, hits


def tooltip(head: str, soc: int | None, state: str, state_color, rows: list[tuple[str, str]],
            s: float = 1.0) -> Image.Image:
    """Подсказка при наведении: шапка с зарядом и состоянием, полоска заряда, строки «что — значение»."""
    pad = 14 * s
    fk, fv = font("segoeui.ttf", 12.5 * s), font("segoeui.ttf", 12.5 * s)
    fh, fbig, fst = font("seguisb.ttf", 13 * s), font("seguisb.ttf", 26 * s), font("seguisb.ttf", 11.5 * s)
    probe = ImageDraw.Draw(Image.new("RGB", (1, 1)))
    kw = max([probe.textlength(k, font=fk) for k, _ in rows] + [0])
    vw = max([probe.textlength(v, font=fv) for _, v in rows] + [0])
    W = round(max(pad * 2 + kw + 18 * s + vw, 300 * s))
    rh = 21 * s
    top = pad + 34 * s + 12 * s + 6 * s + 12 * s
    H = round(top + len(rows) * rh + pad - 4 * s)
    img = Image.new("RGB", (W, H), CARD)
    d = ImageDraw.Draw(img)
    d.text((pad, pad - 2 * s), head, font=fh, fill=MUTED, anchor="lt")
    d.text((pad, pad + 14 * s), "—" if soc is None else f"{soc}%", font=fbig, fill=TEXT, anchor="lt")
    # пилюля состояния справа
    sw = probe.textlength(state, font=fst) + 26 * s
    x1, y0 = W - pad, pad + 16 * s
    d.rounded_rectangle((x1 - sw, y0, x1, y0 + 24 * s), radius=12 * s, fill=mix(CARD, state_color, 0.18))
    d.ellipse((x1 - sw + 9 * s, y0 + 9 * s, x1 - sw + 15 * s, y0 + 15 * s), fill=state_color)
    d.text((x1 - sw + 19 * s, y0 + 12 * s), state, font=fst, fill=state_color, anchor="lm")
    # полоска заряда
    by = pad + 34 * s + 12 * s
    d.rounded_rectangle((pad, by, W - pad, by + 6 * s), radius=3 * s, fill=LINE)
    if soc:
        color = GREEN if soc > 20 else RED
        d.rounded_rectangle((pad, by, pad + (W - 2 * pad) * soc / 100, by + 6 * s), radius=3 * s, fill=color)
    y = top
    for k, v in rows:
        d.text((pad, y), k, font=fk, fill=MUTED, anchor="lt")
        d.text((W - pad, y), v, font=fv, fill=TEXT, anchor="rt")
        y += rh
    return img
