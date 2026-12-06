"""
OnVOX Cast engine (OnVOX Technologies): clip player, webcam, scene compositor, audio (ducking),
and the ffmpeg encoder that records and/or streams to YouTube.

This file has no window code; app.py is the user interface.
"""

import os
import re
import sys
import time
import shutil
import socket
import threading
import subprocess
from collections import deque

import wave

import numpy as np
import cv2

from effects import EffectProcessor, NoiseReducer, bandpass

W, H, FPS, SR = 1280, 720, 30, 48000
ASPECTS = {"16:9": (1280, 720), "9:16": (720, 1280)}


def set_canvas(aspect):
    """Switch the whole scene / stream / recording between 16:9 and 9:16."""
    global W, H
    W, H = ASPECTS[aspect]
NO_WINDOW = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0


# ----------------------------------------------------------------------------
# ffmpeg helpers
# ----------------------------------------------------------------------------
def find_ffmpeg():
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        pass
    path = shutil.which("ffmpeg")
    if path:
        return path
    raise RuntimeError("ffmpeg was not found. Please run install.bat again.")


def probe(ffmpeg, path):
    """Read duration, video size and whether there is sound, from ffmpeg's info."""
    r = subprocess.run([ffmpeg, "-hide_banner", "-i", path], capture_output=True,
                       text=True, errors="replace", creationflags=NO_WINDOW)
    err = r.stderr
    dur = 0.0
    m = re.search(r"Duration: (\d+):(\d+):(\d+(?:\.\d+)?)", err)
    if m:
        dur = int(m[1]) * 3600 + int(m[2]) * 60 + float(m[3])
    vline = next((l for l in err.splitlines() if "Stream #" in l and "Video:" in l), None)
    if not vline:
        raise ValueError("This file has no video I can read.")
    sm = re.search(r"(?<![0-9A-Za-z])(\d{2,5})x(\d{2,5})(?![0-9A-Za-z])", vline)
    if not sm:
        raise ValueError("Could not read the video size.")
    w, h = int(sm[1]), int(sm[2])
    rm = re.search(r"rotation of (-?\d+(?:\.\d+)?)|rotate\s*:\s*(-?\d+)", err)
    if rm:
        ang = abs(float(rm[1] or rm[2])) % 180
        if abs(ang - 90) < 1:
            w, h = h, w
    has_audio = any("Stream #" in l and "Audio:" in l for l in err.splitlines())
    return {"duration": dur, "width": w, "height": h, "has_audio": has_audio}


def _read_exact(f, n):
    data = f.read(n)
    if not data or len(data) < n:
        return None
    return data


# ----------------------------------------------------------------------------
# Audio buffer
# ----------------------------------------------------------------------------
class AudioRing:
    def __init__(self):
        self.chunks = deque()
        self.count = 0
        self.lock = threading.Lock()

    def push(self, a):
        with self.lock:
            self.chunks.append(a)
            self.count += len(a)

    def pull(self, n, channels=2):
        out = np.zeros((n, channels), np.float32)
        got = 0
        with self.lock:
            while got < n and self.chunks:
                c = self.chunks[0]
                take = min(n - got, len(c))
                out[got:got + take] = c[:take]
                if take == len(c):
                    self.chunks.popleft()
                else:
                    self.chunks[0] = c[take:]
                got += take
                self.count -= take
        return out, got

    def drop_to(self, keep):
        with self.lock:
            while self.count > keep and self.chunks:
                extra = self.count - keep
                c = self.chunks[0]
                if len(c) <= extra:
                    self.chunks.popleft()
                    self.count -= len(c)
                else:
                    self.chunks[0] = c[extra:]
                    self.count -= extra

    def clear(self):
        with self.lock:
            self.chunks.clear()
            self.count = 0


# ----------------------------------------------------------------------------
# Movie clip player (decodes with ffmpeg; the audio card is the clock)
# ----------------------------------------------------------------------------
class ClipPlayer:
    def __init__(self, ffmpeg):
        self.ffmpeg = ffmpeg
        self.path = None
        self.info = None
        self.state = "empty"          # empty / playing / paused / ended
        self.hidden = True
        self.audio = AudioRing()
        self.frames = deque()
        self.flock = threading.Lock()
        self.clock_lock = threading.Lock()
        self.base = 0.0
        self.played = 0
        self.gen = 0
        self.procs = []
        self.audio_eof = True
        self.video_eof = False
        self.current = None
        self.vsize = (0, 0)
        self.loop = False

    # -------- public controls --------
    def open(self, path):
        info = probe(self.ffmpeg, path)
        self.path, self.info = path, info
        s = min(1280 / info["width"], 1280 / info["height"], 1.0)
        vw = max(2, int(info["width"] * s) // 2 * 2)
        vh = max(2, int(info["height"] * s) // 2 * 2)
        self.vsize = (vw, vh)
        self.current = None
        self.hidden = False
        self.state = "paused"
        self._launch(0.0)

    def duration(self):
        return self.info["duration"] if self.info else 0.0

    def position(self):
        return self.base + self.played / SR

    def play(self):
        if self.state == "empty":
            return
        if self.state == "ended":
            self._launch(0.0)
        self.hidden = False
        self.state = "playing"

    def pause(self):
        if self.state == "playing":
            self.state = "paused"

    def toggle(self):
        self.pause() if self.state == "playing" else self.play()

    def stop(self):
        if self.state == "empty":
            return
        self.state = "paused"
        self.hidden = True
        self._launch(0.0)

    def seek(self, t):
        if self.state == "empty":
            return
        t = max(0.0, min(t, max(0.0, self.duration() - 0.2)))
        if self.state == "ended":
            self.state = "paused"
        self._launch(t)

    def close(self):
        self.gen += 1
        self._kill()

    # -------- decoding --------
    def _kill(self):
        for p in self.procs:
            try:
                p.kill()
            except Exception:
                pass
        self.procs = []

    def _launch(self, t):
        with self.clock_lock:
            self.gen += 1
            g = self.gen
            self._kill()
            self.audio.clear()
            with self.flock:
                self.frames.clear()
            self.base = t
            self.played = 0
            self.audio_eof = not self.info["has_audio"]
            self.video_eof = False

        vw, vh = self.vsize
        vcmd = [self.ffmpeg, "-hide_banner", "-loglevel", "error", "-ss", f"{t:.3f}",
                "-i", self.path, "-an", "-sn", "-vf", f"fps={FPS},scale={vw}:{vh}",
                "-f", "rawvideo", "-pix_fmt", "bgr24", "-"]
        vp = subprocess.Popen(vcmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                              stdin=subprocess.DEVNULL, creationflags=NO_WINDOW)
        self.procs.append(vp)
        threading.Thread(target=self._read_video, args=(vp, g, t), daemon=True).start()

        if self.info["has_audio"]:
            acmd = [self.ffmpeg, "-hide_banner", "-loglevel", "error", "-ss", f"{t:.3f}",
                    "-i", self.path, "-vn", "-sn", "-f", "f32le", "-ac", "2",
                    "-ar", str(SR), "-"]
            ap = subprocess.Popen(acmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                  stdin=subprocess.DEVNULL, creationflags=NO_WINDOW)
            self.procs.append(ap)
            threading.Thread(target=self._read_audio, args=(ap, g), daemon=True).start()

    def _read_video(self, p, g, base):
        vw, vh = self.vsize
        size = vw * vh * 3
        i = 0
        while g == self.gen:
            while g == self.gen and len(self.frames) >= 45:
                time.sleep(0.005)
            if g != self.gen:
                break
            buf = _read_exact(p.stdout, size)
            if buf is None:
                break
            f = np.frombuffer(buf, np.uint8).reshape(vh, vw, 3)
            with self.flock:
                if g == self.gen:
                    self.frames.append((base + i / FPS, f))
            i += 1
        if g == self.gen:
            self.video_eof = True

    def _read_audio(self, p, g):
        chunk = SR // 10 * 8
        while g == self.gen:
            while g == self.gen and self.audio.count > SR * 2:
                time.sleep(0.01)
            if g != self.gen:
                break
            buf = p.stdout.read(chunk)
            if not buf:
                break
            buf = buf[: len(buf) // 8 * 8]
            a = np.frombuffer(buf, np.float32).reshape(-1, 2)
            if g == self.gen:
                self.audio.push(a)
        if g == self.gen:
            self.audio_eof = True

    # -------- called by the audio card (every ~10 ms) --------
    def pull_audio(self, n):
        with self.clock_lock:
            if self.state != "playing":
                return None
            if self.info["has_audio"]:
                out, got = self.audio.pull(n)
                self.played += got
                if got == 0 and self.audio_eof:
                    self._ended()
            else:
                out = np.zeros((n, 2), np.float32)
                self.played += n
            return out

    def _ended(self):
        self.state = "ended"
        if self.loop:
            threading.Thread(target=self._relaunch_loop, daemon=True).start()

    def _relaunch_loop(self):
        self._launch(0.0)
        self.state = "playing"

    # -------- called by the compositor (30 times a second) --------
    def frame(self):
        if self.state == "empty" or self.hidden:
            return None
        pos = self.position()
        with self.flock:
            while self.frames and self.frames[0][0] <= pos + 0.5 / FPS:
                self.current = self.frames.popleft()[1]
            if (self.state == "playing" and not self.info["has_audio"]
                    and self.video_eof and not self.frames):
                self._ended()
        return self.current


# ----------------------------------------------------------------------------
# Webcam
# ----------------------------------------------------------------------------
class Camera:
    def __init__(self):
        self.cap = None
        self.frame = None
        self.running = False
        self.mirror = True

    def start(self, index):
        self.stop()
        if sys.platform == "win32":
            cap = cv2.VideoCapture(index, cv2.CAP_DSHOW)
            if not cap.isOpened():
                cap = cv2.VideoCapture(index)
        else:
            cap = cv2.VideoCapture(index)
        if not cap.isOpened():
            raise RuntimeError(f"Could not open webcam #{index}.")
        cap.set(cv2.CAP_PROP_FRAME_WIDTH, 1280)
        cap.set(cv2.CAP_PROP_FRAME_HEIGHT, 720)
        cap.set(cv2.CAP_PROP_FPS, 30)
        self.cap = cap
        self.running = True
        threading.Thread(target=self._loop, daemon=True).start()

    def _loop(self):
        while self.running:
            ok, f = self.cap.read()
            if ok:
                self.frame = f
            else:
                time.sleep(0.01)

    def get(self):
        f = self.frame
        if f is not None and self.mirror:
            f = cv2.flip(f, 1)
        return f

    def stop(self):
        self.running = False
        if self.cap is not None:
            time.sleep(0.05)
            try:
                self.cap.release()
            except Exception:
                pass
        self.cap = None
        self.frame = None


# ----------------------------------------------------------------------------
# Scene layers + compositor
# ----------------------------------------------------------------------------
class Layer:
    BLENDS = ("Normal", "Screen", "Multiply", "Add", "Lighten", "Darken")

    def __init__(self, name, source, cx=0.5, cy=0.5, width=1.0, feather=0,
                 opacity=1.0, visible=True):
        self.crop_l = self.crop_r = self.crop_t = self.crop_b = 0.0   # fraction cut from each side
        self.blend = "Normal"
        self.key = 0          # "Remove background": 0 = off, 1..100 = strength
        self.name = name
        self.source = source       # function returning a BGR image or None
        self.cx, self.cy = cx, cy  # centre, as fraction of the canvas
        self.width = width         # width, as fraction of the canvas width
        self.feather = feather     # soft edge in pixels
        self.opacity = opacity
        self.visible = visible
        self.last_size = (16, 9)      # size after crop
        self.src_size = (16, 9)       # size before crop

    def rect(self, fw=None, fh=None):
        if fw is None:
            fw, fh = self.last_size
        w = max(2, int(self.width * W))
        h = max(2, int(w * fh / fw))
        x = int(self.cx * W - w / 2)
        y = int(self.cy * H - h / 2)
        return x, y, w, h

    KEYS = ("cx", "cy", "width", "feather", "opacity", "visible",
            "crop_l", "crop_r", "crop_t", "crop_b", "blend", "key")

    def to_dict(self):
        return {k: getattr(self, k) for k in self.KEYS}

    def from_dict(self, d):
        for k, v in d.items():
            if hasattr(self, k):
                setattr(self, k, v)


_mask_cache = {}


def feather_mask(w, h, f):
    if f <= 0:
        return None
    f = int(min(f, w // 2, h // 2))
    if f <= 0:
        return None
    key = (w, h, f)
    m = _mask_cache.get(key)
    if m is None:
        xs = np.arange(w, dtype=np.float32)
        ys = np.arange(h, dtype=np.float32)
        dx = np.minimum(xs, w - 1 - xs)
        dy = np.minimum(ys, h - 1 - ys)
        d = np.minimum.outer(dy, dx)
        a = np.clip(d / f, 0, 1)
        a = a * a * (3 - 2 * a)            # smooth curve
        m = a[..., None].astype(np.float32)
        if len(_mask_cache) > 20:
            _mask_cache.clear()
        _mask_cache[key] = m
    return m


def load_image(path, max_side=1600):
    """Load a PNG/JPG (keeps transparency). Works with any file name on Windows."""
    data = np.fromfile(path, dtype=np.uint8)
    img = cv2.imdecode(data, cv2.IMREAD_UNCHANGED)
    if img is None:
        raise ValueError("This picture could not be opened (use PNG or JPG).")
    if img.dtype != np.uint8:
        img = (img / 257).astype(np.uint8) if img.dtype == np.uint16 else img.astype(np.uint8)
    if img.ndim == 2:
        img = cv2.cvtColor(img, cv2.COLOR_GRAY2BGR)
    elif img.shape[2] == 4 and img[:, :, 3].min() == 255:
        img = img[:, :, :3]                         # no real transparency
    h, w = img.shape[:2]
    s = min(1.0, max_side / max(h, w))
    if s < 1.0:
        img = cv2.resize(img, (int(w * s), int(h * s)), interpolation=cv2.INTER_AREA)
    return np.ascontiguousarray(img)


def _blend_u8(dst, src, mode):
    """Photoshop-style blend modes on 8-bit images (fast, OpenCV)."""
    if mode == "Screen":
        return cv2.bitwise_not(cv2.multiply(cv2.bitwise_not(dst), cv2.bitwise_not(src), scale=1 / 255))
    if mode == "Multiply":
        return cv2.multiply(dst, src, scale=1 / 255)
    if mode == "Add":
        return cv2.add(dst, src)
    if mode == "Lighten":
        return cv2.max(dst, src)
    if mode == "Darken":
        return cv2.min(dst, src)
    return src


def _key_color(f):
    """Background colour = median of the four corners."""
    h, w = f.shape[:2]
    k = max(1, min(h, w) // 40)
    c = np.concatenate([f[:k, :k].reshape(-1, 3), f[:k, -k:].reshape(-1, 3),
                        f[-k:, :k].reshape(-1, 3), f[-k:, -k:].reshape(-1, 3)])
    return np.median(c, axis=0).astype(np.float32)


def _key_alpha(img, key, strength):
    """0 where the picture matches the background colour, 1 elsewhere (soft edge)."""
    d = np.abs(img.astype(np.float32) - key).max(axis=2)
    tol = 4 + strength * 1.6                 # strength 1..100 -> 5..164 colour levels
    return np.clip((d - tol * 0.6) / (tol * 0.4 + 1), 0, 1).astype(np.float32)


def draw_layer(canvas, layer):
    if not layer.visible:
        return
    f = layer.source()
    if f is None:
        return
    layer.src_size = (f.shape[1], f.shape[0])
    # crop
    if layer.crop_l or layer.crop_r or layer.crop_t or layer.crop_b:
        h0, w0 = f.shape[:2]
        x0c, x1c = int(w0 * layer.crop_l), w0 - int(w0 * layer.crop_r)
        y0c, y1c = int(h0 * layer.crop_t), h0 - int(h0 * layer.crop_b)
        if x1c - x0c < 4 or y1c - y0c < 4:
            return
        f = f[y0c:y1c, x0c:x1c]
    alpha = None
    if f.ndim == 3 and f.shape[2] == 4:
        alpha = f[:, :, 3]
        f = f[:, :, :3]
    key = _key_color(f) if layer.key > 0 else None
    fh, fw = f.shape[:2]
    layer.last_size = (fw, fh)
    x, y, w, h = layer.rect(fw, fh)
    x0, y0 = max(x, 0), max(y, 0)
    x1, y1 = min(x + w, W), min(y + h, H)
    if x1 <= x0 or y1 <= y0:
        return
    interp = cv2.INTER_AREA if w < fw else cv2.INTER_LINEAR
    img = cv2.resize(f, (w, h), interpolation=interp)
    sub = img[y0 - y:y1 - y, x0 - x:x1 - x]
    mask = feather_mask(w, h, layer.feather)
    mode = layer.blend if layer.blend in Layer.BLENDS else "Normal"
    if mask is None and alpha is None and key is None and layer.opacity >= 0.999 and mode == "Normal":
        canvas[y0:y1, x0:x1] = sub
        return
    dst = canvas[y0:y1, x0:x1]
    src = _blend_u8(dst, sub, mode)
    a = None                                      # per-pixel weight (2-D float32) or None
    if mask is not None:
        a = mask[y0 - y:y1 - y, x0 - x:x1 - x, 0]
    if alpha is not None:
        al = cv2.resize(alpha, (w, h), interpolation=interp)[y0 - y:y1 - y, x0 - x:x1 - x]
        al = al.astype(np.float32) * (1 / 255)
        a = al if a is None else a * al
    if key is not None:
        ka = _key_alpha(sub, key, layer.key)
        a = ka if a is None else a * ka
    if a is None:
        op = float(layer.opacity)
        canvas[y0:y1, x0:x1] = src if op >= 0.999 else cv2.addWeighted(src, op, dst, 1 - op, 0)
        return
    if layer.opacity < 0.999:
        a = a * np.float32(layer.opacity)
    a = np.ascontiguousarray(a, dtype=np.float32)
    canvas[y0:y1, x0:x1] = cv2.blendLinear(src, dst, a, 1 - a)


# ----------------------------------------------------------------------------
# Layout helpers (positions are fractions of the canvas, so they work in 16:9 and 9:16)
# ----------------------------------------------------------------------------
def place_cover(layer, x0, y0, x1, y1):
    """Fill the region completely, cropping the picture evenly where needed."""
    sw, sh = layer.src_size
    rw, rh = (x1 - x0) * W, (y1 - y0) * H
    a_s, a_r = sw / sh, rw / rh
    layer.crop_l = layer.crop_r = layer.crop_t = layer.crop_b = 0.0
    if a_s > a_r + 1e-3:
        layer.crop_l = layer.crop_r = (1 - a_r / a_s) / 2
    elif a_s < a_r - 1e-3:
        layer.crop_t = layer.crop_b = (1 - a_s / a_r) / 2
    layer.width = x1 - x0
    layer.cx, layer.cy = (x0 + x1) / 2, (y0 + y1) / 2


def place_box(layer, size, where, margin=0.025):
    """Picture-in-picture: no crop, `size` = width as a fraction of the canvas width.
    where: 'tl', 'tr', 'bl', 'br' or 'center'."""
    sw, sh = layer.src_size
    layer.crop_l = layer.crop_r = layer.crop_t = layer.crop_b = 0.0
    w = size * W
    h = w * sh / sw
    if h > 0.9 * H:                    # very tall picture: limit by height instead
        h = 0.9 * H
        w = h * sw / sh
    m = margin * min(W, H)
    cx = {"tl": m + w / 2, "bl": m + w / 2, "tr": W - m - w / 2, "br": W - m - w / 2}.get(where, W / 2)
    cy = {"tl": m + h / 2, "tr": m + h / 2, "bl": H - m - h / 2, "br": H - m - h / 2}.get(where, H / 2)
    layer.width = w / W
    layer.cx, layer.cy = cx / W, cy / H


# ----------------------------------------------------------------------------
# Webcam detection
# ----------------------------------------------------------------------------
def list_cameras(ffmpeg, probe_max=6):
    """[(index, name)] of webcams. Names come from Windows (DirectShow) - same order
    OpenCV uses. Elsewhere (or if that fails) cameras are found by trying to open them."""
    names = []
    if sys.platform == "win32":
        try:
            r = subprocess.run([ffmpeg, "-hide_banner", "-list_devices", "true", "-f", "dshow",
                                "-i", "dummy"], capture_output=True, text=True, errors="replace",
                               creationflags=NO_WINDOW, timeout=15)
            section = None
            for line in r.stderr.splitlines():
                if "DirectShow video devices" in line:
                    section = "video"
                    continue
                if "DirectShow audio devices" in line:
                    section = "audio"
                    continue
                if "Alternative name" in line:
                    continue
                m = re.search(r'"([^"]+)"\s*(\((video|audio|none)[^)]*\))?', line)
                if not m:
                    continue
                kind = m.group(3) or section
                if kind in ("video", "none") and m.group(1) not in names:
                    names.append(m.group(1))     # keep the order: it is OpenCV's camera number
        except Exception:
            names = []
    if names:
        return list(enumerate(names))
    found = []
    for i in range(probe_max):
        cap = cv2.VideoCapture(i, cv2.CAP_DSHOW) if sys.platform == "win32" else cv2.VideoCapture(i)
        ok = cap.isOpened() and cap.read()[0]
        cap.release()
        if ok:
            found.append((i, f"Camera {i}"))
    return found


# ----------------------------------------------------------------------------
# Audio: mic in, movie out to headphones, voice ducking, mix for recording
# ----------------------------------------------------------------------------
class AudioEngine:
    def __init__(self, clip):
        self.clip = clip
        self.mic = AudioRing()
        self.desktop = AudioRing()     # PC sound when the source is a window/screen
        self.use_desktop = False
        self.level_db = -100.0
        self.in_stream = None
        self.out_stream = None
        self.sink = None              # function(audio) used while streaming/recording

        # settings (changed by the UI)
        self.auto_duck = True
        self.threshold_db = -35.0
        self.duck_level = 0.12
        self.hold = 0.8
        self.clip_volume = 1.0
        self.mic_volume = 1.0
        self.monitor_volume = 1.0

        self.mic_sel = [0]
        self.mic_rate = SR
        # ---- noise handling & smart voice detection ----
        self.nr = NoiseReducer()
        self.nr_on = True            # clean the mic (also what is recorded)
        self.nr_strength = 0.6
        self.smart = True            # duck only when clearly louder than the room noise
        self.margin_db = 8.0         # how much louder than the room your voice must be
        self.attack = 0.15           # must talk this long before ducking (ignores clicks/coughs)
        self.gate_on = False         # silence the mic between words (recording)
        self.gate_depth_db = 30.0
        self.noise_db = -90.0        # measured room noise (voice band, after cleaning)
        self._vband = bandpass(250, 3800, order=2)
        self._vband.zi = np.zeros((self._vband.zi.shape[0], 1))
        self._gate_gain = 1.0
        self._gate_last = 0.0
        self._learn_levels = None
        self.clip_fx = EffectProcessor()     # effect on the clip / PC sound
        self.voice_fx = EffectProcessor()    # effect on your voice

        self.ducked = False
        self.gain = 1.0
        self._voice_since = None
        self._last_voice = 0.0

    @staticmethod
    def devices():
        """Inputs: every microphone / mixer / audio interface on every Windows audio system.
        Returns ins = [(index, label, channels)], outs = [(index, name)]."""
        import sounddevice as sd
        ins, outs = [], []
        try:
            default_api = sd.query_hostapis(sd.default.hostapi)["name"]
        except Exception:
            default_api = None
        nice = {"MME": "MME", "Windows DirectSound": "DirectSound",
                "Windows WASAPI": "WASAPI", "ASIO": "ASIO"}
        for i, d in enumerate(sd.query_devices()):
            api = sd.query_hostapis(d["hostapi"])["name"]
            if "WDM-KS" in api:
                continue                      # unstable on many PCs
            ch = int(d["max_input_channels"])
            if ch > 0:
                tag = nice.get(api, api)
                ins.append((i, f"{d['name']}  [{tag}, {ch} ch]", ch))
            if d["max_output_channels"] > 0 and (not default_api or api == default_api):
                outs.append((i, d["name"]))
        # default system API first (most reliable), then WASAPI/ASIO etc.
        ins.sort(key=lambda t: (0 if default_api and default_api.split()[-1] in t[1] else 1))
        return ins, outs

    @staticmethod
    def channel_choices(n):
        """Ways to use a device with n input channels -> [(label, [channel indexes])]."""
        if n <= 1:
            return [("Mono (channel 1)", [0])]
        out = [("Channels 1+2 (stereo → mono)", [0, 1])]
        out += [(f"Channel {i + 1} only", [i]) for i in range(n)]
        out += [(f"Channels {i + 1}+{i + 2}", [i, i + 1]) for i in range(2, n - 1, 2)]
        if n > 2:
            out.append((f"All {n} channels mixed", list(range(n))))
        return out

    def start(self, mic_dev, out_dev, mic_channels=None):
        import sounddevice as sd
        self.stop()
        self.mic.clear()
        self.nr.reset()
        self.noise_db = -90.0
        if mic_dev is not None:
            info = sd.query_devices(mic_dev)
            sel = [c for c in (mic_channels or [0]) if c < info["max_input_channels"]] or [0]
            nch = max(sel) + 1
            self.mic_sel = sel
            last = None
            # mixers often run at 44.1 kHz - try 48 kHz first, then the device's own rate
            for rate in (SR, int(info["default_samplerate"])):
                try:
                    self.mic_rate = rate
                    self.in_stream = sd.InputStream(device=mic_dev, channels=nch, samplerate=rate,
                                                    blocksize=int(rate / 100), dtype="float32",
                                                    callback=self._in_cb)
                    self.in_stream.start()
                    last = None
                    break
                except Exception as e:
                    last = e
                    self.in_stream = None
            if last is not None:
                raise last
        self.out_stream = sd.OutputStream(device=out_dev, channels=2, samplerate=SR,
                                          blocksize=480, dtype="float32",
                                          callback=self._out_cb)
        self.out_stream.start()

    def stop(self):
        for s in (self.in_stream, self.out_stream):
            if s is not None:
                try:
                    s.stop()
                    s.close()
                except Exception:
                    pass
        self.in_stream = self.out_stream = None

    def _in_cb(self, indata, frames, t, status):
        sel = self.mic_sel
        a = indata[:, sel[0]].copy() if len(sel) == 1 else indata[:, sel].mean(axis=1)
        if self.mic_rate != SR and len(a) > 1:
            n = max(1, int(round(len(a) * SR / self.mic_rate)))
            a = np.interp(np.linspace(0, len(a) - 1, n), np.arange(len(a)), a).astype(np.float32)
        if self.nr_on or self.nr.learning:
            a = self.nr.process(a, self.nr_strength if self.nr_on else 0.0)
            if len(a) == 0:
                return
        # level in the voice band only (ignores rumble, hum and hiss)
        v = self._vband(a[:, None].astype(np.float64))[:, 0]
        lvl = 20 * np.log10(float(np.sqrt(np.mean(v * v))) + 1e-9)
        self.level_db = lvl
        dt = len(a) / SR
        # room-noise tracker: follows quiet moments fast, rises slowly
        if self.noise_db <= -89.0:
            self.noise_db = lvl                      # first measurement
        if self._learn_levels is not None:
            self._learn_levels.append(lvl)
            if not self.nr.learning and len(self._learn_levels) > 50:
                self.noise_db = float(np.percentile(self._learn_levels, 90))
                self._learn_levels = None
        elif lvl < self.noise_db:
            self.noise_db += (lvl - self.noise_db) * 0.3
        else:
            rise = (3.0 if lvl < self.effective_threshold() else 0.5) * dt   # dB per second
            self.noise_db = min(lvl, self.noise_db + rise)
        # noise gate: silence between words in the recording
        if self.gate_on:
            now = time.monotonic()
            if lvl > self.effective_threshold() - 6:
                self._gate_last = now
            target = 1.0 if now - self._gate_last < 0.3 else 10 ** (-self.gate_depth_db / 20)
            step = dt / (0.005 if target > self._gate_gain else 0.15)
            new = target if abs(target - self._gate_gain) <= step else \
                self._gate_gain + (step if target > self._gate_gain else -step)
            a = a * np.linspace(self._gate_gain, new, len(a), dtype=np.float32)
            self._gate_gain = new
        else:
            self._gate_gain = 1.0
        self.mic.push(a[:, None].astype(np.float32))
        if self.mic.count > SR // 4:          # keep mic delay small
            self.mic.drop_to(SR // 20)

    def effective_threshold(self):
        """Level your voice must reach to count as talking."""
        if self.smart:
            return max(-65.0, self.noise_db + self.margin_db)   # follows your room automatically
        return self.threshold_db

    def learn_noise(self):
        """Stay quiet ~3 s: measures the room noise for cleaning and detection."""
        self._learn_levels = []
        self.nr.learn()

    @property
    def learning(self):
        return self.nr.learning or self._learn_levels is not None

    def _out_cb(self, outdata, frames, t, status):
        now = time.monotonic()

        # ---- voice detection ----
        if self.in_stream is not None and self.level_db > self.effective_threshold():
            self._last_voice = now
            if self._voice_since is None:
                self._voice_since = now
            if now - self._voice_since >= self.attack:
                self.ducked = True
        else:
            self._voice_since = None
            if self.ducked and now - self._last_voice > self.hold:
                self.ducked = False

        target = self.duck_level if (self.ducked and self.auto_duck) else 1.0
        target *= self.clip_volume
        # fast fade down (~0.15 s), gentle fade up (~0.6 s)
        speed = 0.15 if target < self.gain else 0.6
        step = frames / SR / speed
        new = target if abs(target - self.gain) <= step else \
            self.gain + (step if target > self.gain else -step)
        gains = np.linspace(self.gain, new, frames, dtype=np.float32)[:, None]
        self.gain = new

        if self.use_desktop:
            # window/screen source: you already hear it from Windows, so we don't play it
            # again - we only put it (with effect, ducked) into the stream/recording
            clip, _ = self.desktop.pull(frames)
            clip = self.clip_fx.process(clip) * gains
            outdata[:] = 0
        else:
            clip = self.clip.pull_audio(frames)
            clip = np.zeros((frames, 2), np.float32) if clip is None else clip
            clip = self.clip_fx.process(clip) * gains
            outdata[:] = clip * self.monitor_volume

        sink = self.sink
        if sink is not None:
            mic, _ = self.mic.pull(frames, channels=1)
            voice = self.voice_fx.process(np.repeat(mic, 2, axis=1)) * self.mic_volume
            mix = clip + voice
            np.clip(mix, -1.0, 1.0, out=mix)
            sink(mix.astype(np.float32), clip.astype(np.float32), voice[:, :1].astype(np.float32))


# ----------------------------------------------------------------------------
# Output: one ffmpeg that encodes once and sends to YouTube and/or a file
# ----------------------------------------------------------------------------
def _free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


class Output:
    def __init__(self, ffmpeg, get_frame, stream_url=None, record_path=None,
                 video_kbps=4500, audio_kbps=160, preset="veryfast"):
        self.ffmpeg = ffmpeg
        self.get_frame = get_frame
        self.stream_url = stream_url
        self.record_path = record_path
        self.video_kbps = video_kbps
        self.audio_kbps = audio_kbps
        self.preset = preset
        self.proc = None
        self.running = False
        self.ready = False
        self.error = None
        self.log = deque(maxlen=30)
        self.audio_q = deque()
        self.audio_event = threading.Event()
        self.t0 = None
        self.frames_sent = 0
        self.paused = False
        self.pause_start = None

    def build_cmd(self, vport, aport):
        k = self.video_kbps
        cmd = [self.ffmpeg, "-hide_banner", "-loglevel", "warning", "-nostats",
               "-thread_queue_size", "1024", "-probesize", "32", "-analyzeduration", "0",
               "-f", "rawvideo", "-pix_fmt", "bgr24", "-s", f"{W}x{H}", "-r", str(FPS),
               "-i", f"tcp://127.0.0.1:{vport}?listen=1",
               "-thread_queue_size", "1024", "-probesize", "32", "-analyzeduration", "0",
               "-f", "f32le", "-ar", str(SR), "-ac", "2",
               "-i", f"tcp://127.0.0.1:{aport}?listen=1",
               "-map", "0:v", "-map", "1:a",
               "-c:v", "libx264", "-preset", self.preset, "-pix_fmt", "yuv420p",
               "-b:v", f"{k}k", "-maxrate", f"{k}k", "-bufsize", f"{k * 2}k",
               "-g", str(FPS * 2), "-keyint_min", str(FPS * 2), "-sc_threshold", "0",
               "-c:a", "aac", "-b:a", f"{self.audio_kbps}k", "-ar", str(SR)]
        if self.stream_url and self.record_path:
            rec = self.record_path.replace("\\", "/").replace(":", "\\:")
            cmd += ["-flags", "+global_header", "-f", "tee",
                    f"[f=flv:onfail=ignore]{self.stream_url}|[f=matroska]{rec}"]
        elif self.stream_url:
            cmd += ["-f", "flv", self.stream_url]
        else:
            cmd += ["-f", "matroska", "-y", self.record_path]
        return cmd

    def start(self):
        vport, aport = _free_port(), _free_port()
        self.proc = subprocess.Popen(self.build_cmd(vport, aport), stdin=subprocess.DEVNULL,
                                     stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                                     creationflags=NO_WINDOW)
        self.running = True
        threading.Thread(target=self._read_log, daemon=True).start()
        threading.Thread(target=self._run, args=(vport, aport), daemon=True).start()

    def _read_log(self):
        for line in iter(self.proc.stderr.readline, b""):
            self.log.append(line.decode("utf-8", "replace").rstrip())

    @staticmethod
    def _connect(port, timeout=10):
        end = time.time() + timeout
        while time.time() < end:
            try:
                s = socket.create_connection(("127.0.0.1", port), timeout=2)
                s.settimeout(None)
                return s
            except OSError:
                time.sleep(0.05)
        raise RuntimeError("Could not connect to the encoder.")

    def _run(self, vport, aport):
        vs = as_ = aw = None
        try:
            vs = self._connect(vport)
            first = self.get_frame()
            vs.sendall(first.tobytes())              # frame 0
            as_ = self._connect(aport)
            self.audio_q.clear()
            self.frames_sent = 1
            self.t0 = time.monotonic()
            self.ready = True
            aw = threading.Thread(target=self._audio_writer, args=(as_,), daemon=True)
            aw.start()
            while self.running:
                if self.proc.poll() is not None:
                    raise RuntimeError("Encoder stopped.")
                if self.paused:
                    time.sleep(0.01)
                    continue
                due = int((time.monotonic() - self.t0) * FPS) + 1
                if self.frames_sent < due:
                    frame = self.get_frame()
                    data = frame.tobytes()
                    behind = due - self.frames_sent
                    # if we fell far behind, repeat the frame to keep audio and video in sync
                    for _ in range(min(behind, 30)):
                        vs.sendall(data)
                        self.frames_sent += 1
                    if behind > 30:
                        self.frames_sent = due
                else:
                    time.sleep(0.003)
        except Exception as e:
            if self.running:
                self.error = str(e)
                if self.log:
                    self.error += "\n" + "\n".join(list(self.log)[-5:])
        finally:
            self.running = False
            self.ready = False
            self.audio_event.set()
            if aw is not None:
                aw.join(3)
            for s in (vs, as_):
                if s is not None:
                    try:
                        s.shutdown(socket.SHUT_WR)
                    except Exception:
                        pass
            try:
                self.proc.wait(timeout=15)
            except Exception:
                self.proc.kill()
            for s in (vs, as_):
                if s is not None:
                    try:
                        s.close()
                    except Exception:
                        pass

    def push_audio(self, a):
        if self.ready and not self.paused:
            self.audio_q.append(a)
            self.audio_event.set()

    def _audio_writer(self, s):
        try:
            while self.running or self.audio_q:
                if not self.audio_q:
                    self.audio_event.wait(0.1)
                    self.audio_event.clear()
                    continue
                s.sendall(self.audio_q.popleft().tobytes())
        except Exception:
            pass

    def elapsed(self):
        if self.t0 is None:
            return 0.0
        end = self.pause_start if self.paused else time.monotonic()
        return end - self.t0

    def pause(self):
        if not self.paused:
            self.pause_start = time.monotonic()
            self.paused = True

    def resume(self):
        if self.paused:
            if self.t0 is not None:
                self.t0 += time.monotonic() - self.pause_start   # skip the paused time
            self.paused = False

    def stop(self):
        self.running = False


class TrackWriter:
    """Saves the clip sound (stereo) and your voice (mono) as separate WAV files
    while recording, so you can rebalance them later (Remix)."""

    def __init__(self, base):
        self.paths = {"clip": base + "_clip.wav", "voice": base + "_voice.wav"}
        self.w = {}
        for key, ch in (("clip", 2), ("voice", 1)):
            w = wave.open(self.paths[key], "wb")
            w.setnchannels(ch)
            w.setsampwidth(2)
            w.setframerate(SR)
            self.w[key] = w
        self.q = deque()
        self.ev = threading.Event()
        self.running = True
        self.t = threading.Thread(target=self._run, daemon=True)
        self.t.start()

    def push(self, clip, voice):
        self.q.append((clip, voice))
        self.ev.set()

    @staticmethod
    def _pcm(a):
        return (np.clip(a, -1, 1) * 32767).astype("<i2").tobytes()

    def _run(self):
        while self.running or self.q:
            if not self.q:
                self.ev.wait(0.1)
                self.ev.clear()
                continue
            clip, voice = self.q.popleft()
            try:
                self.w["clip"].writeframesraw(self._pcm(clip))
                self.w["voice"].writeframesraw(self._pcm(voice))
            except Exception:
                pass

    def close(self):
        self.running = False
        self.ev.set()
        self.t.join(5)
        for w in self.w.values():
            try:
                w.close()
            except Exception:
                pass
        return self.paths


def remix(ffmpeg, video, clip_wav, voice_wav, clip_vol, voice_vol, out_path):
    """Make a new video with your own balance of clip sound and voice."""
    fc = (f"[1:a]volume={clip_vol:.3f}[c];[2:a]volume={voice_vol:.3f},"
          f"aformat=channel_layouts=stereo[v];"
          f"[c][v]amix=inputs=2:duration=longest:normalize=0,alimiter=limit=0.97,apad[a]")
    cmd = [ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-i", video, "-i", clip_wav,
           "-i", voice_wav, "-filter_complex", fc, "-map", "0:v", "-map", "[a]",
           "-c:v", "copy", "-c:a", "aac", "-b:a", "192k", "-shortest",
           "-movflags", "+faststart", out_path]
    r = subprocess.run(cmd, capture_output=True, text=True, errors="replace",
                       creationflags=NO_WINDOW)
    if r.returncode != 0:
        raise RuntimeError(r.stderr.strip()[-600:] or "ffmpeg failed")
    return out_path


def remux_to_mp4(ffmpeg, mkv_path):
    """Copy an .mkv recording into an .mp4 (no quality loss). Returns mp4 path or None."""
    mp4 = os.path.splitext(mkv_path)[0] + ".mp4"
    r = subprocess.run([ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-i", mkv_path,
                        "-c", "copy", "-movflags", "+faststart", mp4],
                       capture_output=True, creationflags=NO_WINDOW)
    if r.returncode == 0 and os.path.exists(mp4) and os.path.getsize(mp4) > 0:
        try:
            os.remove(mkv_path)
        except Exception:
            pass
        return mp4
    return None


# ----------------------------------------------------------------------------
# Studio: ties everything together
# ----------------------------------------------------------------------------
class Studio:
    def __init__(self):
        self.ffmpeg = find_ffmpeg()
        self.clip = ClipPlayer(self.ffmpeg)
        self.camera = Camera()
        self.audio = AudioEngine(self.clip)
        self.bg_color = (20, 20, 20)
        self.cam_layer = Layer("Webcam", self.camera.get, 0.5, 0.5, 1.0, 0)
        from capture import ScreenCapture, DesktopAudio
        self.screen = ScreenCapture()
        self.desktop_audio = DesktopAudio(self.audio.desktop)
        self.source_mode = "file"          # file / window / screen
        self.clip_layer = Layer("Movie clip", self._clip_frame, 0.70, 0.32, 0.55, 40)
        self.logo_img = None
        self.logo_path = None
        self.logo_layer = Layer("Logo", lambda: self.logo_img, 0.88, 0.12, 0.18, 0)
        self.layers = [self.cam_layer, self.clip_layer, self.logo_layer]   # bottom -> top
        self.latest = np.zeros((H, W, 3), np.uint8)
        self.aspect = "16:9"
        self.cam_layer.src_size = (1280, 720)
        self.clip_layer.src_size = (1280, 720)
        self.stream_out = None
        self.rec_out = None
        self.tracks = None
        self.audio.sink = self._sink
        self.running = True
        self.render_ms = 0.0
        threading.Thread(target=self._render_loop, daemon=True).start()

    def _clip_frame(self):
        if self.source_mode == "file":
            return self.clip.frame()
        return self.screen.get()

    def set_source(self, mode, target=None, sound_device=None, capture_sound=True):
        """mode: 'file' (built-in player), 'window' (hwnd) or 'screen' (monitor number)."""
        if mode == "file":
            self.screen.stop()
            self.desktop_audio.stop()
            self.audio.use_desktop = False
            self.source_mode = "file"
            return True
        self.clip.pause()
        self.screen.start(mode, target)
        self.source_mode = mode
        ok = True
        if capture_sound:
            ok = self.desktop_audio.start(sound_device)
        else:
            self.desktop_audio.stop()
        self.audio.use_desktop = True
        return ok

    def render(self):
        canvas = np.empty((H, W, 3), np.uint8)
        canvas[:] = self.bg_color
        for layer in list(self.layers):
            try:
                draw_layer(canvas, layer)
            except Exception:
                pass
        return canvas

    def _render_loop(self):
        nxt = time.monotonic()
        while self.running:
            t = time.monotonic()
            self.latest = self.render()
            self.render_ms = (time.monotonic() - t) * 1000
            nxt += 1 / FPS
            delay = nxt - time.monotonic()
            if delay > 0:
                time.sleep(delay)
            else:
                nxt = time.monotonic()

    def set_aspect(self, aspect):
        if self._active(self.stream_out) or self._active(self.rec_out):
            raise RuntimeError("Stop recording / streaming before changing the screen shape.")
        set_canvas(aspect)
        self.aspect = aspect
        self.latest = np.zeros((H, W, 3), np.uint8)

    def set_logo(self, path):
        if path:
            self.logo_img = load_image(path)
            self.logo_path = path
            self.logo_layer.visible = True
        else:
            self.logo_img = None
            self.logo_path = None

    def layer_by_name(self, name):
        for l in (self.cam_layer, self.clip_layer, self.logo_layer):
            if l.name == name:
                return l
        return None

    def bring_to_front(self, layer):
        self.layers.remove(layer)
        self.layers.append(layer)

    def layer_at(self, x, y):
        """Top-most visible layer under canvas point (x, y)."""
        for layer in reversed(self.layers):
            if not layer.visible or (layer is self.logo_layer and self.logo_img is None):
                continue
            lx, ly, lw, lh = layer.rect()
            if lx <= x < lx + lw and ly <= y < ly + lh:
                return layer
        return None

    # ---- outputs (stream and recording are separate) ----
    def _sink(self, mix, clip=None, voice=None):
        for o in (self.stream_out, self.rec_out):
            if o is not None and o.running:
                o.push_audio(mix)
        tw, rec = self.tracks, self.rec_out
        if tw is not None and clip is not None and rec is not None and rec.running \
                and rec.ready and not rec.paused:
            tw.push(clip, voice)

    @staticmethod
    def _active(o):
        return o is not None and o.running

    def start_stream(self, url, video_kbps=4500):
        if self._active(self.stream_out):
            return
        out = Output(self.ffmpeg, lambda: self.latest, stream_url=url, video_kbps=video_kbps)
        out.start()
        self.stream_out = out

    def stop_stream(self):
        out = self.stream_out
        if out:
            out.stop()
        return out

    def start_record(self, path, video_kbps=8000, separate_tracks=False):
        if self._active(self.rec_out):
            return
        os.makedirs(os.path.dirname(path), exist_ok=True)
        self.tracks = TrackWriter(os.path.splitext(path)[0]) if separate_tracks else None
        out = Output(self.ffmpeg, lambda: self.latest, record_path=path, video_kbps=video_kbps)
        out.start()
        self.rec_out = out

    def pause_record(self):
        if self._active(self.rec_out):
            self.rec_out.pause()

    def resume_record(self):
        if self._active(self.rec_out):
            self.rec_out.resume()

    def stop_record(self):
        """Stops recording. Returns (output, track_paths or None)."""
        out = self.rec_out
        if out:
            out.resume()
            out.stop()
        tw, self.tracks = self.tracks, None
        paths = tw.close() if tw is not None else None
        return out, paths

    def shutdown(self):
        self.stop_stream()
        self.stop_record()
        self.running = False
        self.audio.stop()
        self.screen.stop()
        self.desktop_audio.stop()
        self.camera.stop()
        self.clip.close()
