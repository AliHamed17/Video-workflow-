"""T-shirt artwork drawn here as print-ready files, checked, and shown on mockups.

* Print files: transparent PNG at 300 DPI (4500 x 5400 = 15 x 18 in by default), one version with light inks
  for dark garments and one with dark inks for light garments (Printify takes a different image per colour).
* Checks: file size and DPI, transparent background, safe margins, ink coverage, the smallest text's height,
  and the contrast of every ink against every garment colour (a colour that fails is dropped).
* Mockups: the design on a drawn tee in each garment colour (4:5 for Reels / feeds, 1:1 for the catalog).

Everything is vector-like: shapes are drawn at 2x and downsampled, text comes from FreeType.
"""

from __future__ import annotations

import colorsys
import math
import re
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageFont

from ..models import ProductCheck, TeeIdea

GARMENTS = {
    "black": "#141414", "white": "#f4f4f2", "navy": "#1e2a44", "heather grey": "#b9b9b6",
    "heather gray": "#b9b9b6", "athletic heather": "#a9a9a7", "dark grey heather": "#3d3e42", "dark grey": "#3d3e42",
    "asphalt": "#4b4c50", "ash": "#d6d6d3", "red": "#b3222b", "true royal": "#2b4fa3", "royal": "#2b4fa3",
    "forest": "#2f4a32", "maroon": "#5b1f2c", "pink": "#efb7c6", "natural": "#efe7d6", "soft cream": "#eee3cc",
    "sand": "#d9c8a7", "army": "#5a5b3f", "brown": "#5a3e2b", "mustard": "#d4a52b", "heather navy": "#3a4660",
    "orange": "#e0662a", "kelly": "#2f8c4f", "purple": "#5a3a86", "teal": "#2b7f86", "gold": "#e1a937",
    "light blue": "#a9c8e6", "mint": "#bfe3cf", "lavender": "#c9b8de", "yellow": "#f4dd6a",
}

# palette -> (stripes, dark-garment inks (primary, secondary, accent), light-garment inks)
PALETTES: dict[str, tuple[tuple[str, ...], tuple[str, str, str], tuple[str, str, str]]] = {
    "sunset": (("#ffd23f", "#ff9f1c", "#ff5d3a", "#e83f6f"), ("#fff3e0", "#ffd23f", "#ff5d3a"), ("#2b1d3a", "#e83f6f", "#ff7a1a")),
    "ocean": (("#9be7ff", "#4cc9f0", "#4895ef", "#3f37c9"), ("#e6f7ff", "#4cc9f0", "#9be7ff"), ("#0b2545", "#1f7a8c", "#3f37c9")),
    "neon": (("#39ff14", "#00e5ff", "#ff00e6", "#ffe600"), ("#f5f5f5", "#39ff14", "#ff00e6"), ("#111111", "#ff00a8", "#00a3cc")),
    "earth": (("#e9c46a", "#f4a261", "#e76f51", "#2a9d8f"), ("#f6eedc", "#e9c46a", "#f4a261"), ("#264653", "#e76f51", "#2a9d8f")),
    "mono": (("#ffffff", "#bdbdbd", "#8a8a8a", "#5a5a5a"), ("#f2f2f2", "#a6a6a6", "#d9d9d9"), ("#141414", "#5c5c5c", "#333333")),
    "candy": (("#ffafcc", "#ffc8dd", "#cdb4db", "#a2d2ff"), ("#fff0f6", "#ffafcc", "#a2d2ff"), ("#5a189a", "#ff5d8f", "#4d7cfe")),
    "forest": (("#d8f3dc", "#95d5b2", "#52b788", "#2d6a4f"), ("#e9f5ec", "#95d5b2", "#52b788"), ("#1b4332", "#40916c", "#2d6a4f")),
    "gold": (("#ffe8a3", "#f6c453", "#d4a017", "#9c6b00"), ("#fff4d6", "#f6c453", "#d4a017"), ("#3d2b00", "#b8860b", "#8a5a00")),
    "retro": (("#f9c74f", "#f8961e", "#f3722c", "#43aa8b"), ("#fdf0d5", "#f9c74f", "#f3722c"), ("#3d405b", "#e07a5f", "#2a9d8f")),
    "ice": (("#e0fbfc", "#b8e1ec", "#8ecae6", "#5c95b5"), ("#f0fbff", "#8ecae6", "#b8e1ec"), ("#253237", "#3f6e8c", "#5c6b73")),
}

STYLES = ("bold_stack", "badge", "retro_sunset", "minimal_line", "split_type")
DPI = 300
MIN_TEXT_PX = 90          # cap height of the smallest text: 0.3 in at 300 DPI
MIN_CONTRAST = 3.0        # WCAG "large text" contrast, for the main ink against the garment
MIN_ACCENT_CONTRAST = 1.6

BOLD_FONTS = ("/usr/share/fonts/opentype/inter/InterDisplay-Black.otf", "/usr/share/fonts/opentype/inter/Inter-Black.otf",
              "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", "/usr/share/fonts/TTF/DejaVuSans-Bold.ttf",
              "/System/Library/Fonts/Supplemental/Arial Black.ttf", "/Library/Fonts/Arial Bold.ttf",
              "C:/Windows/Fonts/ariblk.ttf", "C:/Windows/Fonts/arialbd.ttf")
MEDIUM_FONTS = ("/usr/share/fonts/opentype/inter/InterDisplay-SemiBold.otf", "/usr/share/fonts/opentype/inter/Inter-SemiBold.otf",
                "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", "/System/Library/Fonts/Supplemental/Arial.ttf",
                "C:/Windows/Fonts/arial.ttf")


def bold_font_path(preferred: str = "") -> str | None:
    for path in (preferred, *BOLD_FONTS):
        if path and Path(path).is_file():
            return path
    return None


@lru_cache(maxsize=256)
def _font(size: int, weight: str = "bold", preferred: str = "") -> ImageFont.FreeTypeFont:
    for path in (preferred, *(BOLD_FONTS if weight == "bold" else MEDIUM_FONTS)):
        if path and Path(path).is_file():
            return ImageFont.truetype(path, size)
    return ImageFont.load_default(size)


# ---- colour ---------------------------------------------------------------------------------

def rgb(hex_color: str) -> tuple[int, int, int]:
    h = hex_color.lstrip("#")
    return int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)


def luminance(hex_color: str) -> float:
    def lin(c: int) -> float:
        c = c / 255
        return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4
    r, g, b = (lin(c) for c in rgb(hex_color))
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contrast(a: str, b: str) -> float:
    la, lb = sorted((luminance(a), luminance(b)), reverse=True)
    return (la + 0.05) / (lb + 0.05)


def garment_hex(name: str) -> str:
    return GARMENTS.get(name.strip().lower(), "#808080")


def is_dark(garment: str) -> bool:
    return luminance(garment_hex(garment)) < 0.3


def _deepen(hex_color: str, factor: float = 0.72) -> str:
    r, g, b = (c / 255 for c in rgb(hex_color))
    h, light, s = colorsys.rgb_to_hls(r, g, b)
    r, g, b = colorsys.hls_to_rgb(h, light * factor, min(1.0, s * 1.1))
    return f"#{round(r * 255):02x}{round(g * 255):02x}{round(b * 255):02x}"


def slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-") or "x"


# ---- masks ----------------------------------------------------------------------------------

def _text_mask(text: str, font: ImageFont.FreeTypeFont, tracking: float = 0.0, stroke: int = 0) -> Image.Image:
    """White-on-black mask of a line of text, cropped to its ink."""
    pad = stroke + 4
    if not tracking:
        left, top, right, bottom = font.getbbox(text, stroke_width=stroke)
        img = Image.new("L", (right - left + 2 * pad, bottom - top + 2 * pad), 0)
        ImageDraw.Draw(img).text((pad - left, pad - top), text, font=font, fill=255,
                                 stroke_width=stroke, stroke_fill=255)
    else:
        gap = font.size * tracking
        widths = [font.getlength(ch) for ch in text]
        total = sum(widths) + gap * max(len(text) - 1, 0)
        top, bottom = font.getbbox("Hg", stroke_width=stroke)[1::2]
        img = Image.new("L", (math.ceil(total) + 2 * pad, bottom - top + 2 * pad), 0)
        draw, x = ImageDraw.Draw(img), float(pad)
        for ch, w in zip(text, widths, strict=True):
            draw.text((x, pad - top), ch, font=font, fill=255, stroke_width=stroke, stroke_fill=255)
            x += w + gap
    box = img.getbbox()
    return img.crop(box) if box else img


def _outline_mask(text: str, font: ImageFont.FreeTypeFont, stroke: int) -> Image.Image:
    left, top, right, bottom = font.getbbox(text, stroke_width=stroke)
    pad = stroke + 4
    size = (right - left + 2 * pad, bottom - top + 2 * pad)
    outer, inner = Image.new("L", size, 0), Image.new("L", size, 0)
    ImageDraw.Draw(outer).text((pad - left, pad - top), text, font=font, fill=255, stroke_width=stroke, stroke_fill=255)
    ImageDraw.Draw(inner).text((pad - left, pad - top), text, font=font, fill=255)
    ring = ImageChops.subtract(outer, inner)
    box = ring.getbbox()
    return ring.crop(box) if box else ring


def _fit(text: str, max_w: int, max_size: int, weight: str = "bold", tracking: float = 0.0,
         preferred: str = "") -> ImageFont.FreeTypeFont:
    """The largest font (<= max_size) whose rendering of `text` fits in max_w."""
    lo, hi = 12, max_size
    while lo < hi:
        mid = (lo + hi + 1) // 2
        font = _font(mid, weight, preferred)
        width = font.getlength(text) + font.size * tracking * max(len(text) - 1, 0)
        if width <= max_w:
            lo = mid
        else:
            hi = mid - 1
    return _font(lo, weight, preferred)


def _split_lines(text: str, max_lines: int = 3, target: int = 11) -> list[str]:
    words = text.split()
    if len(words) <= 1 or len(text) <= target:
        return [text]
    lines, current = [], ""
    for w in words:
        if current and len(current) + 1 + len(w) > target and len(lines) < max_lines - 1:
            lines.append(current)
            current = w
        else:
            current = f"{current} {w}".strip()
    lines.append(current)
    return lines


# ---- motifs (drawn at 2x on an L canvas, then downsampled) -------------------------------------

def _ss(size: int, draw_fn) -> Image.Image:
    big = Image.new("L", (size * 2, size * 2), 0)
    draw_fn(big, ImageDraw.Draw(big), size * 2)
    return big.resize((size, size), Image.LANCZOS)


def _poly(points, s, cx=0.5, cy=0.5, scale=1.0, rot=0.0):
    c, sn = math.cos(math.radians(rot)), math.sin(math.radians(rot))
    out = []
    for x, y in points:
        x, y = (x - 0.5) * scale, (y - 0.5) * scale
        out.append(((cx + x * c - y * sn) * s, (cy + x * sn + y * c) * s))
    return out


def _m_atom(img, d, s):
    w = max(4, int(s * 0.035))
    for angle in (0, 60, 120):
        ring = Image.new("L", img.size, 0)
        ImageDraw.Draw(ring).ellipse([s * 0.06, s * 0.37, s * 0.94, s * 0.63], outline=255, width=w)
        ring = ring.rotate(angle, resample=Image.BICUBIC, center=(s / 2, s / 2))
        img.paste(ImageChops.lighter(img, ring))
        a = math.radians(-angle)
        ex, ey = s / 2 + s * 0.44 * math.cos(a), s / 2 + s * 0.44 * math.sin(a)
        ImageDraw.Draw(img).ellipse([ex - s * 0.045, ey - s * 0.045, ex + s * 0.045, ey + s * 0.045], fill=255)
    ImageDraw.Draw(img).ellipse([s * 0.42, s * 0.42, s * 0.58, s * 0.58], fill=255)


def _m_planet(img, d, s):
    w = max(6, int(s * 0.05))
    gap = max(4, int(s * 0.03))
    disk = Image.new("L", img.size, 0)
    ImageDraw.Draw(disk).ellipse([s * 0.24, s * 0.24, s * 0.76, s * 0.76], fill=255)
    halves = []
    for width in (w, w + 2 * gap):
        ring = Image.new("L", img.size, 0)
        ImageDraw.Draw(ring).ellipse([s * 0.04, s * 0.38, s * 0.96, s * 0.62], outline=255, width=width)
        back, front = ring.copy(), ring.copy()
        ImageDraw.Draw(back).rectangle([0, s * 0.5, s, s], fill=0)
        ImageDraw.Draw(front).rectangle([0, 0, s, s * 0.5], fill=0)
        halves.append((back.rotate(-18, resample=Image.BICUBIC), front.rotate(-18, resample=Image.BICUBIC)))
    (back, front), (_, front_gap) = halves
    body = ImageChops.subtract(disk, front_gap)
    out = ImageChops.lighter(ImageChops.subtract(back, disk), body)
    img.paste(ImageChops.lighter(out, front))


def _m_rocket(img, d, s):
    body = [(0.5, 0.04), (0.62, 0.2), (0.64, 0.62), (0.36, 0.62), (0.38, 0.2)]
    fins_l = [(0.36, 0.44), (0.22, 0.66), (0.24, 0.76), (0.36, 0.62)]
    fins_r = [(0.64, 0.44), (0.78, 0.66), (0.76, 0.76), (0.64, 0.62)]
    flame = [(0.42, 0.66), (0.5, 0.95), (0.58, 0.66)]
    rocket = Image.new("L", img.size, 0)
    rd = ImageDraw.Draw(rocket)
    for shape in (body, fins_l, fins_r, flame):
        rd.polygon(_poly(shape, s, scale=0.9), fill=255)
    cx, cy, r = s * 0.5, s * 0.5 - s * 0.14, s * 0.07
    rd.ellipse([cx - r, cy - r, cx + r, cy + r], fill=0)
    rd.line(_poly([(0.38, 0.63), (0.62, 0.63)], s, scale=0.9), fill=0, width=max(3, int(s * 0.02)))
    img.paste(rocket.rotate(-35, resample=Image.BICUBIC))


def _m_dna(img, d, s):
    w = max(5, int(s * 0.04))
    n = 80
    a = [(s * 0.5 + s * 0.22 * math.sin(t / n * 3 * math.pi), s * (0.05 + 0.9 * t / n)) for t in range(n + 1)]
    b = [(s * 0.5 - s * 0.22 * math.sin(t / n * 3 * math.pi), s * (0.05 + 0.9 * t / n)) for t in range(n + 1)]
    for t in range(4, n, 8):
        if abs(a[t][0] - b[t][0]) > s * 0.08:
            d.line([a[t], b[t]], fill=255, width=max(3, w // 2))
    d.line(a, fill=255, width=w, joint="curve")
    d.line(b, fill=255, width=w, joint="curve")


def _m_wave(img, d, s):
    w = max(6, int(s * 0.055))
    for i, (amp, y0) in enumerate(((0.05, 0.32), (0.07, 0.5), (0.09, 0.68))):
        pts = [(s * (0.06 + 0.88 * t / 60), s * (y0 + amp * math.sin(t / 60 * 4 * math.pi + i))) for t in range(61)]
        d.line(pts, fill=255, width=w, joint="curve")


def _m_mountain(img, d, s):
    d.polygon(_poly([(0.04, 0.86), (0.42, 0.24), (0.66, 0.6), (0.74, 0.48), (0.96, 0.86)], s), fill=255)
    d.line(_poly([(0.31, 0.42), (0.37, 0.47), (0.42, 0.4), (0.47, 0.47), (0.53, 0.42)], s),
           fill=0, width=max(4, int(s * 0.03)), joint="curve")


def _m_sun(img, d, s):
    r = s * 0.2
    d.ellipse([s / 2 - r, s / 2 - r, s / 2 + r, s / 2 + r], fill=255)
    for k in range(12):
        a = k * math.pi / 6
        d.line([(s / 2 + math.cos(a) * s * 0.29, s / 2 + math.sin(a) * s * 0.29),
                (s / 2 + math.cos(a) * s * 0.45, s / 2 + math.sin(a) * s * 0.45)], fill=255, width=max(5, int(s * 0.045)))


def _star_points(cx, cy, r_out, r_in, n=5, rot=-90):
    pts = []
    for k in range(2 * n):
        r = r_out if k % 2 == 0 else r_in
        a = math.radians(rot + k * 180 / n)
        pts.append((cx + r * math.cos(a), cy + r * math.sin(a)))
    return pts


def _m_star(img, d, s):
    d.polygon(_star_points(s / 2, s * 0.53, s * 0.46, s * 0.19), fill=255)


def _m_heart(img, d, s):
    pts = []
    for k in range(200):
        t = k / 200 * 2 * math.pi
        x = 16 * math.sin(t) ** 3
        y = 13 * math.cos(t) - 5 * math.cos(2 * t) - 2 * math.cos(3 * t) - math.cos(4 * t)
        pts.append((s / 2 + x * s * 0.027, s * 0.47 - y * s * 0.027))
    d.polygon(pts, fill=255)


def _m_lightning(img, d, s):
    d.polygon(_poly([(0.58, 0.02), (0.22, 0.56), (0.46, 0.56), (0.38, 0.98), (0.78, 0.4), (0.54, 0.4), (0.66, 0.02)], s),
              fill=255)


def _m_paw(img, d, s):
    d.ellipse([s * 0.28, s * 0.48, s * 0.72, s * 0.88], fill=255)
    for cx, cy in ((0.2, 0.4), (0.38, 0.2), (0.62, 0.2), (0.8, 0.4)):
        d.ellipse([s * (cx - 0.1), s * (cy - 0.12), s * (cx + 0.1), s * (cy + 0.12)], fill=255)


def _m_leaf(img, d, s):
    leaf = Image.new("L", img.size, 0)
    ld = ImageDraw.Draw(leaf)
    pts = [(s * 0.5 + s * 0.3 * math.sin(math.pi * t / 50) * (1 if side else -1), s * (0.08 + 0.78 * t / 50))
           for side in (True, False) for t in (range(51) if side else range(50, -1, -1))]
    ld.polygon(pts, fill=255)
    ld.line([(s * 0.5, s * 0.14), (s * 0.5, s * 0.97)], fill=0, width=max(4, int(s * 0.03)))
    ld.line([(s * 0.5, s * 0.86), (s * 0.5, s * 0.98)], fill=255, width=max(5, int(s * 0.04)))
    img.paste(leaf.rotate(-30, resample=Image.BICUBIC))


def _m_coffee(img, d, s):
    w = max(5, int(s * 0.045))
    d.polygon(_poly([(0.2, 0.38), (0.72, 0.38), (0.66, 0.84), (0.26, 0.84)], s), fill=255)
    d.ellipse([s * 0.62, s * 0.46, s * 0.86, s * 0.7], outline=255, width=w)
    d.rounded_rectangle([s * 0.1, s * 0.86, s * 0.82, s * 0.92], radius=s * 0.03, fill=255)
    for k, x in enumerate((0.34, 0.46, 0.58)):
        pts = [(s * (x + 0.03 * math.sin(t / 20 * 2 * math.pi + k)), s * (0.08 + 0.22 * t / 20)) for t in range(21)]
        d.line(pts, fill=255, width=max(4, w * 2 // 3), joint="curve")


def _m_snowflake(img, d, s):
    w = max(5, int(s * 0.04))
    c = s / 2
    for k in range(6):
        a = k * math.pi / 3
        tip = (c + math.cos(a) * s * 0.46, c + math.sin(a) * s * 0.46)
        d.line([(c, c), tip], fill=255, width=w)
        for along, length in ((0.24, 0.12), (0.36, 0.08)):
            base = (c + math.cos(a) * s * along, c + math.sin(a) * s * along)
            for side in (-1, 1):
                b = a + side * math.pi / 4
                d.line([base, (base[0] + math.cos(b) * s * length, base[1] + math.sin(b) * s * length)], fill=255, width=w)
    d.ellipse([c - s * 0.05, c - s * 0.05, c + s * 0.05, c + s * 0.05], fill=255)


def _m_tree(img, d, s):
    for top, bottom, half in ((0.16, 0.42, 0.18), (0.3, 0.6, 0.26), (0.44, 0.8, 0.34)):
        d.polygon([(s * 0.5, s * top), (s * (0.5 + half), s * bottom), (s * (0.5 - half), s * bottom)], fill=255)
    d.rectangle([s * 0.45, s * 0.8, s * 0.55, s * 0.94], fill=255)
    d.polygon(_star_points(s / 2, s * 0.11, s * 0.09, s * 0.04), fill=255)


def _m_moon(img, d, s):
    d.ellipse([s * 0.1, s * 0.1, s * 0.82, s * 0.82], fill=255)
    d.ellipse([s * 0.3, s * 0.02, s * 0.98, s * 0.7], fill=0)
    d.polygon(_star_points(s * 0.7, s * 0.3, s * 0.09, s * 0.04), fill=255)
    d.polygon(_star_points(s * 0.86, s * 0.52, s * 0.055, s * 0.024), fill=255)


def _m_flask(img, d, s):
    w = max(5, int(s * 0.045))
    outline = [(0.42, 0.08), (0.58, 0.08), (0.58, 0.38), (0.84, 0.88), (0.16, 0.88), (0.42, 0.38)]
    d.polygon(_poly(outline, s), outline=255, width=w)
    d.polygon(_poly([(0.33, 0.6), (0.67, 0.6), (0.8, 0.86), (0.2, 0.86)], s), fill=255)
    for cx, cy, r in ((0.46, 0.5, 0.03), (0.55, 0.42, 0.022), (0.5, 0.3, 0.018)):
        d.ellipse([s * (cx - r), s * (cy - r), s * (cx + r), s * (cy + r)], fill=255)
    d.line(_poly([(0.38, 0.08), (0.62, 0.08)], s), fill=255, width=w)


MOTIFS = {"atom": _m_atom, "planet": _m_planet, "rocket": _m_rocket, "dna": _m_dna, "wave": _m_wave,
          "mountain": _m_mountain, "sun": _m_sun, "star": _m_star, "heart": _m_heart, "lightning": _m_lightning,
          "paw": _m_paw, "leaf": _m_leaf, "coffee": _m_coffee, "snowflake": _m_snowflake, "tree": _m_tree,
          "moon": _m_moon, "flask": _m_flask}


def motif_mask(name: str, size: int) -> Image.Image | None:
    fn = MOTIFS.get((name or "").strip().lower())
    return _ss(size, fn) if fn else None


def _outline_of(mask: Image.Image, width: int) -> Image.Image:
    """A line drawing of a filled shape (blur + two thresholds: fast at any size; thin parts stay solid)."""
    soft = mask.filter(ImageFilter.GaussianBlur(width / 2))
    grown = soft.point(lambda v: 255 if v > 24 else 0)
    shrunk = soft.point(lambda v: 255 if v > 232 else 0)
    return ImageChops.subtract(grown, shrunk).filter(ImageFilter.GaussianBlur(1))


# ---- layout -----------------------------------------------------------------------------------

@dataclass
class Layer:
    mask: Image.Image
    xy: tuple[int, int]
    ink: str                 # "primary" | "secondary" | "accent" | "stripe0".."stripe3"
    text_px: int = 0         # cap height when the layer is text


@dataclass
class Design:
    width: int
    height: int
    layers: list[Layer] = field(default_factory=list)

    def add(self, mask: Image.Image, cx: float, top: float, ink: str, text_px: int = 0) -> float:
        """Place a mask centred on x=cx with its top at `top`; returns its bottom."""
        x, y = round(cx - mask.width / 2), round(top)
        self.layers.append(Layer(mask, (x, y), ink, text_px))
        return y + mask.height

    def bottom(self) -> int:
        return max((ly.xy[1] + ly.mask.height for ly in self.layers), default=0)

    def shift(self, dy: int) -> None:
        for ly in self.layers:
            ly.xy = (ly.xy[0], ly.xy[1] + dy)


def _cap(font: ImageFont.FreeTypeFont) -> int:
    top, bottom = font.getbbox("H")[1::2]
    return bottom - top


def _text(design: Design, text: str, max_w: int, max_size: int, top: float, ink: str, weight="bold",
          tracking=0.0, font_path="") -> float:
    font = _fit(text, max_w, max_size, weight, tracking, font_path)
    mask = _text_mask(text, font, tracking)
    return design.add(mask, design.width / 2, top, ink, _cap(font))


def layout(idea: TeeIdea, width: int, height: int, font_path: str = "") -> Design:
    W, H = width, height
    d = Design(W, H)
    style = idea.style if idea.style in STYLES else "bold_stack"
    slogan = (idea.slogan or idea.title).strip()
    sub = (idea.subline or "").strip()
    content_w = int(W * 0.84)
    y = H * 0.07
    gap = H * 0.025
    if style == "bold_stack":
        m = motif_mask(idea.motif, int(W * 0.34))
        if m:
            y = d.add(m, W / 2, y, "accent") + gap
        lines = _split_lines(slogan.upper())
        for i, line in enumerate(lines):
            ink = "secondary" if i == len(lines) - 1 and len(lines) > 1 else "primary"
            y = _text(d, line, content_w, int(H * 0.15), y, ink, font_path=font_path) + gap * 0.55
        if sub:
            _text(d, sub.upper(), int(W * 0.7), int(W * 0.05), y + gap * 0.5, "secondary", "medium", 0.12, font_path)
    elif style == "badge":
        diameter = int(W * 0.8)
        ring = Image.new("L", (diameter, diameter), 0)
        rd = ImageDraw.Draw(ring)
        stroke, thin = int(W * 0.016), max(8, int(W * 0.005))
        rd.ellipse([0, 0, diameter - 1, diameter - 1], outline=255, width=stroke)
        inset = int(diameter * 0.11)
        rd.ellipse([inset, inset, diameter - inset, diameter - inset], outline=255, width=thin)
        d_top = 0
        if sub:
            font = _fit(sub.upper(), int(diameter * 1.15), int(inset * 0.5), "bold", 0.12, font_path)
            r_text = ((diameter / 2 - stroke) + (diameter / 2 - inset + thin)) / 2
            _arc_text(ring, sub.upper(), font, r_text, bottom=True, tracking=0.12)
            d_top = _cap(font)
        top = y
        d.add(ring, W / 2, top, "secondary", d_top)
        cy, r_in = top + diameter / 2, diameter / 2 - inset
        m = motif_mask(idea.motif, int(r_in * 0.5))
        lines = _split_lines(slogan.upper(), 2, 9)
        size = min(_fit(line, int(r_in * 1.2), int(r_in * 0.36), "bold", 0, font_path).size for line in lines)
        while True:                     # the whole block must sit well inside the inner ring
            fonts = [_font(size, "bold", font_path) for _ in lines]
            masks = [_text_mask(line, f) for line, f in zip(lines, fonts, strict=True)]
            block = sum(mk.height for mk in masks) + gap * 0.4 * (len(masks) - 1) + ((m.height + gap * 0.6) if m else 0)
            if block <= r_in * 1.25 or size < 60:
                break
            size = int(size * 0.92)
        yy = cy - block / 2
        if m:
            yy = d.add(m, W / 2, yy, "accent") + gap * 0.6
        for mk, f in zip(masks, fonts, strict=True):
            yy = d.add(mk, W / 2, yy, "primary", _cap(f)) + gap * 0.4
    elif style == "retro_sunset":
        diameter = int(W * 0.64)
        sun = Image.new("L", (diameter, diameter), 0)
        ImageDraw.Draw(sun).ellipse([0, 0, diameter - 1, diameter - 1], fill=255)
        bands = 4
        for k in range(bands):
            band = Image.new("L", (diameter, diameter), 0)
            bd = ImageDraw.Draw(band)
            y0, y1 = diameter * k / bands, diameter * (k + 1) / bands
            cut = (y1 - y0) * (0.05 + 0.1 * k)              # the gaps widen toward the horizon
            bd.rectangle([0, y0 + (cut if k else 0), diameter, y1 - cut], fill=255)
            d.add(ImageChops.multiply(sun, band), W / 2, y, f"stripe{k}")
        sun_bottom = y + diameter
        m = motif_mask(idea.motif, int(W * 0.52))
        if m:
            d.add(m, W / 2, sun_bottom - m.height * 0.82, "primary")
        y = max(sun_bottom, d.bottom()) + gap
        for line in _split_lines(slogan.upper(), 2, 12):
            y = _text(d, line, content_w, int(H * 0.12), y, "primary", font_path=font_path) + gap * 0.5
        if sub:
            _text(d, sub.upper(), int(W * 0.66), int(W * 0.05), y + gap * 0.3, "secondary", "medium", 0.14, font_path)
    elif style == "minimal_line":
        m = motif_mask(idea.motif, int(W * 0.36))
        if m:
            y = d.add(_outline_of(m, int(W * 0.013)), W / 2, y + H * 0.04, "primary") + gap * 1.4
        else:
            y += H * 0.1
        for line in _split_lines(slogan.upper(), 2, 14):
            y = _text(d, line, int(W * 0.76), int(W * 0.1), y, "primary", "bold", 0.22, font_path) + gap * 0.6
        if sub:
            rule = Image.new("L", (int(W * 0.16), max(10, int(W * 0.004))), 255)
            y = d.add(rule, W / 2, y + gap * 0.4, "secondary") + gap * 0.9
            _text(d, sub.upper(), int(W * 0.6), int(W * 0.045), y, "secondary", "medium", 0.2, font_path)
    else:  # split_type
        m = motif_mask(idea.motif, int(W * 0.24))
        if m:
            y = d.add(m, W / 2, y, "accent") + gap
        lines = _split_lines(slogan.upper(), 4, 8)
        for i, line in enumerate(lines):
            font = _fit(line, content_w, int(H * 0.14), "bold", 0, font_path)
            if i % 2:
                mask = _outline_mask(line, font, max(10, int(font.size * 0.035)))
                ink = "secondary"
            else:
                mask, ink = _text_mask(line, font), "primary"
            y = d.add(mask, W / 2, y, ink, _cap(font)) + gap * 0.45
        if sub:
            _text(d, sub.upper(), int(W * 0.7), int(W * 0.05), y + gap * 0.5, "secondary", "medium", 0.12, font_path)
    # Keep everything inside the safe area: shrink a design that runs long, then place it high on the chest.
    top = min(ly.xy[1] for ly in d.layers)
    room = H * 0.87
    if d.bottom() - top > room:
        scale = room / (d.bottom() - top)
        for ly in d.layers:
            cx = ly.xy[0] + ly.mask.width / 2
            ly.mask = ly.mask.resize((max(1, round(ly.mask.width * scale)), max(1, round(ly.mask.height * scale))),
                                     Image.LANCZOS)
            ly.xy = (round(W / 2 + (cx - W / 2) * scale - ly.mask.width / 2), round(top + (ly.xy[1] - top) * scale))
            ly.text_px = round(ly.text_px * scale)
    d.shift(round(H * 0.06 - min(ly.xy[1] for ly in d.layers)))
    return d


def _arc_text(canvas: Image.Image, text: str, font, radius: float, bottom: bool, tracking: float = 0.0) -> None:
    """Letters along a circle centred in `canvas` (upright at the bottom when bottom=True)."""
    cx, cy = canvas.width / 2, canvas.height / 2
    gap = font.size * tracking
    widths = [font.getlength(ch) + gap for ch in text]
    span = sum(widths) / radius
    angle = math.pi / 2 + span / 2 if bottom else -math.pi / 2 - span / 2
    for ch, w in zip(text, widths, strict=True):
        step = w / radius
        mid = angle - step / 2 if bottom else angle + step / 2
        glyph = Image.new("L", (int(font.size * 1.6), int(font.size * 1.6)), 0)
        ImageDraw.Draw(glyph).text((glyph.width / 2, glyph.height / 2), ch, font=font, fill=255, anchor="mm")
        deg = math.degrees(mid)
        glyph = glyph.rotate(90 - deg if bottom else -(deg + 90), resample=Image.BICUBIC)
        x, y = cx + radius * math.cos(mid) - glyph.width / 2, cy + radius * math.sin(mid) - glyph.height / 2
        region = canvas.crop((int(x), int(y), int(x) + glyph.width, int(y) + glyph.height))
        canvas.paste(ImageChops.lighter(region, glyph), (int(x), int(y)))
        angle = angle - step if bottom else angle + step


# ---- rendering + checks ----------------------------------------------------------------------

def inks(palette: str, dark_garment: bool) -> dict[str, str]:
    stripes, dark, light = PALETTES.get(palette, PALETTES["mono"])
    primary, secondary, accent = dark if dark_garment else light
    out = {"primary": primary, "secondary": secondary, "accent": accent}
    for k, c in enumerate(stripes):
        out[f"stripe{k}"] = c if dark_garment else _deepen(c)
    return out


def render(design: Design, colors: dict[str, str]) -> Image.Image:
    canvas = Image.new("RGBA", (design.width, design.height), (0, 0, 0, 0))
    for ly in design.layers:
        fill = Image.new("RGBA", ly.mask.size, (*rgb(colors[ly.ink]), 255))
        canvas.paste(fill, ly.xy, ly.mask)
    return canvas


def ink_shares(design: Design) -> dict[str, float]:
    total: dict[str, float] = {}
    for ly in design.layers:
        total[ly.ink] = total.get(ly.ink, 0) + sum(i * c for i, c in enumerate(ly.mask.histogram())) / 255
    s = sum(total.values()) or 1
    return {k: v / s for k, v in total.items()}


def check(design: Design, image: Image.Image, colors_by_garment: dict[str, dict[str, str]],
          px: tuple[int, int]) -> tuple[list[ProductCheck], list[str]]:
    """The print-file checks, and the garment colours that pass contrast."""
    checks: list[ProductCheck] = []
    W, H = image.size
    checks.append(ProductCheck(name="print_file", ok=tuple(px) == (W, H),
                               detail=f"{W}x{H} px = {W / DPI:.1f} x {H / DPI:.1f} in at {DPI} DPI"))
    alpha = image.getchannel("A")
    corners = [alpha.getpixel(p) for p in ((0, 0), (W - 1, 0), (0, H - 1), (W - 1, H - 1))]
    checks.append(ProductCheck(name="transparent_background", ok=max(corners) == 0,
                               detail="no background box will be printed" if max(corners) == 0 else "corners are not transparent"))
    small = alpha.resize((W // 10, H // 10))
    pixels = getattr(small, "get_flattened_data", small.getdata)()      # Pillow 13 renamed getdata
    coverage = sum(1 for v in pixels if v > 40) / (small.width * small.height)
    checks.append(ProductCheck(name="ink_coverage", ok=0.03 <= coverage <= 0.55,
                               detail=f"{coverage:.0%} of the print area (3-55 %: visible, not a heavy plastic slab)"))
    box = alpha.getbbox() or (0, 0, 0, 0)
    margin = int(W * 0.025)
    inside = box[0] >= margin and box[1] >= margin and box[2] <= W - margin and box[3] <= H - margin
    checks.append(ProductCheck(name="safe_margins", ok=inside,
                               detail=f"artwork {box[2] - box[0]}x{box[3] - box[1]} px, ≥{margin} px from every edge"))
    texts = [ly.text_px for ly in design.layers if ly.text_px]
    smallest = min(texts, default=MIN_TEXT_PX)
    checks.append(ProductCheck(name="text_size", ok=smallest >= MIN_TEXT_PX,
                               detail=f"smallest letters {smallest / DPI * 25.4:.1f} mm tall (≥ {MIN_TEXT_PX / DPI * 25.4:.1f} mm prints sharp)"))
    shares = ink_shares(design)
    passing = []
    for garment, colors in colors_by_garment.items():
        g = garment_hex(garment)
        worst_main = contrast(colors["primary"], g)
        others = [contrast(colors[k], g) for k, share in shares.items() if k != "primary" and share >= 0.05]
        worst_other = min(others, default=99)
        ok = worst_main >= MIN_CONTRAST and worst_other >= MIN_ACCENT_CONTRAST
        if ok:
            passing.append(garment)
        checks.append(ProductCheck(name=f"contrast_{slug(garment)}", ok=ok,
                                   detail=f"on {garment}: main ink {worst_main:.1f}:1 (≥ {MIN_CONTRAST}), "
                                          f"other inks ≥ {min(worst_other, 99):.1f}:1"))
    return checks, passing


# ---- mockups ----------------------------------------------------------------------------------

TEE_SHAPE = [(280, 118), (395, 92), (500, 150), (605, 92), (720, 118), (905, 300), (835, 398), (738, 340),
             (748, 935), (252, 935), (262, 340), (165, 398), (95, 300)]
CHEST = (300, 205, 700, 685)     # where the 15 x 18 in print area sits on the drawn tee (1000 x 1000 space)


def _tee_mask(size: int) -> Image.Image:
    big = Image.new("L", (size * 2, size * 2), 0)
    d = ImageDraw.Draw(big)
    k = size * 2 / 1000
    pts = []
    for x, y in TEE_SHAPE:
        if (x, y) == (500, 150):      # the neckline: a curve from the right shoulder to the left one
            for t in range(1, 20):
                a = math.pi * t / 20
                pts.append(((500 + 105 * math.cos(a)) * k, (92 + 58 * math.sin(a)) * k))
            continue
        pts.append((x * k, y * k))
    d.polygon(pts, fill=255)
    return big.resize((size, size), Image.LANCZOS)


def mockup(design_img: Image.Image, garment: str, size: tuple[int, int] = (1080, 1350), brand: str = "") -> Image.Image:
    W, H = size
    bg = Image.new("RGB", size, "#ecebe7")
    grad = Image.linear_gradient("L").resize(size)
    bg = Image.composite(Image.new("RGB", size, "#d9d7d2"), bg, grad)
    shape_px = int(min(W, H / 1.0) * 0.98)
    tee = _tee_mask(shape_px)
    ox, oy = (W - shape_px) // 2, int((H - shape_px) * 0.55)
    shadow = Image.new("L", size, 0)
    shadow.paste(tee, (ox + 6, oy + 16))
    shadow = shadow.filter(ImageFilter.GaussianBlur(18)).point(lambda v: int(v * 0.35))
    bg = Image.composite(Image.new("RGB", size, "#8f8c86"), bg, shadow)
    color = Image.new("RGB", (shape_px, shape_px), garment_hex(garment))
    # fabric shading: lighter in the middle, darker toward the sides and the hem
    shade = Image.radial_gradient("L").resize((shape_px, shape_px)).point(lambda v: 255 - int(v * 0.22))
    noise = Image.effect_noise((shape_px, shape_px), 18).point(lambda v: 128 + (v - 128) // 6)
    fabric = ImageChops.multiply(color, Image.merge("RGB", [shade] * 3))
    fabric = ImageChops.overlay(fabric, Image.merge("RGB", [noise] * 3))
    k = shape_px / 1000
    box = [int(v * k) for v in CHEST]
    art = design_img.resize((box[2] - box[0], box[3] - box[1]), Image.LANCZOS)
    art_rgb, art_a = art.convert("RGB"), art.getchannel("A").point(lambda v: int(v * 0.96))
    shade_box = Image.merge("RGB", [shade.crop(box)] * 3)
    art_rgb = ImageChops.multiply(art_rgb, shade_box.point(lambda v: min(255, v + 30)))
    fabric.paste(art_rgb, box[:2], art_a)
    collar = Image.new("L", (shape_px, shape_px), 0)
    ImageDraw.Draw(collar).arc([int(395 * k), int(34 * k), int(605 * k), int(150 * k)], 8, 172,
                               fill=255, width=max(4, int(9 * k)))
    fabric = Image.composite(ImageChops.multiply(fabric, Image.new("RGB", fabric.size, "#b0b0b0")), fabric,
                             collar.filter(ImageFilter.GaussianBlur(2)))
    bg.paste(fabric, (ox, oy), tee)
    if brand:
        f = _font(max(18, W // 40), "medium")
        ImageDraw.Draw(bg).text((W / 2, H - H * 0.035), brand.upper(), font=f, fill="#7d7a74", anchor="mm")
    return bg


# ---- one tee, end to end ------------------------------------------------------------------------

@dataclass
class TeeResult:
    files: dict[str, str]
    checks: list[ProductCheck]
    colors: list[str]              # garment colours that pass
    specs: dict[str, str]


def make(idea: TeeIdea, out: Path, garments: list[str], px: tuple[int, int] = (4500, 5400), font_path: str = "",
         brand: str = "") -> TeeResult:
    out.mkdir(parents=True, exist_ok=True)
    W, H = px
    design = layout(idea, W, H, font_path)
    files: dict[str, str] = {}
    images = {}
    for version, dark in (("dark", True), ("light", False)):
        colors = inks(idea.palette, dark)
        img = render(design, colors)
        path = out / f"print_{version}.png"           # print_dark = for dark garments (light inks)
        img.save(path, dpi=(DPI, DPI), optimize=True)
        files[f"print_{version}"] = str(path)
        images[version] = (img, colors)
    by_garment = {g: images["dark" if is_dark(g) else "light"][1] for g in garments}
    checks, passing = check(design, images["dark"][0], by_garment, px)
    # The light version has the same geometry; check its background too.
    if images["light"][0].getchannel("A").getpixel((0, 0)) != 0:
        checks.append(ProductCheck(name="transparent_background_light", ok=False, detail="corners are not transparent"))
    hero_garment = passing[0] if passing else (garments[0] if garments else "black")
    for g in passing or garments[:1]:
        art = images["dark" if is_dark(g) else "light"][0]
        mk = mockup(art, g, (1080, 1350), brand)
        path = out / f"mockup_{slug(g)}.jpg"
        mk.save(path, quality=90)
        files[f"mockup_{slug(g)}"] = str(path)
    hero = mockup(images["dark" if is_dark(hero_garment) else "light"][0], hero_garment, (1080, 1080), brand)
    hero.save(out / "hero.jpg", quality=90)
    files["hero"] = str(out / "hero.jpg")
    specs = {"print size": f"{W / DPI:.0f} x {H / DPI:.0f} in, {DPI} DPI, transparent PNG",
             "colours": ", ".join(passing) or "none pass contrast",
             "style": f"{idea.style} · {idea.motif} · {idea.palette} palette",
             "versions": "light inks on dark garments, dark inks on light garments"}
    return TeeResult(files=files, checks=checks, colors=passing, specs=specs)
