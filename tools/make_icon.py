"""Рисует значок программы: gendome/icon.ico (16–256 px) и gendome/icon.png (256 px).

    python tools/make_icon.py

Значок — станция с ручкой и молнией на зелёной плитке, в цветах окна программы.
"""
from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter

ROOT = Path(__file__).resolve().parent.parent
S = 1024                                   # рисуем крупно, потом уменьшаем — края получаются гладкими


def tile() -> Image.Image:
    """Плитка со скруглёнными углами: зелёный переход сверху вниз и мягкий блик."""
    grad = Image.new("RGB", (S, S))
    px = grad.load()
    top, bottom = (52, 168, 98), (14, 74, 44)
    for y in range(S):
        k = y / (S - 1)
        k = k * k * (3 - 2 * k)
        row = tuple(round(top[i] + (bottom[i] - top[i]) * k) for i in range(3))
        for x in range(S):
            px[x, y] = row
    glow = Image.new("L", (S, S), 0)
    ImageDraw.Draw(glow).ellipse([-S * 0.25, -S * 0.75, S * 1.05, S * 0.42], fill=70)
    glow = glow.filter(ImageFilter.GaussianBlur(S * 0.08))
    grad = Image.composite(Image.new("RGB", (S, S), (150, 240, 180)), grad, glow)
    mask = Image.new("L", (S, S), 0)
    m = S * 0.045
    ImageDraw.Draw(mask).rounded_rectangle([m, m, S - m, S - m], radius=S * 0.225, fill=255)
    out = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    out.paste(grad, (0, 0), mask)
    edge = Image.new("RGBA", (S, S), (0, 0, 0, 0))                 # тонкая светлая кромка сверху
    ImageDraw.Draw(edge).rounded_rectangle([m, m, S - m, S - m], radius=S * 0.225, outline=(255, 255, 255, 46),
                                           width=round(S * 0.008))
    return Image.alpha_composite(out, edge)


def glyph(bold: bool = False) -> Image.Image:
    """Станция: корпус с ручкой, внутри молния. bold — для самых мелких размеров (линии толще, без мелочей)."""
    g = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    d = ImageDraw.Draw(g)
    white = (255, 255, 255, 255)
    w = round(S * (0.075 if bold else 0.056))
    x0, x1, y0, y1 = S * 0.20, S * 0.80, S * 0.36, S * 0.80
    d.rounded_rectangle([x0, y0, x1, y1], radius=S * 0.085, outline=white, width=w)
    hx0, hx1, hy = S * 0.36, S * 0.64, S * 0.235                     # ручка
    d.rounded_rectangle([hx0, hy, hx1, y0 + w], radius=S * 0.06, outline=white, width=w)
    d.rectangle([x0 + w, y0 + w, x1 - w, y1 - w], fill=(0, 0, 0, 0))
    d.rounded_rectangle([x0, y0, x1, y1], radius=S * 0.085, outline=white, width=w)
    cx, cy, k = S * 0.5, S * 0.58, S * (0.30 if bold else 0.27)      # молния
    bolt = [(0.10, -0.52), (-0.36, 0.08), (-0.04, 0.08), (-0.14, 0.52), (0.36, -0.12), (0.03, -0.12)]
    d.polygon([(cx + x * k, cy + y * k) for x, y in bolt], fill=(255, 214, 92, 255))
    return g


def render(size: int) -> Image.Image:
    base = tile()
    g = glyph(bold=size <= 24)
    shadow = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    shadow.paste((0, 40, 20, 110), (0, round(S * 0.012)), g.split()[3])
    shadow = shadow.filter(ImageFilter.GaussianBlur(S * 0.012))
    img = Image.alpha_composite(Image.alpha_composite(base, shadow), g)
    return img.resize((size, size), Image.LANCZOS)


def main() -> None:
    sizes = [16, 20, 24, 32, 40, 48, 64, 128, 256]
    imgs = [render(s) for s in sizes]
    imgs[-1].save(ROOT / "gendome" / "icon.png")
    imgs[-1].save(ROOT / "gendome" / "icon.ico", format="ICO", sizes=[(s, s) for s in sizes],
                  append_images=imgs[:-1])
    print("ok:", ROOT / "gendome" / "icon.ico")


if __name__ == "__main__":
    main()
