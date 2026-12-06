"""
Screen / window capture and desktop-sound capture for OnVOX Cast (Windows).

- ScreenCapture: grabs a whole monitor (mss) or one window (PrintWindow,
  falling back to grabbing that part of the screen for games that show black).
- DesktopAudio: records what your PC is playing (WASAPI loopback) so the
  game / Chrome / media-player sound goes into the stream and recording.
"""

import sys
import time
import threading

import numpy as np
import cv2

SR = 48000
MAX_W, MAX_H = 1280, 1280
IS_WIN = sys.platform == "win32"

# ----------------------------------------------------------------------------
# Windows API (ctypes) - only on Windows
# ----------------------------------------------------------------------------
if IS_WIN:
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
    try:
        dwmapi = ctypes.WinDLL("dwmapi")
    except OSError:
        dwmapi = None

    WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    class BITMAPINFOHEADER(ctypes.Structure):
        _fields_ = [("biSize", wintypes.DWORD), ("biWidth", wintypes.LONG),
                    ("biHeight", wintypes.LONG), ("biPlanes", wintypes.WORD),
                    ("biBitCount", wintypes.WORD), ("biCompression", wintypes.DWORD),
                    ("biSizeImage", wintypes.DWORD), ("biXPelsPerMeter", wintypes.LONG),
                    ("biYPelsPerMeter", wintypes.LONG), ("biClrUsed", wintypes.DWORD),
                    ("biClrImportant", wintypes.DWORD)]

    class BITMAPINFO(ctypes.Structure):
        _fields_ = [("bmiHeader", BITMAPINFOHEADER), ("bmiColors", wintypes.DWORD * 3)]

    user32.EnumWindows.argtypes = [WNDENUMPROC, wintypes.LPARAM]
    user32.EnumWindows.restype = wintypes.BOOL
    user32.IsWindowVisible.argtypes = [wintypes.HWND]
    user32.IsWindow.argtypes = [wintypes.HWND]
    user32.IsIconic.argtypes = [wintypes.HWND]
    user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
    user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.GetClientRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    user32.ClientToScreen.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.POINT)]
    user32.GetWindowDC.argtypes = [wintypes.HWND]
    user32.GetWindowDC.restype = wintypes.HDC
    user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
    user32.PrintWindow.argtypes = [wintypes.HWND, wintypes.HDC, wintypes.UINT]
    user32.PrintWindow.restype = wintypes.BOOL
    user32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.GetWindowLongW.restype = ctypes.c_long
    gdi32.CreateCompatibleDC.argtypes = [wintypes.HDC]
    gdi32.CreateCompatibleDC.restype = wintypes.HDC
    gdi32.CreateCompatibleBitmap.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int]
    gdi32.CreateCompatibleBitmap.restype = wintypes.HBITMAP
    gdi32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
    gdi32.SelectObject.restype = wintypes.HGDIOBJ
    gdi32.GetDIBits.argtypes = [wintypes.HDC, wintypes.HBITMAP, wintypes.UINT, wintypes.UINT,
                                ctypes.c_void_p, ctypes.POINTER(BITMAPINFO), wintypes.UINT]
    gdi32.GetDIBits.restype = ctypes.c_int
    gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
    gdi32.DeleteDC.argtypes = [wintypes.HDC]

    GWL_EXSTYLE = -20
    WS_EX_TOOLWINDOW = 0x00000080


def _cloaked(hwnd):
    if not dwmapi:
        return False
    val = ctypes.c_int(0)
    try:
        dwmapi.DwmGetWindowAttribute(wintypes.HWND(hwnd), 14, ctypes.byref(val), ctypes.sizeof(val))
    except Exception:
        return False
    return val.value != 0


def list_windows(exclude=("OnVOX Cast",)):
    """[(hwnd, title)] of normal visible windows."""
    if not IS_WIN:
        return []
    out = []

    def cb(hwnd, lp):
        try:
            if not user32.IsWindowVisible(hwnd):
                return True
            n = user32.GetWindowTextLengthW(hwnd)
            if n <= 0:
                return True
            if user32.GetWindowLongW(hwnd, GWL_EXSTYLE) & WS_EX_TOOLWINDOW:
                return True
            if _cloaked(hwnd):
                return True
            buf = ctypes.create_unicode_buffer(n + 1)
            user32.GetWindowTextW(hwnd, buf, n + 1)
            title = buf.value.strip()
            if title and not any(title.startswith(x) for x in exclude) and title != "Program Manager":
                out.append((hwnd, title))
        except Exception:
            pass
        return True

    user32.EnumWindows(WNDENUMPROC(cb), 0)
    return out


def list_monitors():
    """[(index, 'Screen 1 (1920x1080)')] using mss numbering (1 = first monitor)."""
    try:
        import mss
        with mss.mss() as sct:
            return [(i, f"Screen {i}  ({m['width']}x{m['height']})")
                    for i, m in enumerate(sct.monitors) if i > 0]
    except Exception:
        return []


def _client_rect_on_screen(hwnd):
    r = wintypes.RECT()
    if not user32.GetClientRect(hwnd, ctypes.byref(r)):
        return None
    pt = wintypes.POINT(0, 0)
    user32.ClientToScreen(hwnd, ctypes.byref(pt))
    return pt.x, pt.y, r.right - r.left, r.bottom - r.top


def _print_window(hwnd, w, h):
    hwnd_dc = user32.GetWindowDC(hwnd)
    if not hwnd_dc:
        return None
    mem_dc = gdi32.CreateCompatibleDC(hwnd_dc)
    bmp = gdi32.CreateCompatibleBitmap(hwnd_dc, w, h)
    old = gdi32.SelectObject(mem_dc, bmp)
    try:
        # 1 = client area only, 2 = full content (works for Chrome, players, most apps)
        if not user32.PrintWindow(hwnd, mem_dc, 3):
            return None
        bmi = BITMAPINFO()
        bmi.bmiHeader.biSize = ctypes.sizeof(BITMAPINFOHEADER)
        bmi.bmiHeader.biWidth = w
        bmi.bmiHeader.biHeight = -h          # top-down
        bmi.bmiHeader.biPlanes = 1
        bmi.bmiHeader.biBitCount = 32
        bmi.bmiHeader.biCompression = 0
        buf = ctypes.create_string_buffer(w * h * 4)
        lines = gdi32.GetDIBits(mem_dc, bmp, 0, h, buf, ctypes.byref(bmi), 0)
        if lines != h:
            return None
        return np.frombuffer(buf, np.uint8).reshape(h, w, 4)[:, :, :3].copy()
    finally:
        gdi32.SelectObject(mem_dc, old)
        gdi32.DeleteObject(bmp)
        gdi32.DeleteDC(mem_dc)
        user32.ReleaseDC(hwnd, hwnd_dc)


def _fit(img):
    h, w = img.shape[:2]
    s = min(MAX_W / w, MAX_H / h, 1.0)
    if s < 1.0:
        img = cv2.resize(img, (max(2, int(w * s)), max(2, int(h * s))), interpolation=cv2.INTER_AREA)
    return img


# ----------------------------------------------------------------------------
# Screen / window capture
# ----------------------------------------------------------------------------
class ScreenCapture:
    def __init__(self, fps=30):
        self.fps = fps
        self.mode = None        # "window" or "screen"
        self.target = None      # hwnd or monitor index
        self.frame = None
        self.running = False
        self.status = ""
        self._thread = None
        self._use_screen_grab = False

    def start(self, mode, target):
        self.stop()
        self.mode, self.target = mode, target
        self.frame = None
        self.status = "Starting…"
        self._use_screen_grab = False
        self.running = True
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()

    def stop(self):
        self.running = False
        if self._thread is not None:
            self._thread.join(1.0)
        self._thread = None
        self.frame = None

    def get(self):
        return self.frame

    def _loop(self):
        try:
            import mss
        except ImportError:
            self.status = "Missing package 'mss' - run install.bat"
            self.running = False
            return
        black_count = 0
        with mss.mss() as sct:
            nxt = time.monotonic()
            while self.running:
                img = None
                try:
                    if self.mode == "screen":
                        mons = sct.monitors
                        idx = self.target if 0 < self.target < len(mons) else 1
                        img = np.asarray(sct.grab(mons[idx]))[:, :, :3]
                        self.status = "Capturing screen"
                    elif self.mode == "window" and IS_WIN:
                        hwnd = self.target
                        if not user32.IsWindow(hwnd):
                            self.status = "Window was closed"
                        elif user32.IsIconic(hwnd):
                            self.status = "Window is minimised - restore it"
                        else:
                            rect = _client_rect_on_screen(hwnd)
                            if rect and rect[2] > 1 and rect[3] > 1:
                                x, y, w, h = rect
                                if not self._use_screen_grab:
                                    img = _print_window(hwnd, w, h)
                                    if img is not None and img[::8, ::8].max() < 4:
                                        black_count += 1
                                        if black_count >= 15:
                                            # games often give black - grab that screen area instead
                                            self._use_screen_grab = True
                                        img = None
                                    else:
                                        black_count = 0
                                if self._use_screen_grab:
                                    img = np.asarray(sct.grab(
                                        {"left": x, "top": y, "width": w, "height": h}))[:, :, :3]
                                    self.status = "Capturing window (screen area - keep it uncovered)"
                                elif img is not None:
                                    self.status = "Capturing window"
                except Exception as e:
                    self.status = f"Capture error: {e}"
                    img = None
                if img is not None:
                    self.frame = _fit(np.ascontiguousarray(img))
                nxt += 1 / self.fps
                d = nxt - time.monotonic()
                if d > 0:
                    time.sleep(d)
                else:
                    nxt = time.monotonic()


# ----------------------------------------------------------------------------
# Desktop sound (WASAPI loopback via PyAudioWPatch)
# ----------------------------------------------------------------------------
class DesktopAudio:
    def __init__(self, ring):
        self.ring = ring
        self.pa = None
        self.stream = None
        self.rate = SR
        self.ch = 2
        self.status = "Off"

    @staticmethod
    def devices():
        """[(index, name)] of loopback devices; the default speakers come first."""
        try:
            import pyaudiowpatch as pyaudio
        except ImportError:
            return []
        p = pyaudio.PyAudio()
        try:
            devs = [(d["index"], d["name"]) for d in p.get_loopback_device_info_generator()]
            try:
                default = p.get_default_wasapi_loopback()
                devs.sort(key=lambda d: d[0] != default["index"])
            except Exception:
                pass
            return devs
        finally:
            p.terminate()

    def start(self, index=None):
        self.stop()
        try:
            import pyaudiowpatch as pyaudio
        except ImportError:
            self.status = "Missing package 'pyaudiowpatch' - run install.bat"
            return False
        self._pa_mod = pyaudio
        self.pa = pyaudio.PyAudio()
        try:
            if index is None:
                info = self.pa.get_default_wasapi_loopback()
            else:
                info = self.pa.get_device_info_by_index(index)
            self.rate = int(info["defaultSampleRate"])
            self.ch = max(1, int(info["maxInputChannels"]))
            self.stream = self.pa.open(format=pyaudio.paFloat32, channels=self.ch, rate=self.rate,
                                       input=True, input_device_index=info["index"],
                                       frames_per_buffer=int(self.rate / 100),
                                       stream_callback=self._cb)
            self.stream.start_stream()
            self.status = f"Capturing: {info['name']}"
            return True
        except Exception as e:
            self.status = f"Could not capture PC sound: {e}"
            self.stop(keep_status=True)
            return False

    def _cb(self, in_data, frame_count, time_info, status):
        a = np.frombuffer(in_data, np.float32).reshape(-1, self.ch)
        a = to_stereo_48k(a, self.rate)
        self.ring.push(a)
        if self.ring.count > SR // 4:          # keep delay small
            self.ring.drop_to(SR // 20)
        return (None, self._pa_mod.paContinue)

    def stop(self, keep_status=False):
        if self.stream is not None:
            try:
                self.stream.stop_stream()
                self.stream.close()
            except Exception:
                pass
        if self.pa is not None:
            try:
                self.pa.terminate()
            except Exception:
                pass
        self.stream = self.pa = None
        self.ring.clear()
        if not keep_status:
            self.status = "Off"


def to_stereo_48k(a, rate):
    if a.shape[1] == 1:
        a = np.repeat(a, 2, axis=1)
    elif a.shape[1] > 2:
        a = a[:, :2]
    if rate != SR and len(a) > 1:
        n = max(1, int(round(len(a) * SR / rate)))
        src = np.arange(len(a), dtype=np.float32)
        x = np.linspace(0, len(a) - 1, n, dtype=np.float32)
        a = np.stack([np.interp(x, src, a[:, 0]), np.interp(x, src, a[:, 1])], axis=1)
    return np.ascontiguousarray(a, dtype=np.float32)
