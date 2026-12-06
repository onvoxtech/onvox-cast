"""
OnVOX Cast live audio effects (OnVOX Technologies).

Every effect works on small blocks of stereo audio (48 kHz) in real time and has
an "Amount" control (0 % = original sound, 100 % = full effect) plus 1-2 extra
controls. Used for the clip sound and/or your voice.
"""

import threading
import numpy as np
from scipy.signal import butter, lfilter

SR = 48000

# name -> list of (control label, min, max, default, unit)
EFFECTS = {
    "None": [],
    "Old Radio": [("Amount", 0, 100, 100, "%"), ("Tone (thin ↔ full)", 0, 100, 40, ""),
                  ("Crackle", 0, 100, 30, "")],
    "Telephone": [("Amount", 0, 100, 100, "%"), ("Distortion", 0, 100, 25, "")],
    "Echo": [("Amount", 0, 100, 50, "%"), ("Delay", 60, 1000, 320, "ms"),
             ("Repeats", 0, 90, 45, "%")],
    "Reverb (Hall)": [("Amount", 0, 100, 40, "%"), ("Room size", 0, 100, 60, ""),
                      ("Brightness", 0, 100, 50, "")],
    "Robot": [("Amount", 0, 100, 100, "%"), ("Robot pitch", 20, 200, 60, "Hz"),
              ("Metallic", 0, 100, 40, "")],
    "Underwater": [("Amount", 0, 100, 100, "%"), ("Depth", 0, 100, 60, "")],
}


def defaults(name):
    return {c[0]: c[3] for c in EFFECTS.get(name, [])}


# ----------------------------------------------------------------------------
# small building blocks
# ----------------------------------------------------------------------------
class IIR:
    """Filter that remembers its state between blocks (no clicks)."""

    def __init__(self, b, a, ch=2):
        self.b, self.a = b, a
        self.zi = np.zeros((max(len(a), len(b)) - 1, ch))

    def __call__(self, x):
        y, self.zi = lfilter(self.b, self.a, x, axis=0, zi=self.zi)
        return y


def bandpass(lo, hi, order=2):
    return IIR(*butter(order, [lo / (SR / 2), hi / (SR / 2)], btype="band"))


def lowpass(fc, order=2):
    return IIR(*butter(order, fc / (SR / 2), btype="low"))


class FeedbackDelay:
    """y[n] = x[n] + g * y[n - D]  (echo / comb filter), any block size."""

    def __init__(self, delay, gain, ch=2):
        self.d = max(1, int(delay))
        self.g = gain
        self.hist = np.zeros((self.d, ch))   # last D output samples (circular)
        self.pos = 0

    def __call__(self, x):
        out = np.empty_like(x)
        i = 0
        n = len(x)
        while i < n:
            k = min(n - i, self.d, self.d - self.pos)
            past = self.hist[self.pos:self.pos + k]
            y = x[i:i + k] + self.g * past
            self.hist[self.pos:self.pos + k] = y
            self.pos = (self.pos + k) % self.d
            out[i:i + k] = y
            i += k
        return out


class Allpass:
    def __init__(self, delay, g=0.5, ch=2):
        d = int(delay)
        b = np.zeros(d + 1)
        a = np.zeros(d + 1)
        b[0], b[d] = -g, 1.0
        a[0], a[d] = 1.0, -g
        self.f = IIR(b, a, ch)

    def __call__(self, x):
        return self.f(x)


class FeedForwardDelay:
    """y[n] = x[n - D] (keeps the last D input samples)."""

    def __init__(self, delay, ch=2):
        self.d = max(1, int(delay))
        self.buf = np.zeros((self.d, ch))

    def __call__(self, x):
        full = np.concatenate([self.buf, x], axis=0)
        self.buf = full[-self.d:]
        return full[:len(x)]


def _mono(x):
    m = x.mean(axis=1, keepdims=True)
    return np.repeat(m, 2, axis=1)


# ----------------------------------------------------------------------------
# the effects
# ----------------------------------------------------------------------------
class _Effect:
    def __init__(self, p):
        self.p = p

    def wet(self, x):
        return x

    def process(self, x):
        amt = self.p.get("Amount", 100) / 100.0
        if amt <= 0:
            return x
        w = self.wet(x)
        return x * (1 - amt) + w * amt if amt < 1 else w


class OldRadio(_Effect):
    def __init__(self, p):
        super().__init__(p)
        t = p.get("Tone (thin ↔ full)", 40) / 100
        self.bp = bandpass(700 - 450 * t, 2400 + 2600 * t, order=2)
        self.bp2 = bandpass(700 - 450 * t, 2400 + 2600 * t, order=1)
        self.rng = np.random.default_rng()

    def wet(self, x):
        y = self.bp2(self.bp(_mono(x))) * 2.2
        y = np.tanh(2.5 * y) / np.tanh(2.5)                 # warm valve-style saturation
        c = self.p.get("Crackle", 30) / 100
        if c > 0:
            n = len(y)
            hiss = self.rng.normal(0, 0.006 * c, (n, 1))
            pops = (self.rng.random((n, 1)) < 0.0008 * c) * self.rng.uniform(-0.35, 0.35, (n, 1))
            y = y + hiss + pops
        return y * 0.35


class Telephone(_Effect):
    def __init__(self, p):
        super().__init__(p)
        self.bp = bandpass(320, 3300, order=4)

    def wet(self, x):
        y = self.bp(_mono(x)) * 1.8
        d = self.p.get("Distortion", 25) / 100
        if d > 0:
            lim = 1.0 - 0.85 * d
            y = np.clip(y, -lim, lim) / lim
        return y * 0.5


class Echo(_Effect):
    def __init__(self, p):
        super().__init__(p)
        d = int(SR * p.get("Delay", 320) / 1000)
        self.fb = FeedbackDelay(d, p.get("Repeats", 45) / 100)

    def process(self, x):
        amt = self.p.get("Amount", 50) / 100
        y = self.fb(x)
        return x + (y - x) * amt          # keep original, add echoes


class Reverb(_Effect):
    COMBS_MS = (29.7, 37.1, 41.1, 43.7)

    def __init__(self, p):
        super().__init__(p)
        room = p.get("Room size", 60) / 100
        scale = 0.6 + 0.8 * room
        g = 0.70 + 0.25 * room
        self.combs = [FeedbackDelay(SR * ms / 1000 * scale, g) for ms in self.COMBS_MS]
        self.aps = [Allpass(SR * 0.005, 0.6), Allpass(SR * 0.0017, 0.6)]
        bright = p.get("Brightness", 50) / 100
        self.lp = lowpass(2000 + 9000 * bright)

    def process(self, x):
        amt = self.p.get("Amount", 40) / 100
        if amt <= 0:
            return x
        y = sum(c(x) for c in self.combs) * 0.12
        for ap in self.aps:
            y = ap(y)
        y = self.lp(y)
        return x * (1 - 0.4 * amt) + y * amt


class Robot(_Effect):
    def __init__(self, p):
        super().__init__(p)
        self.f = p.get("Robot pitch", 60)
        self.phase = 0.0
        self.ff = FeedForwardDelay(SR / max(20, self.f * 2))

    def wet(self, x):
        n = len(x)
        t = self.phase + 2 * np.pi * self.f * np.arange(n) / SR
        self.phase = float((t[-1] + 2 * np.pi * self.f / SR) % (2 * np.pi))
        car = np.sin(t)[:, None]
        y = _mono(x) * car * 1.6
        m = self.p.get("Metallic", 40) / 100
        if m > 0:
            y = (y + m * self.ff(y)) / (1 + 0.5 * m)
        return y


class Underwater(_Effect):
    def __init__(self, p):
        super().__init__(p)
        dpt = p.get("Depth", 60) / 100
        self.lp = lowpass(1600 - 1350 * dpt, order=2)
        self.lp2 = lowpass(1600 - 1350 * dpt, order=2)
        self.phase = 0.0

    def wet(self, x):
        n = len(x)
        t = self.phase + 2 * np.pi * 0.7 * np.arange(n) / SR
        self.phase = float((t[-1]) % (2 * np.pi))
        wobble = (1 + 0.15 * np.sin(t))[:, None]
        return self.lp2(self.lp(x)) * 3.0 * wobble


CLASSES = {"Old Radio": OldRadio, "Telephone": Telephone, "Echo": Echo,
           "Reverb (Hall)": Reverb, "Robot": Robot, "Underwater": Underwater}

# controls that only change the mix level - no need to rebuild filters
_LIGHT = {"Amount", "Crackle", "Distortion", "Metallic"}


class EffectProcessor:
    """One effect slot (clip sound or your voice). Thread-safe settings."""

    def __init__(self):
        self.name = "None"
        self.params = {}
        self.fx = None
        self._lock = threading.Lock()

    def set(self, name, params=None):
        params = dict(params or defaults(name))
        with self._lock:
            rebuild = (name != self.name or self.fx is None or
                       any(params.get(k) != self.params.get(k) for k in params if k not in _LIGHT))
            self.name, self.params = name, params
            if name == "None" or name not in CLASSES:
                self.fx = None
            elif rebuild:
                self.fx = CLASSES[name](params)
            else:
                self.fx.p = params

    def process(self, x):
        """x: (n, 2) float32 -> (n, 2) float32"""
        fx = self.fx
        if fx is None:
            return x
        with self._lock:
            try:
                y = fx.process(x.astype(np.float64))
            except Exception:
                return x
        return np.clip(y, -1.0, 1.0).astype(np.float32)


# ----------------------------------------------------------------------------
# Noise reduction for the microphone (live, spectral)
# ----------------------------------------------------------------------------
class NoiseReducer:
    """Removes steady background noise (fan, AC, hum, hiss, traffic) from a mono mic.

    Streams with 1024-sample frames / 512 hop (about 21 ms delay). It keeps
    learning the room noise all the time, and can also be taught it on purpose
    with learn() while you stay quiet.
    """
    N, HOP = 1024, 512

    def __init__(self):
        n = np.arange(self.N)
        self.win = np.sqrt(0.5 - 0.5 * np.cos(2 * np.pi * n / self.N))   # sqrt-Hann (perfect overlap-add)
        self.reset()

    def reset(self):
        self.inq = np.zeros(0, np.float64)
        self.prev = np.zeros(self.HOP)
        self.ola = np.zeros(self.N)
        self.noise = None
        self.ps = None
        self.prev_s = np.zeros(self.N // 2 + 1)
        self._learn = None

    def learn(self, frames=280):          # ~3 s at 48 kHz
        self._learn = {"left": frames, "sum": None, "n": 0}

    @property
    def learning(self):
        return self._learn is not None

    def process(self, x, strength=0.6):
        """x: 1-D float array (any length). Returns cleaned audio (length = whole hops)."""
        self.inq = np.concatenate([self.inq, np.asarray(x, np.float64)])
        out = []
        H = self.HOP
        while len(self.inq) >= H:
            hop, self.inq = self.inq[:H], self.inq[H:]
            frame = np.concatenate([self.prev, hop])
            self.prev = hop
            X = np.fft.rfft(frame * self.win)
            p = (X.real ** 2 + X.imag ** 2) + 1e-12

            # --- noise profile ---
            if self._learn is not None:
                L = self._learn
                L["sum"] = p if L["sum"] is None else L["sum"] + p
                L["n"] += 1
                L["left"] -= 1
                if L["left"] <= 0:
                    self.noise = L["sum"] / L["n"] * 1.4
                    self._learn = None
            else:
                # smoothed power, then follow its minimum (speech doesn't count as noise)
                self.ps = p.copy() if self.ps is None else 0.75 * self.ps + 0.25 * p
                if self.noise is None:
                    self.noise = self.ps * 2.0
                else:
                    tgt = self.ps * 2.0                     # bias correction (min of a smoothed periodogram)
                    lower = tgt < self.noise
                    self.noise = np.where(lower, 0.8 * self.noise + 0.2 * tgt, self.noise * 1.003)

            # --- gain per frequency (decision-directed Wiener filter) ---
            if strength > 0 and self.noise is not None:
                nz = self.noise * (1.0 + 1.5 * strength)          # stronger = treat more as noise
                gamma = p / nz                                    # how loud vs noise, this frame
                xi = 0.96 * self.prev_s / nz + 0.04 * np.maximum(gamma - 1.0, 0.0)
                g = xi / (1.0 + xi)                               # Wiener amplitude gain
                floor = 10 ** (-(8 + 22 * strength) / 20)         # max reduction 8..30 dB
                g = np.maximum(g, floor)
                self.prev_s = g * g * p                           # cleaned power, for next frame
                X = X * g
            else:
                self.prev_s = p
            y = np.fft.irfft(X, self.N) * self.win
            self.ola += y
            out.append(self.ola[:H].copy())
            self.ola = np.concatenate([self.ola[H:], np.zeros(H)])
        if not out:
            return np.zeros(0, np.float32)
        return np.concatenate(out).astype(np.float32)
