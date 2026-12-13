"""A short vertical promo for one product (Reels / TikTok), made on this machine at no cost.

3D prints: the hero shot under a hook line -> a full turntable spin while the selling points pop in ->
the detail shots -> a price + order card. T-shirts: the hero mockup under a hook line -> every colour ->
the print up close -> the card. Frames are drawn with Pillow and piped straight into ffmpeg; the music is
an original synthesised bed (jingle.py) with the channel's whooshes on the cuts (video/sfx.py).
"""

from __future__ import annotations

import contextlib
import subprocess
import tempfile
import zlib
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter

from .tee import _font, luminance, rgb

W, H, FPS = 1080, 1920, 30
XFADE = 0.24                     # crossfade between scenes
MAX_BYTES = 3_900_000            # stays under the cloud dashboard's media limit
TEXT_TOP = 300                   # below the Reels / TikTok header
RENDER_SCALE = 1.3               # studio renders have wide margins: show the product bigger
CURRENCY = {"USD": "$", "EUR": "€", "GBP": "£", "CAD": "CA$", "AUD": "A$", "ILS": "₪", "JPY": "¥", "INR": "₹"}


def money(value: float, currency: str) -> str:
    sym = CURRENCY.get((currency or "").upper())
    return f"{sym}{value:,.2f}" if sym else f"{value:,.2f} {currency.upper()}"


@dataclass
class PromoCopy:
    headline: str                        # the hook over the first shot (under ~28 characters reads best)
    subline: str = ""
    points: list[str] = field(default_factory=list)   # up to 3 selling points, popping in one by one
    price: str = ""                      # "$14.99"
    cta: str = "Shop now · link in bio"
    whatsapp: bool = False               # the order button in WhatsApp green with a chat bubble
    brand: str = ""
    note: str = ""                       # small print on the card ("3D render · printed to order")
    badge: str = ""                      # a small label during the second scene ("360°", "4 colours")


@dataclass
class PromoResult:
    video: Path
    cover: Path
    duration: float
    size_bytes: int


# ---- easing + small drawing helpers -----------------------------------------------------------------

def clamp(x: float, lo: float = 0.0, hi: float = 1.0) -> float:
    return lo if x < lo else hi if x > hi else x


def ease_out(x: float) -> float:
    x = clamp(x)
    return 1 - (1 - x) ** 3


def back_out(x: float) -> float:
    x = clamp(x)
    c = 1.70158
    return 1 + (c + 1) * (x - 1) ** 3 + c * (x - 1) ** 2


def faded(layer: Image.Image, alpha: float) -> Image.Image:
    if alpha >= 0.999:
        return layer
    out = layer.copy()
    out.putalpha(layer.getchannel("A").point(lambda v: int(v * clamp(alpha))))
    return out


def text_color(bg: tuple[int, int, int]) -> str:
    return "#141414" if luminance("#{:02x}{:02x}{:02x}".format(*bg)) > 0.42 else "#ffffff"


def fit_font(text: str, max_w: int, size: int, weight: str = "bold", min_size: int = 34):
    while True:
        font = _font(size, weight)
        if font.getlength(text) <= max_w or size <= min_size:
            return font
        size -= 4


def wrap(text: str, max_w: int, size: int, weight: str = "bold") -> tuple[list[str], object]:
    """One line if it fits at a readable size, else two balanced lines."""
    font = fit_font(text, max_w, size, weight, min_size=int(size * 0.72))
    if font.getlength(text) <= max_w or " " not in text.strip():
        return [text], fit_font(text, max_w, size, weight)
    words = text.split()
    best = min(range(1, len(words)), key=lambda k: abs(len(" ".join(words[:k])) - len(" ".join(words[k:]))))
    lines = [" ".join(words[:best]), " ".join(words[best:])]
    font = _font(size, weight)
    while max(font.getlength(line) for line in lines) > max_w and size > 34:
        size -= 4
        font = _font(size, weight)
    return lines, font


def text_layer(text: str, size: int, color: str, weight: str = "bold", max_w: int = W - 150,
               shadow: bool = True, spacing: float = 1.08) -> Image.Image:
    lines, font = wrap(text, max_w, size, weight)
    asc, desc = font.getmetrics()
    line_h = int((asc + desc) * spacing)
    width = int(max(font.getlength(line) for line in lines)) + 40
    height = line_h * len(lines) + 40
    layer = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    if shadow:          # white type gets a soft dark shadow, dark type a faint light halo
        sh = Image.new("RGBA", layer.size, (0, 0, 0, 0))
        d = ImageDraw.Draw(sh)
        glow = (0, 0, 0, 125) if luminance(color) > 0.5 else (255, 255, 255, 90)
        for i, line in enumerate(lines):
            d.text((width / 2, 20 + i * line_h + 4), line, font=font, anchor="ma", fill=glow)
        layer = Image.alpha_composite(layer, sh.filter(ImageFilter.GaussianBlur(7)))
    d = ImageDraw.Draw(layer)
    for i, line in enumerate(lines):
        d.text((width / 2, 20 + i * line_h), line, font=font, anchor="ma", fill=color)
    return layer


def pill(text: str, size: int, fill: str, ink: str, icon: str = "", icon_color: str = "#1fbf6b",
         pad: tuple[int, int] = (34, 20)) -> Image.Image:
    font = _font(size, "bold")
    tw = int(font.getlength(text))
    asc, desc = font.getmetrics()
    icon_w = int(size * 1.25) if icon else 0
    w, h = tw + icon_w + 2 * pad[0], asc + desc + 2 * pad[1]
    scale = 2                                                   # draw at 2x for smooth edges
    big = Image.new("RGBA", (w * scale, (h + 12) * scale), (0, 0, 0, 0))
    d = ImageDraw.Draw(big)
    d.rounded_rectangle((0, 6 * scale, w * scale - 1, (h + 6) * scale), radius=h * scale // 2,
                        fill=(0, 0, 0, 50))                     # a soft drop under the pill
    big = big.filter(ImageFilter.GaussianBlur(5 * scale))
    d = ImageDraw.Draw(big)
    d.rounded_rectangle((0, 0, w * scale - 1, h * scale), radius=h * scale // 2, fill=fill)
    cy = h * scale / 2
    if icon == "check":
        cx, r = (pad[0] + size * 0.48) * scale, size * 0.48 * scale
        d.ellipse((cx - r, cy - r, cx + r, cy + r), fill=icon_color)
        d.line([(cx - r * 0.45, cy + r * 0.02), (cx - r * 0.1, cy + r * 0.38), (cx + r * 0.5, cy - r * 0.34)],
               fill="white", width=int(r * 0.26), joint="curve")
    elif icon == "chat":
        cx, r = (pad[0] + size * 0.5) * scale, size * 0.5 * scale
        d.ellipse((cx - r, cy - r, cx + r, cy + r), fill=ink)
        d.polygon([(cx - r * 0.85, cy + r * 0.45), (cx - r * 1.05, cy + r * 1.05), (cx - r * 0.2, cy + r * 0.85)], fill=ink)
        d.ellipse((cx - r * 0.72, cy - r * 0.72, cx + r * 0.72, cy + r * 0.72), fill=fill)
        for k in (-1, 0, 1):
            d.ellipse((cx + k * r * 0.36 - r * 0.11, cy - r * 0.11, cx + k * r * 0.36 + r * 0.11, cy + r * 0.11), fill=ink)
    d.text(((pad[0] + icon_w) * scale, cy), text, font=_font(size * scale, "bold"), anchor="lm", fill=ink)
    return big.resize((w, h + 12), Image.LANCZOS)


def rounded(img: Image.Image, radius: int) -> Image.Image:
    mask = Image.new("L", (img.width * 2, img.height * 2), 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, mask.width - 1, mask.height - 1), radius=radius * 2, fill=255)
    out = img.convert("RGBA")
    out.putalpha(mask.resize(img.size, Image.LANCZOS))
    return out


def vgradient(top: tuple[int, int, int], bottom: tuple[int, int, int], size: tuple[int, int]) -> Image.Image:
    col = Image.new("RGB", (1, 256))
    for y in range(256):
        k = y / 255
        col.putpixel((0, y), tuple(int(a + (b - a) * k) for a, b in zip(top, bottom, strict=True)))
    return col.resize(size, Image.BILINEAR)


def shade(c: tuple[int, int, int], k: float) -> tuple[int, int, int]:
    return tuple(int(clamp(v * k, 0, 255)) for v in c)


# ---- a product image on the 9:16 canvas -------------------------------------------------------------

class Plate:
    """A product image on the full 9:16 canvas: the image's own backdrop is extended up and down (sampled
    from its top and bottom rows) and the seams feathered, so the frame reads as one seamless studio."""

    def __init__(self, img: Image.Image, scale: float = 1.12, center_y: int = 960):
        img = img.convert("RGB")
        self.base_w = int(W * scale)
        self.base_h = int(img.height * self.base_w / img.width)
        self.img = img.resize((self.base_w, self.base_h), Image.LANCZOS)
        self.center_y = center_y
        strip = 6
        top = self.img.crop((0, 0, self.base_w, strip)).resize((1, 1), Image.BOX).getpixel((0, 0))
        bottom = self.img.crop((0, self.base_h - strip, self.base_w, self.base_h)).resize((1, 1), Image.BOX).getpixel((0, 0))
        self.top_color, self.bottom_color = top, bottom
        y0 = max(1, center_y - self.base_h // 2)
        y1 = min(H - 1, center_y + self.base_h // 2)
        self.bg = Image.new("RGB", (W, H))
        self.bg.paste(vgradient(shade(top, 1.04), top, (W, y0)), (0, 0))
        self.bg.paste(vgradient(top, bottom, (W, max(1, y1 - y0))), (0, y0))
        self.bg.paste(vgradient(bottom, shade(bottom, 0.9), (W, H - y1)), (0, y1))
        self.mask = self._feather(self.base_w, self.base_h)

    @staticmethod
    def _feather(w: int, h: int, edge: int = 90) -> Image.Image:
        col = Image.new("L", (1, h), 255)
        for y in range(min(edge, h // 2)):
            v = int(255 * (y / edge) ** 1.5)
            col.putpixel((0, y), v)
            col.putpixel((0, h - 1 - y), v)
        return col.resize((w, h))

    def frame(self, zoom: float = 1.0, img: Image.Image | None = None) -> Image.Image:
        src = img if img is not None else self.img
        canvas = self.bg.copy()
        w, h = int(self.base_w * zoom), int(self.base_h * zoom)
        scaled = src.resize((w, h), Image.BILINEAR) if (w, h) != src.size else src
        mask = self.mask.resize((w, h), Image.BILINEAR) if (w, h) != self.mask.size else self.mask
        canvas.paste(scaled, ((W - w) // 2, self.center_y - h // 2), mask)
        return canvas

    @property
    def ink(self) -> str:
        return text_color(self.top_color)


# ---- scenes -----------------------------------------------------------------------------------------

@dataclass
class Scene:
    seconds: float
    draw: Callable[[float], Image.Image]       # local time in seconds -> RGBA frame


def overlay(canvas: Image.Image, layer: Image.Image, cx: int, top: int, t: float, start: float,
            dur: float = 0.35, rise: int = 46) -> None:
    """Fade + slide a layer in from below, centred on cx."""
    if t < start:
        return
    p = ease_out((t - start) / dur)
    canvas.alpha_composite(faded(layer, p), (int(cx - layer.width / 2), int(top + (1 - p) * rise)))


def hook_scene(plate: Plate, copy: PromoCopy, seconds: float) -> Scene:
    head = text_layer(copy.headline, 96, plate.ink)
    sub = text_layer(copy.subline, 50, plate.ink, weight="medium") if copy.subline else None

    def draw(t: float) -> Image.Image:
        canvas = plate.frame(1.12 - 0.12 * ease_out(t / seconds)).convert("RGBA")
        overlay(canvas, head, W // 2, TEXT_TOP, t, 0.06)
        if sub:
            overlay(canvas, sub, W // 2, TEXT_TOP + head.height - 14, t, 0.38)
        return canvas
    return Scene(seconds, draw)


def points_layers(copy: PromoCopy) -> list[Image.Image]:
    return [pill(p, 44, "#ffffff", "#141414", icon="check") for p in copy.points[:3]]


def spin_scene(plate: Plate, frames: list[Path], copy: PromoCopy, seconds: float) -> Scene:
    imgs = [Image.open(f).convert("RGB").resize((plate.base_w, plate.base_h), Image.LANCZOS) for f in frames]
    pills = points_layers(copy)
    badge = pill(copy.badge, 36, "#141414", "#ffffff") if copy.badge else None

    def draw(t: float) -> Image.Image:
        pos = (t / seconds) * len(imgs)                          # one full turn over the scene
        i = int(pos) % len(imgs)
        frac = pos - int(pos)
        img = Image.blend(imgs[i], imgs[(i + 1) % len(imgs)], frac) if frac > 0.02 else imgs[i]
        canvas = plate.frame(1.0, img).convert("RGBA")
        if badge:
            overlay(canvas, badge, W // 2, TEXT_TOP + 10, t, 0.1, rise=20)
        for k, layer in enumerate(pills):
            overlay(canvas, layer, W // 2, 1300 + k * 92, t, 0.3 + k * 0.75)
        return canvas
    return Scene(seconds, draw)


def slides_scene(plates: list[Plate], copy: PromoCopy, seconds: float, zoom: float = 0.07,
                 show_points: bool = False) -> Scene:
    """Each image in turn with a slow push-in, crossfading into the next."""
    each = seconds / len(plates)
    pills = points_layers(copy) if show_points else []
    badge = pill(copy.badge, 36, "#141414", "#ffffff") if copy.badge and show_points else None

    def frame_of(k: int, local: float) -> Image.Image:
        return plates[k].frame(1.0 + zoom * ease_out(local / (each + XFADE)))

    def draw(t: float) -> Image.Image:
        k = min(int(t / each), len(plates) - 1)
        local = t - k * each
        img = frame_of(k, local)
        if k + 1 < len(plates) and local > each - XFADE:
            img = Image.blend(img, frame_of(k + 1, 0.0), (local - (each - XFADE)) / XFADE)
        canvas = img.convert("RGBA")
        if badge:
            overlay(canvas, badge, W // 2, TEXT_TOP + 10, t, 0.1, rise=20)
        for j, layer in enumerate(pills):
            overlay(canvas, layer, W // 2, 1300 + j * 92, t, 0.3 + j * 0.7)
        return canvas
    return Scene(seconds, draw)


def card_scene(hero: Image.Image, copy: PromoCopy, seconds: float, accent: str, crop: float = 1.0) -> Scene:
    acc = rgb(accent)
    bg = vgradient((20, 20, 22), shade(acc, 0.32), (W, H))
    glow = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    ImageDraw.Draw(glow).ellipse((W * 0.1, 360, W * 0.9, 1160), fill=(*acc, 70))
    bg = Image.alpha_composite(bg.convert("RGBA"), glow.filter(ImageFilter.GaussianBlur(120)))
    if crop < 1.0:                                                # a studio render: fill the card with the product
        cw, ch = int(hero.width * crop), int(hero.height * crop)
        hero = hero.crop(((hero.width - cw) // 2, (hero.height - ch) // 2, (hero.width + cw) // 2, (hero.height + ch) // 2))
    card = rounded(hero.convert("RGB").resize((720, int(720 * hero.height / hero.width)), Image.LANCZOS), 44)
    if card.height > 820:                                          # a 4:5 mockup: keep it on screen
        card = rounded(hero.convert("RGB").resize((int(820 * hero.width / hero.height), 820), Image.LANCZOS), 44)
    price = text_layer(copy.price, 132, "#ffffff") if copy.price else None
    cta = pill(copy.cta, 46, "#25d366" if copy.whatsapp else "#ffffff", "#ffffff" if copy.whatsapp else "#141414",
               icon="chat" if copy.whatsapp else "", pad=(44, 26))
    brand = text_layer(copy.brand, 40, "#ffffff", weight="medium", shadow=False) if copy.brand else None
    note = text_layer(copy.note, 30, "#b9b9be", weight="medium", shadow=False) if copy.note else None
    card_top = 250

    def draw(t: float) -> Image.Image:
        canvas = bg.copy()
        s = 0.86 + 0.14 * back_out(t / 0.42)
        c = card.resize((max(1, int(card.width * s)), max(1, int(card.height * s))), Image.BILINEAR)
        canvas.alpha_composite(faded(c, ease_out(t / 0.2)),
                               ((W - c.width) // 2, card_top + (card.height - c.height) // 2))
        y = card_top + card.height + 40
        if price:
            overlay(canvas, price, W // 2, y, t, 0.22, rise=30)
            y += price.height - 6
        if t >= 0.42:                                             # the button pops
            k = back_out((t - 0.42) / 0.35)
            b = cta.resize((max(1, int(cta.width * k)), max(1, int(cta.height * k))), Image.BILINEAR)
            canvas.alpha_composite(faded(b, ease_out((t - 0.42) / 0.2)), ((W - b.width) // 2, y + (cta.height - b.height) // 2))
        y += cta.height + 34
        if brand:
            overlay(canvas, brand, W // 2, y, t, 0.6, rise=14)
            y += brand.height - 18
        if note:
            overlay(canvas, note, W // 2, y, t, 0.7, rise=10)
        return canvas
    return Scene(seconds, draw)


# ---- assembly ---------------------------------------------------------------------------------------

def timeline(scenes: list[Scene]) -> tuple[list[float], float]:
    starts, t = [], 0.0
    for i, scene in enumerate(scenes):
        starts.append(t)
        t += scene.seconds - (XFADE if i < len(scenes) - 1 else 0)
    return starts, t


def frame_at(scenes: list[Scene], starts: list[float], t: float) -> Image.Image:
    active = [i for i, s in enumerate(starts) if s <= t < s + scenes[i].seconds] or [len(scenes) - 1]
    i = active[-1]
    img = scenes[i].draw(t - starts[i]).convert("RGB")
    if len(active) > 1:
        j = active[-2]
        prev = scenes[j].draw(t - starts[j]).convert("RGB")
        img = Image.blend(prev, img, clamp((t - starts[i]) / XFADE))
    return img


def sound(scenes: list[Scene], starts: list[float], total: float, work: Path, seed: int) -> list[Path]:
    """The music bed and the effects track (either may be missing: numpy or ffmpeg trouble never stops a promo)."""
    from ..config import SoundDesignConfig
    from ..video import sfx
    from . import jingle

    tracks = []
    with contextlib.suppress(Exception):     # no numpy: the promo still gets its effects
        tracks.append(jingle.make(total, work / "music.wav", seed=seed))
    cuts = [s + XFADE / 2 for s in starts[1:]]
    durations = [b - a for a, b in zip([0.0, *cuts], [*cuts, total], strict=True)]
    effects = sfx.build(durations, work / "sfx.wav", SoundDesignConfig())
    if effects:
        tracks.append(effects)
    return tracks


def encode(scenes: list[Scene], out: Path, cover_at: float, seed: int) -> PromoResult:
    starts, total = timeline(scenes)
    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        tracks = sound(scenes, starts, total, work, seed)
        kbps = int(min(2600, (MAX_BYTES * 8 / total - 140_000) / 1000))
        cmd = ["ffmpeg", "-y", "-loglevel", "error", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{W}x{H}",
               "-r", str(FPS), "-i", "-"]
        for track in tracks:
            cmd += ["-i", str(track)]
        if len(tracks) == 2:
            audio = ("[1:a]volume=0.85[m];[m][2:a]amix=inputs=2:normalize=0:duration=first,"
                     "loudnorm=I=-14:TP=-1.5:LRA=11,aresample=48000[a]")
        elif tracks:
            audio = "[1:a]loudnorm=I=-14:TP=-1.5:LRA=11,aresample=48000[a]"
        else:
            audio = f"anullsrc=r=48000:cl=stereo,atrim=0:{total:.3f}[a]"
        cmd += ["-filter_complex", audio, "-map", "0:v", "-map", "[a]",
                "-c:v", "libx264", "-preset", "medium", "-profile:v", "high", "-pix_fmt", "yuv420p",
                "-b:v", f"{kbps}k", "-maxrate", f"{int(kbps * 1.2)}k", "-bufsize", f"{kbps * 2}k", "-g", str(FPS * 2),
                "-c:a", "aac", "-b:a", "128k", "-ar", "48000", "-movflags", "+faststart", "-t", f"{total:.3f}", str(out)]
        proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=subprocess.PIPE)
        cover = out.with_name("cover.jpg")
        frames = int(round(total * FPS))
        try:
            for n in range(frames):
                t = n / FPS
                img = frame_at(scenes, starts, t)
                if abs(t - cover_at) < 0.5 / FPS:
                    img.save(cover, "JPEG", quality=90)
                proc.stdin.write(img.tobytes())
            proc.stdin.close()
        except BrokenPipeError:
            pass
        err = proc.stderr.read().decode("utf-8", "replace")
        if proc.wait() != 0 or not out.exists():
            raise RuntimeError(f"ffmpeg could not encode the promo: {err[-600:]}")
        if not cover.exists():
            frame_at(scenes, starts, min(cover_at, total - 0.1)).save(cover, "JPEG", quality=90)
    return PromoResult(video=out, cover=cover, duration=round(total, 2), size_bytes=out.stat().st_size)


def seed_of(text: str) -> int:
    return zlib.crc32(text.encode("utf-8")) & 0x7FFFFFFF


def scaled(lengths: list[float], seconds: float) -> list[float]:
    """Scene lengths stretched so the promo, crossfades included, lasts exactly `seconds`."""
    k = (seconds + XFADE * (len(lengths) - 1)) / sum(lengths)
    return [x * k for x in lengths]


def print_promo(files: dict[str, str], copy: PromoCopy, out: Path, seconds: float = 10.0,
                accent: str = "#ffcc33", seed: int = 7) -> PromoResult:
    """3D print: hero + hook, the turntable with the points, the detail shots, the card."""
    hero = Image.open(files["hero"])
    plate = Plate(hero, scale=RENDER_SCALE)
    frames = sorted(Path(files["turntable"]).glob("*.png")) if files.get("turntable") else []
    details = [Plate(Image.open(files[k]), scale=RENDER_SCALE) for k in ("angle2", "angle3") if files.get(k)]
    spin = len(frames) >= 8
    lengths = scaled([1.9, 3.7 if spin else 2.6, *([2.3] if details else []), 2.6], seconds)
    scenes = [hook_scene(plate, copy, lengths[0]),
              spin_scene(Plate(Image.open(frames[0]), scale=RENDER_SCALE), frames, copy, lengths[1]) if spin else
              slides_scene([plate], copy, lengths[1], zoom=0.1, show_points=True)]
    if details:
        scenes.append(slides_scene(details, copy, lengths[2]))
    scenes.append(card_scene(hero, copy, lengths[-1], accent, crop=0.78))
    return encode(scenes, out, cover_at=1.2, seed=seed)


def tee_promo(files: dict[str, str], copy: PromoCopy, out: Path, seconds: float = 10.0,
              accent: str = "#ffcc33", seed: int = 7) -> PromoResult:
    """T-shirt: hero mockup + hook, every colour with the points, the print up close, the card."""
    mockups = [Path(v) for k, v in files.items() if k.startswith("mockup_") and Path(v).is_file()]
    first = Image.open(mockups[0] if mockups else files["hero"])
    plates = [Plate(Image.open(m), scale=1.0, center_y=1000) for m in mockups] or [Plate(first, scale=1.0)]
    art_key = "print_dark" if files.get("print_dark") else "print_light" if files.get("print_light") else ""
    lengths = scaled([2.0, 3.4, *([2.0] if art_key else []), 2.6], seconds)
    scenes = [hook_scene(plates[0], copy, lengths[0]),
              slides_scene(plates[1:] or plates, copy, lengths[1], zoom=0.05, show_points=True)]
    if art_key:
        art = Image.open(files[art_key]).convert("RGBA")
        art.thumbnail((900, 1080), Image.LANCZOS)
        ground = (22, 22, 24) if art_key == "print_dark" else (238, 236, 232)
        board = Image.new("RGB", (W, W), ground)
        board.paste(art, ((W - art.width) // 2, (W - art.height) // 2), art)
        scenes.append(slides_scene([Plate(board, scale=1.0)], copy, lengths[2], zoom=0.16))
    scenes.append(card_scene(first, copy, lengths[-1], accent))
    return encode(scenes, out, cover_at=1.2, seed=seed)
