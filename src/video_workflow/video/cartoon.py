"""The animated series renderer: an `Episode` in, a finished vertical reel out, with no video credits.

1. voices — every line is spoken by the character's voice (Kokoro, a local open model), given its treatment
   (pitch, a villain's echo), trimmed and timed; the lines are laid out with story-beat pauses.
2. lip-sync — a per-frame mouth envelope for every speaking character.
3. scene — scenes/cartoon (Three.js) renders any episode: shots, eyelines, expressions and events are planned
   from the episode; headless Chromium records it frame by frame (scenes/capture.js, in parallel shards).
4. sound — an original score built from the story beats, ducked under the dialogue (cartoon_score.py).
5. the reel — loudness-normalised, encoded for Reels/Shorts/TikTok, with a cover frame.

Setup once with `vw cartoon setup` (voice model + scene libraries); see docs/CARTOON.md.
"""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
import threading
from collections.abc import Callable
from dataclasses import dataclass
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from ..config import CartoonConfig
from ..models import Episode

SCENES = Path(__file__).resolve().parents[3] / "scenes"
FPS, SR = 30, 48000
GAP_AFTER = {"none": 0.45, "strain": 2.5, "danger": 2.0, "lights_off": 2.2, "glow": 1.7, "celebrate": 2.6}
Speak = Callable[[str, str, float], tuple]          # (text, voice, speed) -> (float samples, sample rate)


@dataclass
class CartoonResult:
    video: Path
    cover: Path
    duration: float
    timeline: dict


def script_lines(ep: Episode) -> list[dict]:
    """The episode's lines plus the end card the narrator reads (the fact is always read out, never invented)."""
    out = [{"id": f"l{i}", "who": ln.speaker.strip().upper() or "NARR", "text": ln.text.strip(), "emotion": ln.emotion.strip().lower(),
            "beat": ln.beat.strip().lower(), "callout": ln.callout.strip()[:14]} for i, ln in enumerate(ep.lines) if ln.text.strip()]
    for k, text in enumerate([f"Real fact: {ep.fact.strip().rstrip('.')}.", ep.fact_detail.strip()]):
        if text.strip(". "):
            out.append({"id": f"end{k}", "who": "NARR", "text": text, "emotion": "neutral", "beat": "none", "callout": "", "end": True})
    return out


def layout(lines: list[dict], durations: list[float], start: float = 0.6, tail: float = 1.8) -> tuple[list[dict], dict, float]:
    """Place spoken lines on a timeline (pauses where the story needs room) and derive the event times."""
    t, rows, ev, prev = start, [], {}, None
    for ln, dur in zip(lines, durations, strict=True):
        if rows:
            gap = GAP_AFTER.get(prev["beat"], 0.45)
            if ln["who"] != prev["who"]:
                gap = max(gap, 0.5)
            if ln.get("end") and not prev.get("end"):
                gap = max(gap, 2.6)
            t += gap
        row = {**ln, "t0": round(t, 3), "t1": round(t + dur, 3)}
        rows.append(row)
        beat = ln["beat"]
        if beat == "strain":
            ev.setdefault("strain", row["t1"])
        elif beat == "danger":
            ev.setdefault("danger", row["t1"])
        elif beat == "lights_off":
            ev.setdefault("off", round(row["t1"] + 0.18, 3))
        elif beat == "glow":
            ev.setdefault("glow", round(row["t1"] + 0.1, 3))
        elif beat == "celebrate":
            ev.setdefault("party", round(row["t1"] + 0.15, 3))
        if ln.get("end"):
            ev.setdefault("fact", round(row["t0"] - 0.2, 3))
        prev, t = row, t + dur
    villain = [r for r in rows if r["who"] == "VILLAIN"]
    if villain:
        ev.setdefault("danger", round(max(0.5, villain[0]["t0"] - 2.0), 3))
        ev["hunt"], ev["villain_t1"] = villain[0]["t0"], villain[0]["t1"]
    elif "danger" in ev:
        ev["hunt"] = round(ev["danger"] + 2.2, 3)
        ev["villain_t1"] = round(ev["hunt"] + 2.0, 3)
    if "hunt" in ev:
        ev["panic"] = round(ev["villain_t1"] + 0.35, 3)
    if "off" in ev:
        ev["saved"] = round(ev["off"] + 5.0, 3)
    elif villain:                                   # no lights-off: the villain swims away after its last line
        ev["saved"] = round(villain[-1]["t1"] + 1.0, 3)
    if "glow" in ev:
        ev["look"] = round(ev["glow"] - 1.2, 3)
    return rows, ev, round(t + tail, 3)


class CartoonRenderer:
    def __init__(self, cfg: CartoonConfig, speak: Speak | None = None, record: Callable[[Path, Path], int] | None = None,
                 scenes: Path = SCENES):
        self.cfg, self._speak, self.scenes = cfg, speak, scenes
        self.record = record or self._record

    # ---- voices ----------------------------------------------------------------------------
    def speak(self, text: str, voice: str, speed: float):
        if self._speak is None:
            from kokoro_onnx import Kokoro  # optional extra: pip install -e ".[cartoon]"
            d = Path(self.cfg.tts_dir)
            if not (d / "model.onnx").exists():
                raise RuntimeError(f"No voice model in {d}: run `vw cartoon setup` first")
            kokoro = Kokoro(str(d / "model.onnx"), str(d / "voices.npz"))
            self._speak = lambda tx, v, s: kokoro.create(tx, voice=v, speed=s, lang="en-us")
        return self._speak(text, voice, speed)

    def _treat(self, raw: Path, out: Path, spec) -> None:
        import soundfile as sf
        trim = ("silenceremove=start_periods=1:start_threshold=-45dB:start_silence=0.02,areverse,"
                "silenceremove=start_periods=1:start_threshold=-45dB:start_silence=0.06,areverse")
        fx = [trim]
        if self.cfg.voice_fx and spec.pitch:
            fx.append(f"rubberband=pitch={2 ** (spec.pitch / 12):.4f}:formant=shifted")
        if self.cfg.voice_fx:
            fx.append("highpass=f=90,acompressor=threshold=0.2:ratio=3" if not spec.villain else
                      "bass=g=7:f=120,aecho=0.8:0.75:90|170|260:0.35|0.25|0.15,lowpass=f=6500")
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(raw), "-af", ",".join(fx + [f"aresample={SR}"]),
                        "-ac", "1", str(out)], check=True)
        if self.cfg.voice_fx and spec.villain:          # a sub-octave growl under the villain
            sub = out.with_suffix(".sub.wav")
            subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(out), "-af", "rubberband=pitch=0.5,lowpass=f=400,volume=0.55",
                            str(sub)], check=True)
            a, _ = sf.read(out)
            b, _ = sf.read(sub)
            n = min(len(a), len(b))
            sf.write(out, a[:n] + b[:n], SR)

    def voice(self, ep: Episode, work: Path) -> dict:
        """Speak every line, lay them out, mix the dialogue track and the lip-sync envelopes."""
        import numpy as np
        import soundfile as sf
        lines, durations = script_lines(ep), []
        vdir = work / "voices"
        vdir.mkdir(parents=True, exist_ok=True)
        for ln in lines:
            spec = self.cfg.voices.get(ln["who"]) or self.cfg.voices["NARR"]
            speed = spec.speed * (0.92 if ln["emotion"] in ("sad", "whisper") else 1.05 if ln["emotion"] in ("excited", "shout") else 1.0)
            samples, sr = self.speak(ln["text"], spec.voice, speed)
            raw, out = vdir / f"{ln['id']}_raw.wav", vdir / f"{ln['id']}.wav"
            sf.write(raw, samples, sr)
            self._treat(raw, out, spec)
            audio, _ = sf.read(out)
            durations.append(len(audio) / SR)
        rows, events, total = layout(lines, durations)
        n = int(total * SR)
        dialogue = np.zeros((n, 2))
        mouth = {w: [0.0] * int(round(total * FPS)) for w in ("GLIM", "DOT", "VILLAIN")}
        hop = SR // FPS
        for row in rows:
            a, _ = sf.read(vdir / f"{row['id']}.wav")
            i = int(row["t0"] * SR)
            a = a[: max(0, n - i)]
            dialogue[i:i + len(a)] += a[:, None]
            if row["who"] in mouth:
                rms = np.array([np.sqrt(np.mean(a[j:j + hop] ** 2)) for j in range(0, len(a), hop)] or [0.0])
                ref, prev, f0 = float(np.percentile(rms, 90)) or 1.0, 0.0, int(round(row["t0"] * FPS))
                for j, v in enumerate(np.clip(rms / ref, 0, 1.2)):
                    prev += (v - prev) * (0.75 if v > prev else 0.45)      # quick open, softer close
                    if f0 + j < len(mouth[row["who"]]):
                        mouth[row["who"]][f0 + j] = round(min(1.0, float(prev)), 3)
        dialogue /= max(1e-6, float(np.max(np.abs(dialogue)))) / 0.9
        sf.write(work / "dialogue.wav", dialogue, SR)
        has_villain = any(r["who"] == "VILLAIN" for r in rows) or "danger" in events
        timeline = {"fps": FPS, "duration": total, "series": self.cfg.series.upper(), "hook": ep.hook, "lines": rows,
                    "events": events, "mouth": mouth, "glim_glows": "glow" not in events, "has_villain": has_villain,
                    "endcard": {"fact": ep.fact.strip(), "detail": ep.fact_detail.strip(), "question": ep.question.strip(),
                                "brand": self.cfg.brand}}
        (work / "episode.json").write_text(json.dumps(timeline), "utf-8")
        return timeline

    # ---- frames ------------------------------------------------------------------------------
    def _record(self, work: Path, frames: Path) -> int:
        """Serve scenes/ + the work dir, record every frame with headless Chromium in parallel shards."""
        if not (self.scenes / "node_modules" / "three").exists():
            raise RuntimeError("Scene libraries missing: run `vw cartoon setup` (npm install in scenes/)")
        frames.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory() as root:
            (Path(root) / "scenes").symlink_to(self.scenes.resolve())
            (Path(root) / "work").symlink_to(work.resolve())
            quiet = type("Quiet", (SimpleHTTPRequestHandler,), {"log_message": lambda *a: None})
            server = ThreadingHTTPServer(("127.0.0.1", 0), partial(quiet, directory=root))
            threading.Thread(target=server.serve_forever, daemon=True).start()
            try:
                url = f"http://127.0.0.1:{server.server_address[1]}/scenes/cartoon/index.html?ep=/work/episode.json"
                shards = self.cfg.shards or max(1, (os.cpu_count() or 2) - 1)
                procs = [subprocess.Popen(["node", str(self.scenes / "capture.js"), url, str(frames), "1080", "1920", str(FPS), "-", "-",
                                           f"--shard={k}/{shards}"], stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
                         for k in range(shards)]
                errors = [p.communicate()[1] for p in procs]
                if any(p.returncode for p in procs):
                    raise RuntimeError("frame capture failed: " + " | ".join(e.strip()[-300:] for e in errors if e.strip()))
            finally:
                server.shutdown()
                server.server_close()
        return len(list(frames.glob("f*.jpg")))

    # ---- the reel ----------------------------------------------------------------------------
    def encode(self, frames: Path, audio: Path, out: Path) -> Path:
        probe = subprocess.run(["ffmpeg", "-hide_banner", "-i", str(audio), "-af", "loudnorm=I=-14:TP=-1.5:LRA=11:print_format=json",
                                "-f", "null", "-"], capture_output=True, text=True, check=True).stderr
        m = json.loads(probe[probe.rindex("{"): probe.rindex("}") + 1])
        norm = (f"loudnorm=I=-14:TP=-1.5:LRA=11:measured_I={m['input_i']}:measured_TP={m['input_tp']}:measured_LRA={m['input_lra']}"
                f":measured_thresh={m['input_thresh']}:offset={m['target_offset']}:linear=true,aresample={SR}")
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-framerate", str(FPS), "-i", str(frames / "f%05d.jpg"), "-i", str(audio),
                        "-filter_complex", f"[0:v]noise=alls=3:allf=t+u,format=yuv420p[v];[1:a]{norm}[a]", "-map", "[v]", "-map", "[a]",
                        "-c:v", "libx264", "-preset", "slow", "-crf", str(self.cfg.crf), "-profile:v", "high", "-r", str(FPS),
                        "-movflags", "+faststart", "-c:a", "aac", "-b:a", "192k", "-shortest", str(out)], check=True)
        return out

    def produce(self, ep: Episode, work: Path) -> CartoonResult:
        from .cartoon_score import score_and_mix
        work.mkdir(parents=True, exist_ok=True)
        timeline = self.voice(ep, work)
        score_and_mix(timeline, work / "dialogue.wav", work / "mix.wav")
        frames = work / "frames"
        count = self.record(work, frames)
        expected = int(round(timeline["duration"] * FPS))
        if count < expected:
            raise RuntimeError(f"only {count} of {expected} frames were recorded")
        video = self.encode(frames, work / "mix.wav", work / "episode.mp4")
        cover = work / "cover.jpg"
        at = min(1.2, timeline["duration"] / 2)
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-ss", f"{at:.2f}", "-i", str(video), "-frames:v", "1", "-q:v", "2", str(cover)],
                       check=True)
        return CartoonResult(video=video, cover=cover, duration=timeline["duration"], timeline=timeline)


KOKORO = "https://huggingface.co/onnx-community/Kokoro-82M-v1.0-ONNX/resolve/main"


def setup_assets(cfg: CartoonConfig, http=None, scenes: Path = SCENES):
    """Download the voice model + the cast's voices, pack them, and install the scene libraries. Yields progress."""
    import httpx
    import numpy as np

    d = Path(cfg.tts_dir)
    (d / "voices").mkdir(parents=True, exist_ok=True)
    client = http or httpx.Client(follow_redirects=True, timeout=900)
    wanted = [("onnx/model.onnx", d / "model.onnx")] + [(f"voices/{v}.bin", d / "voices" / f"{v}.bin")
                                                         for v in sorted({s.voice for s in cfg.voices.values()})]
    for remote, local in wanted:
        if local.exists() and local.stat().st_size > 0:
            continue
        with client.stream("GET", f"{KOKORO}/{remote}") as resp:
            resp.raise_for_status()
            tmp = local.with_suffix(local.suffix + ".part")
            with tmp.open("wb") as fh:
                for chunk in resp.iter_bytes(1 << 20):
                    fh.write(chunk)
            tmp.rename(local)
        yield f"downloaded {remote} ({local.stat().st_size / 1e6:.1f} MB)"
    np.savez(d / "voices.npz", **{p.stem: np.fromfile(p, dtype=np.float32).reshape(-1, 1, 256) for p in (d / "voices").glob("*.bin")})
    yield f"voices packed: {d / 'voices.npz'}"
    if not (scenes / "node_modules" / "three").exists():
        subprocess.run(["npm", "install", "--no-audit", "--no-fund"], cwd=scenes, check=True, capture_output=True)
    yield "scene libraries installed (scenes/node_modules)"
