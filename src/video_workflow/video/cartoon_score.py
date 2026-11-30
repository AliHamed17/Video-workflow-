"""An original score for a cartoon episode (no samples, nothing to license), built from its story events and
mixed under the dialogue with automatic ducking.

A music-box theme in F over warm pads opens; a minor turn follows sad lines; each beat has its sound:
strain (effort squeaks, flicker tinkles), danger (boom, drone, heartbeat), lights_off (a cascade of little
"off" blips, then a hush), glow (twinkles gathering into a chord bloom), celebrate (the theme with a soft groove).
"""

from __future__ import annotations

import math
from pathlib import Path

SR = 48000


def score_and_mix(tl: dict, dialogue_wav: Path, out_wav: Path, seed: int = 21) -> Path:
    import numpy as np
    import soundfile as sf

    dur, ev, lines = tl["duration"], tl["events"], tl["lines"]
    n = int(dur * SR)
    rng = np.random.default_rng(seed)
    bus = {k: np.zeros((2, n)) for k in ("pad", "box", "low", "fx")}
    far = dur + 100
    strain, danger, off, glow, party = (ev.get(k, far) for k in ("strain", "danger", "off", "glow", "party"))

    def midi(m):
        return 440.0 * 2 ** ((m - 69) / 12)

    def secs(s):
        return np.arange(int(s * SR)) / SR

    def filt(x, lo=None, hi=None):
        f = np.fft.rfftfreq(x.shape[-1], 1 / SR)
        h = np.ones_like(f)
        if hi:
            h *= 1 / (1 + (f / hi) ** 4)
        if lo:
            h *= 1 / (1 + (lo / np.maximum(f, 1)) ** 4)
        return np.fft.irfft(np.fft.rfft(x) * h, n=x.shape[-1])

    def env(k, a, r):
        e = np.ones(k)
        ai, ri = max(1, int(a * SR)), max(1, min(k, int(r * SR)))
        e[:ai] = np.linspace(0, 1, ai)
        e[-ri:] *= np.linspace(1, 0, ri)
        return e

    def add(name, sig, start, gain=1.0, pan=0.0):
        if start >= dur or start < 0:
            return
        if sig.ndim == 1:
            sig = np.vstack([sig * (1 - max(pan, 0)), sig * (1 + min(pan, 0))])
        i = int(start * SR)
        j = min(n, i + sig.shape[-1])
        bus[name][:, i:j] += sig[:, :j - i] * gain

    def box(m, d=0.7, g=0.05):
        tt = secs(d + 1.2)
        f = midi(m)
        s = (np.sin(2 * np.pi * f * tt) + 0.42 * np.sin(4 * np.pi * f * tt) * np.exp(-tt / 0.25)
             + 0.25 * np.sin(2 * np.pi * f * 5.4 * tt) * np.exp(-tt / 0.08))
        return s * np.exp(-tt / (0.55 + 0.2 * d)) * np.minimum(1, tt / 0.0015) * g

    def pad(notes, start, length, g=0.009):
        if start >= dur:
            return
        length = min(length, dur - start + 0.6)
        k = int(length * SR)
        tt = np.arange(k) / SR
        sig = np.zeros((2, k))
        for note in notes:
            for ch, det in enumerate((-0.09, 0.09)):
                for h in range(1, 7):
                    sig[ch] += np.sin(2 * np.pi * midi(note) * h * 2 ** (det * (1 if h % 2 else -1) / 12) * tt + h + ch) / h ** 1.8
        add("pad", sig * env(k, min(0.9, length * 0.4), min(1.2, length * 0.4)) * g, start)

    def pluck(m, start, g=0.14):
        tt = secs(0.9)
        add("low", np.tanh(1.5 * np.sin(2 * np.pi * midi(m) * tt)) * np.exp(-tt / 0.28) * np.minimum(1, tt / 0.004) * g, start)

    def squeak(at, f0, f1, d=0.45, g=0.05):
        tt = secs(d)
        f = f0 + (f1 - f0) * (tt / d) ** 1.4 + 12 * np.sin(2 * np.pi * 9 * tt)
        add("fx", np.sin(2 * np.pi * np.cumsum(f) / SR) * env(len(tt), 0.04, 0.12) * g, at)

    F, BB, CC, DM = [53, 60, 65, 69, 72], [46, 57, 62, 65, 69], [48, 55, 60, 64, 67], [50, 57, 62, 65, 69]
    theme = [(0, 72, 0.7), (0.75, 77, 0.7), (1.5, 81, 0.7), (2.25, 79, 0.7), (3.0, 77, 0.7), (3.75, 76, 0.35), (4.125, 77, 0.35), (4.5, 72, 1.3)]
    sad = [(0, 69, 0.7), (0.75, 74, 0.7), (1.5, 77, 0.7), (2.25, 76, 1.0), (3.4, 74, 0.7), (4.2, 72, 1.6)]
    # harmony: bright while things are fine, minor while sad or in danger, bright again after the glow/party
    calm_end = min(danger, off, dur)
    t, chords = 0.0, [F, BB, CC, F]
    while t < calm_end - 0.5:
        sad_now = any(ln["emotion"] == "sad" and ln["t0"] <= t + 3 < ln["t1"] + 3 for ln in lines)
        pad((DM if sad_now else chords[int(t // 3) % 4]), t, 3.6)
        pluck(38 if sad_now else [41, 46, 48, 41][int(t // 3) % 4], t)
        t += 3.0
    for o, m, d in theme:
        add("box", box(m, d, 0.045), 0.3 + o, pan=0.25 * math.sin(o * 3))
    first_sad = next((ln["t0"] for ln in lines if ln["emotion"] == "sad"), None)
    if first_sad is not None and first_sad < calm_end:
        for o, m, d in sad:
            add("box", box(m, d, 0.035), first_sad + o)
    if strain < far:
        squeak(strain + 0.4, 320, 620)
        squeak(strain + 1.45, 340, 700)
        add("box", box(96, 0.3, 0.04), strain + 1.06)
        add("box", box(93, 0.3, 0.03), strain + 1.96)
        squeak(strain + 2.1, 520, 170, 0.9, 0.05)
    if danger < far:
        tt = secs(0.6)
        add("fx", filt(rng.standard_normal(len(tt)), lo=200, hi=3000) * (tt / 0.6) ** 3 * 0.12, danger - 0.6)
        tt = secs(2.0)
        add("low", np.sin(2 * np.pi * (36 + 50 * np.exp(-tt / 0.06)) * tt) * np.exp(-tt / 0.7) * 0.6, danger)
        span = max(2.0, min(off, glow, party, dur) - danger)
        tt = secs(span)
        add("low", (np.sin(2 * np.pi * midi(26) * tt) + 0.6 * np.sin(2 * np.pi * midi(33) * tt)) * env(len(tt), 1.0, 0.8) * 0.11, danger)
        for st in np.arange(danger + 0.6, danger + span, 0.95):
            for d, g in ((0, 1.0), (0.24, 0.65)):
                tt = secs(0.4)
                add("low", np.sin(2 * np.pi * (48 + 28 * np.exp(-tt / 0.03)) * tt) * np.exp(-tt / 0.12) * 0.18 * g, st + d)
    if off < far:
        for i in range(19):
            tt = secs(0.28)
            f = midi(84 - (i % 7) * 2) * (1 - 0.35 * tt / 0.28)
            add("box", np.sin(2 * np.pi * np.cumsum(f) / SR) * np.exp(-tt / 0.07) * 0.02, off + i * 0.07, pan=rng.uniform(-0.6, 0.6))
        tt = secs(max(1.0, min(glow, party, dur) - off))
        add("low", (np.sin(2 * np.pi * midi(26) * tt) + 0.5 * np.sin(2 * np.pi * midi(33) * tt)) * env(len(tt), 0.4, 2.0) * 0.07, off)
    if glow < far:
        for st in np.sort(rng.uniform(glow - 1.6, glow, 20)):
            add("box", box(int(rng.choice([77, 79, 81, 84, 86, 89])), 0.25, 0.025), st, pan=rng.uniform(-0.7, 0.7))
        tt = secs(3.2)
        shim = sum(np.sin(2 * np.pi * f * tt + p) * a for f, p, a in ((1396.9, 0.2, 1.0), (2093.0, 1.1, 0.6), (2793.8, 2.0, 0.4)))
        add("box", shim * np.exp(-tt / 1.3) * np.minimum(1, tt / 0.02) * 0.02, glow)
    happy_from = min(glow, party)
    if happy_from < far:
        for k, ch in enumerate(([53, 60, 65, 67, 69, 72], [50, 57, 60, 65, 69], [46, 53, 57, 62, 65], [48, 55, 60, 62, 67])):
            pad(ch, happy_from + 3.0 * k, 3.6, 0.0105)
        for o, m, d in theme:
            add("box", box(m, d, 0.05), happy_from + 0.4 + o)
    if party < far:
        for i, st in enumerate(np.arange(party + 0.6, dur - 1.5, 0.75)):
            pluck([41, 41, 38, 38, 34, 34, 36, 36][i % 8], st, 0.13)
            tt = secs(0.4)
            add("low", np.sin(2 * np.pi * (50 + 60 * np.exp(-tt / 0.025)) * tt) * np.exp(-tt / 0.16) * 0.28, st)
    elif happy_from >= far and calm_end < dur:            # a tense episode without a happy ending still resolves
        pad(F, max(0.0, dur - 6.0), 6.0, 0.01)
    for o, m, d in [(0, 77, 0.7), (0.75, 81, 0.7), (1.5, 84, 2.6)]:      # the closing phrase on the end card
        add("box", box(m, d, 0.05), max(0.0, dur - 4.6) + o)
    room = filt(rng.standard_normal(n), lo=30, hi=300) * 0.022
    bus["fx"] += np.vstack([room, np.roll(room, 1500)])

    # reverb on the soft parts
    def reverb(x, seconds=3.0, mix=0.34):
        k = int(seconds * SR)
        out = np.zeros_like(x)
        for ch in range(2):
            ir = filt(rng.standard_normal(k) * np.exp(-np.arange(k) / (k / 6.0)), hi=5000)
            ir /= np.sqrt(np.sum(ir ** 2))
            m = x.shape[-1] + k
            out[ch] = np.fft.irfft(np.fft.rfft(x[ch], m) * np.fft.rfft(ir, m), m)[: x.shape[-1]]
        return x * (1 - mix) + out * mix * 1.6

    t_axis = np.arange(n) / SR
    music = reverb(filt(bus["pad"], hi=3500) + bus["box"] + bus["fx"] * 0.5) + bus["low"] + bus["fx"] * 0.5
    music *= np.minimum(1, t_axis / 0.3) * np.clip((dur - t_axis) / 1.2, 0, 1) ** 0.7
    music /= max(1e-6, float(np.max(np.abs(music)))) / 0.8

    # duck the music under the voices
    dlg, _ = sf.read(dialogue_wav)
    dlg = (dlg.T if dlg.ndim == 2 else np.vstack([dlg, dlg]))[:, :n]
    if dlg.shape[1] < n:
        dlg = np.pad(dlg, ((0, 0), (0, n - dlg.shape[1])))
    hop = SR // 100
    active = np.clip(np.sqrt(np.convolve(np.mean(dlg ** 2, axis=0), np.ones(hop) / hop, mode="same")) / 0.02, 0, 1)
    duck, prev = np.zeros(n), 0.0
    for i in range(0, n, 48):
        v = active[i]
        prev += (v - prev) * (0.06 if v > prev else 0.0028) * 48 / 4.8
        prev = min(1.0, max(0.0, prev))
        duck[i:i + 48] = prev
    mix = dlg + music * (1 - 0.62 * duck) * 0.5
    mix = np.tanh(mix * 1.15) / np.tanh(1.15)
    mix /= max(1e-6, float(np.max(np.abs(mix)))) / 0.9
    sf.write(out_wav, mix.T, SR, subtype="PCM_16")
    return out_wav
