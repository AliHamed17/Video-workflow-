"""An original, upbeat music bed for product promos, synthesised here (no samples, nothing to license).

Four-on-the-floor kick, claps on 2 and 4, off-beat hats, an eighth-note bass, a bright plucked arpeggio
and a soft pad over a I-V-vi-IV progression. The key and the arpeggio pattern come from a seed (the
product id), so every product gets its own variation. The last moments drop the drums and let the chord
ring under the end card.
"""

from __future__ import annotations

import wave
from pathlib import Path

SR = 48000
KEYS = (0, 2, 5, 7, -3, -5)                                     # C, D, F, G, A, G (low) major
PROGRESSION = ((0, (0, 4, 7)), (7, (0, 4, 7)), (9, (0, 3, 7)), (5, (0, 4, 7)))   # I V vi IV
ARPS = ((0, 1, 2, 3, 2, 1, 2, 3), (0, 2, 1, 3, 0, 2, 1, 3), (3, 2, 1, 0, 1, 2, 3, 2), (0, 1, 2, 1, 3, 2, 1, 2))


def make(seconds: float, out: Path, seed: int = 7, bpm: float = 112.0) -> Path:
    """Write a stereo 48 kHz WAV of `seconds` to `out`. Needs numpy."""
    import numpy as np

    rng = np.random.default_rng(seed)
    n = int(seconds * SR)
    mix = np.zeros((2, n))
    beat = 60.0 / bpm
    root = 60 + KEYS[seed % len(KEYS)]
    arp = ARPS[(seed // len(KEYS)) % len(ARPS)]
    tail = max(0.6, min(1.4, seconds * 0.12))          # the ring-out under the end card
    groove_end = seconds - tail

    def hz(m: float) -> float:
        return 440.0 * 2 ** ((m - 69) / 12)

    def secs(d: float):
        return np.arange(int(d * SR)) / SR

    def band(x, lo: float | None = None, hi: float | None = None):
        f = np.fft.rfftfreq(x.shape[-1], 1 / SR)
        h = np.ones_like(f)
        if hi:
            h /= 1 + (f / hi) ** 4
        if lo:
            h /= 1 + (lo / np.maximum(f, 1.0)) ** 4
        return np.fft.irfft(np.fft.rfft(x) * h, n=x.shape[-1])

    def place(sig, start: float, gain: float = 1.0, pan: float = 0.0) -> None:
        i = int(start * SR)
        if i >= n or i < 0:
            return
        j = min(n, i + sig.shape[-1])
        mix[0, i:j] += sig[: j - i] * gain * (1 - max(pan, 0.0))
        mix[1, i:j] += sig[: j - i] * gain * (1 + min(pan, 0.0))

    # ---- instruments, made once -------------------------------------------------------------
    t = secs(0.34)
    kick = np.sin(2 * np.pi * np.cumsum(46 + 110 * np.exp(-t * 30)) / SR) * np.exp(-t * 8.5)
    kick[: int(0.002 * SR)] *= np.linspace(0, 1, int(0.002 * SR))
    t = secs(0.24)
    clap = band(rng.standard_normal(t.size), 900, 5200) * (np.exp(-t * 24) + 0.5 * np.exp(-(t - 0.012).clip(0) * 40))
    clap /= np.abs(clap).max()
    t = secs(0.06)
    hat = band(rng.standard_normal(t.size), 7000) * np.exp(-t * 70)
    hat /= np.abs(hat).max()

    def pluck(m: float, d: float = 0.42):
        tt = secs(d)
        f = hz(m)
        sig = sum(np.sin(2 * np.pi * f * k * tt) * (0.55 ** (k - 1)) / k for k in range(1, 7))
        env = np.exp(-tt * 9.0) * np.minimum(1, tt / 0.004)
        return sig * env

    def bass(m: float, d: float):
        tt = secs(d)
        f = hz(m)
        sig = np.sin(2 * np.pi * f * tt) + 0.35 * np.sin(4 * np.pi * f * tt) + 0.12 * np.sin(6 * np.pi * f * tt)
        env = np.minimum(1, tt / 0.006) * np.minimum(1, (d - tt) / 0.03).clip(0) * np.exp(-tt * 3)
        return sig * env

    def pad(chord: list[float], d: float):
        tt = secs(d)
        sig = sum(np.sin(2 * np.pi * hz(m) * (1 + det) * tt + ph)
                  for m in chord for det, ph in ((-0.0025, 0.0), (0.0025, 1.3)))
        env = np.minimum(1, tt / 0.25) * np.minimum(1, (d - tt) / 0.35).clip(0)
        return sig * env / (2 * len(chord))

    # ---- the arrangement ----------------------------------------------------------------------
    bar = 4 * beat
    eighth = beat / 2
    start, index = 0.0, 0
    while start < seconds:
        offset, quality = PROGRESSION[index % len(PROGRESSION)]
        chord = [root + offset + q for q in quality]
        last_chord = start + bar >= groove_end
        length = (seconds - start) if last_chord else bar
        place(pad([m - 12 for m in chord], length + 0.05), start, 0.32)
        for k in range(8):                                       # eighth-note grid
            at = start + k * eighth
            if at >= groove_end:
                break
            if k % 2 == 0:
                place(kick, at, 0.95)
            else:
                place(hat, at, 0.22 + 0.06 * rng.random(), pan=0.25)
            if k in (2, 6):
                place(clap, at, 0.42, pan=-0.1)
            note = chord[arp[k] % 3] + (12 if arp[k] == 3 else 0) + 12
            place(pluck(note), at, 0.26, pan=-0.35 if k % 2 else 0.35)
            place(bass(root + offset - 24 + (12 if k % 4 == 3 else 0), eighth * 0.92), at, 0.55)
        if last_chord:                                           # ring out: the chord, plucked once, long
            for m, p in zip(chord, (-0.3, 0.0, 0.3), strict=True):
                place(pluck(m + 12, d=tail + 0.4), groove_end, 0.22, pan=p)
            break
        start += bar
        index += 1

    # ---- master -------------------------------------------------------------------------------
    mix = np.tanh(1.3 * mix) / np.tanh(1.3)
    mix /= max(np.abs(mix).max(), 1e-9) / 0.89
    fade = int(0.35 * SR)
    mix[:, -fade:] *= np.linspace(1, 0, fade)
    mix[:, : int(0.01 * SR)] *= np.linspace(0, 1, int(0.01 * SR))
    pcm = (mix.T * 32767).astype("<i2")
    out.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(out), "wb") as wav:
        wav.setnchannels(2)
        wav.setsampwidth(2)
        wav.setframerate(SR)
        wav.writeframes(pcm.tobytes())
    return out
