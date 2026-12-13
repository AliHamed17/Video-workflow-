"""3D-printable products: Blender (headless) builds, checks and renders them; this side prices them and
packs the files a buyer or a print shop needs.

    blender -b --factory-startup -noaudio -P shop/blender_job.py -- spec.json result.json

What comes out of one product:
* model.stl (mm) and model.glb, hero / angle renders and a turntable for the promo video,
* slicer-style checks (watertight, normals, fits your bed, flat base, wall and lettering sizes),
* the requirement sheet: size, filament grams, print hours, cost, lowest sensible price,
* print_pack.zip: STL + GLB + renders + print settings + licence — ready to sell as a digital file.
"""

from __future__ import annotations

import json
import math
import re
import shutil
import subprocess
import zipfile
from dataclasses import dataclass
from pathlib import Path

from ..config import Print3DConfig
from ..models import PRINT_TEMPLATES, PrintIdea, ProductCheck
from .tee import bold_font_path

JOB = Path(__file__).with_name("blender_job.py")

# filament colour -> (sRGB hex, roughness, metallic)
FILAMENTS: dict[str, tuple[str, float, float]] = {
    "matte black": ("#1d1d1f", 0.62, 0.0), "white": ("#ececea", 0.42, 0.0), "silver": ("#a9adb2", 0.34, 0.65),
    "gold silk": ("#d4a64a", 0.26, 0.6), "red": ("#c4161c", 0.4, 0.0), "sky blue": ("#5fb4e6", 0.4, 0.0),
    "navy": ("#1f2f5c", 0.45, 0.0), "forest green": ("#2e6b3a", 0.45, 0.0), "orange": ("#f07d1a", 0.4, 0.0),
    "pink": ("#f39ac0", 0.42, 0.0), "purple": ("#6b3fa0", 0.42, 0.0), "marble": ("#d9d6d0", 0.5, 0.0),
}
DEFAULT_SIZES = {"keychain": 60, "ornament": 80, "desk_sign": 150, "phone_stand": 80, "twist_vase": 140}


class BlenderError(RuntimeError):
    pass


class BlenderRunner:
    def __init__(self, binary: str = "blender", timeout_s: int = 1800):
        self.binary, self.timeout_s = binary, timeout_s

    def path(self) -> str | None:
        return shutil.which(self.binary) or (self.binary if Path(self.binary).is_file() else None)

    def available(self) -> bool:
        return self.path() is not None

    def version(self) -> str | None:
        exe = self.path()
        if not exe:
            return None
        try:
            out = subprocess.run([exe, "-b", "--factory-startup", "--version"], capture_output=True, text=True,
                                 timeout=60).stdout
        except (OSError, subprocess.SubprocessError):
            return None
        m = re.search(r"Blender (\d+\.\d+(?:\.\d+)?)", out)
        return m.group(1) if m else None

    def run(self, spec: dict, work: Path) -> dict:
        exe = self.path()
        if not exe:
            raise BlenderError(f"Blender not found ({self.binary}): install it (apt install blender, or "
                               "blender.org) or set shop.print3d.blender to its path")
        work.mkdir(parents=True, exist_ok=True)
        spec_path, result_path = work / "spec.json", work / "result.json"
        result_path.unlink(missing_ok=True)
        spec_path.write_text(json.dumps(spec, indent=1), "utf-8")
        try:
            proc = subprocess.run([exe, "-b", "--factory-startup", "-noaudio", "--python-exit-code", "1",
                                   "-P", str(JOB), "--", str(spec_path), str(result_path)],
                                  capture_output=True, text=True, timeout=self.timeout_s)
        except subprocess.TimeoutExpired as exc:
            raise BlenderError(f"Blender took longer than {self.timeout_s}s") from exc
        (work / "blender.log").write_text((proc.stdout or "")[-20000:] + (proc.stderr or "")[-5000:], "utf-8")
        if not result_path.exists():
            tail = ((proc.stderr or "") + (proc.stdout or ""))[-800:]
            raise BlenderError(f"Blender exited {proc.returncode} without a result: {tail}")
        result = json.loads(result_path.read_text("utf-8"))
        if not result.get("ok"):
            raise BlenderError(result.get("error") or "the Blender job failed")
        return result


def clean_text(text: str, limit: int = 16) -> str:
    return re.sub(r"[^\w .,'&!?#+-]", "", text or "", flags=re.UNICODE).strip()[:limit]


def spec_for(idea: PrintIdea, cfg: Print3DConfig, out: Path, render: bool = True) -> dict:
    template = idea.template if idea.template in PRINT_TEMPLATES else "keychain"
    color = idea.color.strip().lower() if idea.color.strip().lower() in FILAMENTS else "white"
    hex_color, roughness, metallic = FILAMENTS[color]
    size = idea.size_mm if idea.size_mm and idea.size_mm > 0 else DEFAULT_SIZES[template]
    return {
        "template": template, "text": "" if template == "twist_vase" else clean_text(idea.text),
        "size_mm": float(size), "font": bold_font_path(cfg.font) or "", "bed_mm": list(cfg.bed_mm),
        "min_wall_mm": cfg.min_wall_mm, "out_dir": str(out), "render": render, "stills": 3,
        "samples": cfg.samples, "render_px": 1080, "turntable_frames": cfg.turntable_frames if render else 0,
        "turntable_samples": cfg.turntable_samples, "turntable_px": cfg.turntable_px, "layer_mm": 0.2,
        "filament": {"name": color, "hex": hex_color, "roughness": roughness, "metallic": metallic,
                     "marble": color == "marble"},
    }


@dataclass
class PrintResult:
    files: dict[str, str]
    checks: list[ProductCheck]
    specs: dict[str, str]
    price_floor: float
    grams: float
    hours: float
    cost: float
    analysis: dict


def price_round(value: float) -> float:
    """24.13 -> 24.99: the usual shop ending."""
    return math.floor(value) + 0.99 if value > 1 else round(value, 2)


def economics(volume_cm3: float, solid_share: float | None, material: str, cfg: Print3DConfig) -> tuple[float, float, float, float]:
    density = cfg.density.get(material.upper(), cfg.density.get("PLA", 1.24))
    share = solid_share if solid_share is not None else cfg.infill_factor
    grams = volume_cm3 * density * share + 2.0                # + purge / skirt
    hours = grams / max(cfg.grams_per_hour, 0.1)
    cost = grams / 1000 * cfg.cost_per_kg + hours * cfg.machine_per_hour + cfg.packaging
    return round(grams, 1), round(hours, 2), round(cost, 2), round(cost * cfg.markup, 2)


def print_settings(idea: PrintIdea, spec: dict, result: dict, grams: float, hours: float) -> str:
    orientation = {"phone_stand": "on its side (the profile flat on the bed) for strength",
                   "twist_vase": "upright; or in vase / spiralize mode with a 0.6-0.8 mm nozzle",
                   "desk_sign": "on its base, lettering up the slope", "keychain": "flat, lettering up",
                   "ornament": "flat, lettering up"}[spec["template"]]
    material = "PETG" if idea.material.upper() == "PETG" else "PLA"
    return "\n".join([
        f"{idea.title}",
        "",
        f"Model: {spec['template'].replace('_', ' ')} · {' x '.join(f'{d:g}' for d in result['dims_mm'])} mm",
        f"Material: {material} ({spec['filament']['name']}) · about {grams:.0f} g · about {hours:.1f} h",
        f"Orientation: {orientation}",
        "Supports: none · Brim: optional (5 mm) for small parts",
        "Layer height: 0.2 mm (0.12 mm for the finest lettering) · Walls: 3 · Top/bottom: 4 layers",
        f"Infill: {'15 % gyroid' if result.get('solid_share') is None else 'solid by walls'}",
        f"Temperatures: {'230-245 °C nozzle, 70-80 °C bed' if material == 'PETG' else '200-215 °C nozzle, 55-60 °C bed'}",
        "",
        "Checked before sale: " + ", ".join(f"{c['name']} {'✓' if c['ok'] else '✗'}" for c in result["checks"]),
    ]) + "\n"


DENOISE = "nlmeans=s=1.6:p=5:r=11"     # ffmpeg's non-local means: clean flat areas, keep edges
DENOISE_SPIN = "nlmeans=s=4.5:p=7:r=15"   # the turntable has fewer samples and is only seen moving


def _ffmpeg(args: list[str], timeout: int = 600) -> bool:
    try:
        return subprocess.run(["ffmpeg", "-y", "-loglevel", "error", *args], capture_output=True,
                              timeout=timeout, check=False).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def jpeg_stills(files: dict[str, str]) -> dict[str, str]:
    """Blender writes PNGs with some grain (distro builds often lack its denoiser); listings, catalogs and
    WhatsApp want small, clean JPEGs: denoised and saved at high quality (~100-200 KB instead of 1.5 MB)."""
    from PIL import Image

    done = {}
    for key in ("hero", "angle2", "angle3"):
        src = Path(files.get(key) or "")
        if src.suffix.lower() != ".png" or not src.is_file():
            continue
        dst = src.with_suffix(".jpg")
        if not _ffmpeg(["-i", str(src), "-vf", DENOISE, "-q:v", "2", str(dst)]):
            with Image.open(src) as im:
                im.convert("RGB").save(dst, "JPEG", quality=90, optimize=True, progressive=True)
        src.unlink()
        done[key] = str(dst)
    return done


def denoise_frames(folder: Path) -> bool:
    """The turntable frames, cleaned the same way in one ffmpeg pass (in place)."""
    if not sorted(folder.glob("*.png")):
        return False
    tmp = folder / "clean"
    tmp.mkdir(exist_ok=True)
    if not _ffmpeg(["-i", str(folder / "%04d.png"), "-vf", DENOISE_SPIN, str(tmp / "%04d.png")]):
        shutil.rmtree(tmp, ignore_errors=True)
        return False
    for frame in sorted(tmp.glob("*.png")):
        frame.replace(folder / frame.name)
    tmp.rmdir()
    return True


def render_check(hero: str | None) -> ProductCheck:
    """A product shot has a product in it: a frame with almost no tonal range means the camera saw nothing."""
    from PIL import Image

    if not hero or not Path(hero).is_file():
        return ProductCheck(name="renders", ok=False, detail="no hero render was produced")
    with Image.open(hero) as im:
        lo, hi = im.convert("L").resize((128, 128)).getextrema()
    ok = hi - lo >= 40
    return ProductCheck(name="renders", ok=ok, detail=f"studio shots rendered (tonal range {hi - lo})" if ok else
                        f"the hero shot is nearly blank (tonal range {hi - lo}): the product is not in frame")


LICENSE = """Personal-use licence

You may print this model for yourself and for gifts. You may not resell or share the files, or sell prints
of them, without written permission from {brand}.
"""


def make(idea: PrintIdea, cfg: Print3DConfig, out: Path, runner: BlenderRunner | None = None,
         brand: str = "", render: bool = True) -> PrintResult:
    runner = runner or BlenderRunner(cfg.blender, cfg.timeout_s)
    spec = spec_for(idea, cfg, out, render)
    result = runner.run(spec, out)
    grams, hours, cost, floor = economics(result["volume_cm3"], result.get("solid_share"), idea.material, cfg)
    checks = [ProductCheck(**c) for c in result["checks"]]
    checks.append(ProductCheck(name="price_floor", ok=floor <= cfg.max_price,
                               detail=f"costs ≈{cost:.2f} to make; lowest sensible price {floor:.2f} "
                                      f"(cap {cfg.max_price:.2f})"))
    files = {k: v for k, v in result["files"].items() if v}
    if render:
        files.update(jpeg_stills(files))
        checks.append(render_check(files.get("hero")))
        if files.get("turntable") and Path(files["turntable"]).is_dir():
            denoise_frames(Path(files["turntable"]))
    settings = out / "print_settings.txt"
    settings.write_text(print_settings(idea, spec, result, grams, hours), "utf-8")
    files["settings"] = str(settings)
    pack = out / "print_pack.zip"
    with zipfile.ZipFile(pack, "w", zipfile.ZIP_DEFLATED) as zf:
        for key in ("stl", "glb", "hero", "angle2", "angle3", "settings"):
            if key in files and Path(files[key]).is_file():
                zf.write(files[key], Path(files[key]).name)
        zf.writestr("LICENSE.txt", LICENSE.format(brand=brand or "the seller"))
    files["pack"] = str(pack)
    dims = result["dims_mm"]
    specs = {
        "model": f"{spec['template'].replace('_', ' ')}" + (f" · “{spec['text']}”" if spec["text"] else ""),
        "size": " x ".join(f"{d:g}" for d in dims) + " mm",
        "material": f"{'PETG' if idea.material.upper() == 'PETG' else 'PLA'} · {spec['filament']['name']}",
        "filament": f"{grams:.0f} g · {result['volume_cm3']:.1f} cm³",
        "print time": f"≈{hours:.1f} h at {cfg.grams_per_hour:g} g/h",
        "cost to make": f"{cost:.2f} (filament, machine time, packaging)",
        "mesh": f"{result['triangles']:,} triangles · Blender {result.get('blender', '?')}",
    }
    if spec["text"] and idea.personalized:
        specs["personalised"] = f"yes — buyers send their own text (≤ 16 characters; sample “{spec['text']}”)"
    return PrintResult(files=files, checks=checks, specs=specs, price_floor=floor, grams=grams, hours=hours,
                       cost=cost, analysis=result)
