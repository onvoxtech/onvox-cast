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

import numpy as np
import cv2

W, H, FPS, SR = 1280, 720, 30, 48000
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
        s = min(W / info["width"], H / info["height"], 1.0)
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
    def __init__(self, name, source, cx=0.5, cy=0.5, width=1.0, feather=0,
                 opacity=1.0, visible=True):
        self.name = name
        self.source = source       # function returning a BGR image or None
        self.cx, self.cy = cx, cy  # centre, as fraction of the canvas
        self.width = width         # width, as fraction of the canvas width
        self.feather = feather     # soft edge in pixels
        self.opacity = opacity
        self.visible = visible
        self.last_size = (16, 9)

    def rect(self, fw=None, fh=None):
        if fw is None:
            fw, fh = self.last_size
        w = max(2, int(self.width * W))
        h = max(2, int(w * fh / fw))
        x = int(self.cx * W - w / 2)
        y = int(self.cy * H - h / 2)
        return x, y, w, h

    def to_dict(self):
        return {k: getattr(self, k) for k in ("cx", "cy", "width", "feather", "opacity", "visible")}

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


def draw_layer(canvas, layer):
    if not layer.visible:
        return
    f = layer.source()
    if f is None:
        return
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
    if mask is None and layer.opacity >= 0.999:
        canvas[y0:y1, x0:x1] = sub
        return
    a = mask[y0 - y:y1 - y, x0 - x:x1 - x] if mask is not None else 1.0
    a = a * layer.opacity
    dst = canvas[y0:y1, x0:x1].astype(np.float32)
    canvas[y0:y1, x0:x1] = (dst + (sub.astype(np.float32) - dst) * a).astype(np.uint8)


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

        self.ducked = False
        self.gain = 1.0
        self._voice_since = None
        self._last_voice = 0.0

    @staticmethod
    def devices():
        import sounddevice as sd
        ins, outs = [], []
        try:
            default_api = sd.query_hostapis(sd.default.hostapi)["name"]
        except Exception:
            default_api = None
        for i, d in enumerate(sd.query_devices()):
            api = sd.query_hostapis(d["hostapi"])["name"]
            if default_api and api != default_api:
                continue
            if d["max_input_channels"] > 0:
                ins.append((i, d["name"]))
            if d["max_output_channels"] > 0:
                outs.append((i, d["name"]))
        return ins, outs

    def start(self, mic_dev, out_dev):
        import sounddevice as sd
        self.stop()
        self.mic.clear()
        if mic_dev is not None:
            self.in_stream = sd.InputStream(device=mic_dev, channels=1, samplerate=SR,
                                            blocksize=480, dtype="float32",
                                            callback=self._in_cb)
            self.in_stream.start()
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
        a = indata[:, 0].copy()
        rms = float(np.sqrt(np.mean(a * a)))
        self.level_db = 20 * np.log10(rms + 1e-9)
        self.mic.push(a[:, None])
        if self.mic.count > SR // 4:          # keep mic delay small
            self.mic.drop_to(SR // 20)

    def _out_cb(self, outdata, frames, t, status):
        now = time.monotonic()

        # ---- voice detection ----
        if self.in_stream is not None and self.level_db > self.threshold_db:
            self._last_voice = now
            if self._voice_since is None:
                self._voice_since = now
            if now - self._voice_since >= 0.06:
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
            # again - we only put it (ducked) into the stream/recording
            clip, _ = self.desktop.pull(frames)
            clip *= gains
            outdata[:] = 0
        else:
            clip = self.clip.pull_audio(frames)
            clip = np.zeros((frames, 2), np.float32) if clip is None else clip * gains
            outdata[:] = clip * self.monitor_volume

        sink = self.sink
        if sink is not None:
            mic, _ = self.mic.pull(frames, channels=1)
            mix = clip + mic * self.mic_volume
            np.clip(mix, -1.0, 1.0, out=mix)
            sink(mix.astype(np.float32))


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
        self.layers = [self.cam_layer, self.clip_layer]   # bottom -> top
        self.latest = np.zeros((H, W, 3), np.uint8)
        self.stream_out = None
        self.rec_out = None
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

    def bring_to_front(self, layer):
        self.layers.remove(layer)
        self.layers.append(layer)

    def layer_at(self, x, y):
        """Top-most visible layer under canvas point (x, y)."""
        for layer in reversed(self.layers):
            if not layer.visible:
                continue
            lx, ly, lw, lh = layer.rect()
            if lx <= x < lx + lw and ly <= y < ly + lh:
                return layer
        return None

    # ---- outputs (stream and recording are separate) ----
    def _sink(self, a):
        for o in (self.stream_out, self.rec_out):
            if o is not None and o.running:
                o.push_audio(a)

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

    def start_record(self, path, video_kbps=8000):
        if self._active(self.rec_out):
            return
        os.makedirs(os.path.dirname(path), exist_ok=True)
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
        out = self.rec_out
        if out:
            out.resume()
            out.stop()
        return out

    def shutdown(self):
        self.stop_stream()
        self.stop_record()
        self.running = False
        self.audio.stop()
        self.screen.stop()
        self.desktop_audio.stop()
        self.camera.stop()
        self.clip.close()
