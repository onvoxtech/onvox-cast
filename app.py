"""
OnVOX Cast - live streaming & recording studio for reaction videos.
Made by OnVOX Technologies.

Run:  python app.py      (or double-click run.bat)
"""

import os
import sys
import json
import shutil
import time
import datetime
import threading
import tkinter as tk
from tkinter import ttk, filedialog, messagebox, colorchooser

HERE = os.path.dirname(os.path.abspath(__file__))
from theme import (APP_NAME, APP_VERSION, COMPANY, BG, PANEL, PANEL2, FG, MUTED, CYAN, BLUE,
                   PURPLE, RED, GREEN, AMBER, FONT, apply_theme, load_logo, set_window_icon,
                   data_dir, resource_path)
SETTINGS_FILE = os.path.join(data_dir(), "settings.json")

missing = []
for mod, pip_name in [("numpy", "numpy"), ("cv2", "opencv-python"),
                      ("sounddevice", "sounddevice"), ("PIL", "pillow"),
                      ("imageio_ffmpeg", "imageio-ffmpeg")]:
    try:
        __import__(mod)
    except Exception:
        missing.append(pip_name)
if missing:
    r = tk.Tk()
    r.withdraw()
    messagebox.showerror(APP_NAME, "Please run install.bat first.\n\nMissing: " + ", ".join(missing))
    sys.exit(1)

import cv2
from PIL import Image, ImageTk
from engine import Studio, AudioEngine, W, H, remux_to_mp4
from capture import list_windows, list_monitors, DesktopAudio

PW, PH = 800, 450        # preview size on screen
YOUTUBE_SERVER = "rtmp://a.rtmp.youtube.com/live2"


def fmt_time(t):
    t = max(0, int(t))
    h, rem = divmod(t, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


class App:
    def __init__(self, root):
        self.root = root
        root.title(f"{APP_NAME} - by {COMPANY}")
        root.minsize(1000, 700)
        self.pw, self.ph = PW, PH           # current preview size (changes when you drag the divider)
        set_window_icon(root)

        try:
            self.studio = Studio()
        except Exception as e:
            messagebox.showerror(APP_NAME, str(e))
            sys.exit(1)

        self.settings = self._load_settings()
        self.selected = self.studio.clip_layer
        self._sync_guard = False
        self._drag = None
        self._seeking = False
        self._errors_shown = set()
        self._rec_finishing = False
        self._rec_done = None
        self._last_saved = None

        apply_theme(root)

        self._build_ui()
        self._apply_settings()
        self._start_audio()
        self._start_camera(show_error=False)
        root.bind("<space>", self._space)
        root.protocol("WM_DELETE_WINDOW", self.on_close)
        self.tick()

    # ======================================================================
    # UI
    # ======================================================================
    def _build_ui(self):
        # --- brand header ---
        header = tk.Frame(self.root, bg=BG)
        header.grid(row=0, column=0, columnspan=2, sticky="we", padx=10, pady=(8, 0))
        try:
            self._logo = load_logo("onvox_cast_logo.png", height=58)
            tk.Label(header, image=self._logo, bg=BG, bd=0).pack(side="left")
        except Exception:
            tk.Label(header, text=APP_NAME, bg=BG, fg=CYAN, font=(FONT, 22, "bold")).pack(side="left")
        made = tk.Frame(header, bg=BG)
        made.pack(side="right")
        tk.Label(made, text="Made by", bg=BG, fg=MUTED, font=(FONT, 9)).pack(side="left", padx=(0, 6))
        try:
            self._company = load_logo("onvox_technologies_logo.png", height=38)
            tk.Label(made, image=self._company, bg=BG, bd=0).pack(side="left")
        except Exception:
            tk.Label(made, text=COMPANY, bg=BG, fg=CYAN, font=(FONT, 11, "bold")).pack(side="left")
        glow = tk.Canvas(self.root, height=3, bg=BG, highlightthickness=0)
        glow.grid(row=1, column=0, columnspan=2, sticky="we", padx=10, pady=(6, 0))
        glow.bind("<Configure>", lambda e: self._draw_glow(glow, e.width))

        # draggable divider between the preview (left) and the settings (right)
        self.paned = tk.PanedWindow(self.root, orient="horizontal", bg="#1f2f66", bd=0,
                                    sashwidth=6, sashrelief="flat", sashpad=0,
                                    opaqueresize=True, showhandle=False)
        self.paned.grid(row=2, column=0, columnspan=2, sticky="nsew", padx=4)
        left = ttk.Frame(self.paned, padding=8)
        right = ttk.Frame(self.paned, padding=(8, 8, 8, 8))
        self.paned.add(left, minsize=520, stretch="always")
        self.paned.add(right, minsize=380, stretch="never", width=470)
        self.root.columnconfigure(0, weight=1)
        self.root.rowconfigure(2, weight=1)

        # --- footer ---
        foot = tk.Frame(self.root, bg=BG)
        foot.grid(row=3, column=0, columnspan=2, sticky="we", padx=10, pady=(0, 6))
        tk.Label(foot, text=f"{APP_NAME} v{APP_VERSION}  •  © {datetime.date.today().year} {COMPANY}. All rights reserved.",
                 bg=BG, fg=MUTED, font=(FONT, 8)).pack(side="left")
        self.perf_lbl = tk.Label(foot, text="", bg=BG, fg=MUTED, font=(FONT, 8))
        self.perf_lbl.pack(side="right")

        # --- status bar above preview ---
        top = ttk.Frame(left)
        top.pack(fill="x")
        self.live_lbl = tk.Label(top, text="● OFFLINE", fg=MUTED, bg=BG, font=(FONT, 11, "bold"))
        self.live_lbl.pack(side="left")
        self.duck_lbl = tk.Label(top, text="", bg=BG, font=(FONT, 11, "bold"))
        self.duck_lbl.pack(side="right")

        # --- preview ---
        # the preview fills whatever space it has (16:9), so it grows when you drag the divider
        self.pv_box = tk.Frame(left, bg=BG, width=PW, height=PH)
        self.pv_box.pack(fill="both", expand=True, pady=4)
        self.pv_box.pack_propagate(False)
        self.pv_box.bind("<Configure>", self._fit_preview)
        self.preview = tk.Label(self.pv_box, bg="#000000", width=PW, height=PH, cursor="fleur",
                                highlightthickness=1, highlightbackground="#1f2f66", bd=0)
        self.preview.place(relx=0.5, rely=0.5, anchor="center")
        self.preview.bind("<ButtonPress-1>", self._p_press)
        self.preview.bind("<B1-Motion>", self._p_drag)
        self.preview.bind("<ButtonRelease-1>", lambda e: setattr(self, "_drag", None))
        self.preview.bind("<MouseWheel>", self._p_wheel)
        tk.Label(left, fg=MUTED, bg=BG, text="Click a layer to select it - drag to move - mouse wheel to resize",
                 font=(FONT, 9)).pack()

        # --- clip transport ---
        tr = ttk.Frame(left)
        tr.pack(fill="x", pady=(6, 0))
        ttk.Button(tr, text="📂 Open clip", style="Accent.TButton", command=self.open_clip).pack(side="left")
        ttk.Button(tr, text="⏪ 10s", width=7, command=lambda: self._skip(-10)).pack(side="left", padx=(8, 0))
        self.play_btn = ttk.Button(tr, text="▶ Play", width=9, style="Accent.TButton", command=self.toggle_play)
        self.play_btn.pack(side="left", padx=2)
        ttk.Button(tr, text="10s ⏩", width=7, command=lambda: self._skip(10)).pack(side="left")
        ttk.Button(tr, text="■ Stop", width=7, command=self.stop_clip).pack(side="left", padx=2)
        self.loop_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(tr, text="Loop", variable=self.loop_var,
                        command=lambda: setattr(self.studio.clip, "loop", self.loop_var.get())
                        ).pack(side="left", padx=6)
        self.time_lbl = ttk.Label(tr, text="0:00 / 0:00", width=16, anchor="e")
        self.time_lbl.pack(side="right")

        self.seek_var = tk.DoubleVar(value=0)
        self.seek = ttk.Scale(left, from_=0, to=1, variable=self.seek_var)
        self.seek.pack(fill="x", pady=(4, 0))
        self.seek.bind("<ButtonPress-1>", lambda e: setattr(self, "_seeking", True))
        self.seek.bind("<ButtonRelease-1>", self._seek_release)
        self.clip_name = ttk.Label(left, text="No clip loaded", style="Muted.TLabel")
        self.clip_name.pack(anchor="w")

        # --- recording + streaming buttons (always visible) ---
        bar = ttk.Frame(left)
        bar.pack(fill="x", pady=(10, 0))
        rec = ttk.LabelFrame(bar, text=" Recording ", padding=6)
        rec.pack(side="left", fill="x", expand=True)
        self.rec_btn = ttk.Button(rec, text="● Record", width=10, style="Rec.TButton", command=self.start_record)
        self.rec_btn.pack(side="left")
        self.pause_btn = ttk.Button(rec, text="⏸ Pause", width=10, command=self.pause_record)
        self.pause_btn.pack(side="left", padx=3)
        self.rstop_btn = ttk.Button(rec, text="■ Stop", width=8, command=self.stop_record)
        self.rstop_btn.pack(side="left")
        self.rec_lbl = tk.Label(rec, text="Not recording", fg=MUTED, bg=BG, font=(FONT, 10, "bold"))
        self.rec_lbl.pack(side="left", padx=8)

        live = ttk.LabelFrame(bar, text=" Live stream ", padding=6)
        live.pack(side="left", fill="x", expand=True, padx=(8, 0))
        self.live_btn = ttk.Button(live, text="📡 Go Live", width=11, style="Live.TButton", command=self.start_stream)
        self.live_btn.pack(side="left")
        self.end_btn = ttk.Button(live, text="■ End stream", width=12, command=self.stop_stream)
        self.end_btn.pack(side="left", padx=3)
        self.stream_lbl = tk.Label(live, text="Offline", fg=MUTED, bg=BG, font=(FONT, 10, "bold"))
        self.stream_lbl.pack(side="left", padx=8)

        # --- tabs ---
        nb = ttk.Notebook(right)
        nb.pack(fill="both", expand=True)
        self._tab_layout(nb)
        self._tab_clips(nb)
        self._tab_audio(nb)
        self._tab_camera(nb)
        self._tab_live(nb)
        self._tab_about(nb)

    def _fit_preview(self, e):
        w = max(320, e.width - 4)
        h = max(180, e.height - 4)
        if w / h > W / H:
            w = int(h * W / H)
        else:
            h = int(w * H / W)
        self.pw, self.ph = w, h

    @staticmethod
    def _draw_glow(c, width):
        """Neon line in the logo colours: cyan -> blue -> purple."""
        c.delete("all")
        stops = [(0x14, 0xE0, 0xFF), (0x2F, 0x6B, 0xFF), (0x9A, 0x4D, 0xFF), (0xD6, 0x5C, 0xFF)]
        n = max(1, width // 4)
        for i in range(n):
            t = i / max(1, n - 1) * (len(stops) - 1)
            k = min(int(t), len(stops) - 2)
            f = t - k
            r, g, b = (int(stops[k][j] + (stops[k + 1][j] - stops[k][j]) * f) for j in range(3))
            c.create_rectangle(i * 4, 0, i * 4 + 4, 3, fill=f"#{r:02x}{g:02x}{b:02x}", width=0)

    def _slider(self, parent, row, text, var, lo, hi, fmt, cmd=None):
        ttk.Label(parent, text=text).grid(row=row, column=0, sticky="w", pady=3)
        val = ttk.Label(parent, width=7)
        val.grid(row=row, column=2, sticky="w")

        def upd(*_):
            val.configure(text=fmt.format(var.get()))
            if cmd:
                cmd()
        ttk.Scale(parent, from_=lo, to=hi, variable=var, length=220,
                  command=lambda _v: upd()).grid(row=row, column=1, sticky="we", padx=6)
        var.trace_add("write", lambda *_: val.configure(text=fmt.format(var.get())))
        val.configure(text=fmt.format(var.get()))

    # ---------------- Layout tab ----------------
    def _tab_layout(self, nb):
        f = ttk.Frame(nb, padding=12)
        nb.add(f, text="  Layout  ")
        f.columnconfigure(1, weight=1)

        ttk.Label(f, text="Selected layer:", font=(FONT, 10, "bold")).grid(row=0, column=0, sticky="w")
        self.sel_var = tk.StringVar(value="clip")
        rb = ttk.Frame(f)
        rb.grid(row=0, column=1, columnspan=2, sticky="w")
        ttk.Radiobutton(rb, text="🎬 Movie clip", value="clip", variable=self.sel_var,
                        command=self._select_from_radio).pack(side="left")
        ttk.Radiobutton(rb, text="📷 Webcam", value="cam", variable=self.sel_var,
                        command=self._select_from_radio).pack(side="left", padx=10)

        self.l_visible = tk.BooleanVar(value=True)
        self.l_size = tk.DoubleVar(value=55)
        self.l_feather = tk.DoubleVar(value=40)
        self.l_opacity = tk.DoubleVar(value=100)
        self.l_x = tk.DoubleVar(value=50)
        self.l_y = tk.DoubleVar(value=50)

        ttk.Checkbutton(f, text="Show this layer", variable=self.l_visible,
                        command=self._layer_from_ui).grid(row=1, column=0, sticky="w", pady=(8, 4))
        self._slider(f, 2, "Size:", self.l_size, 10, 200, "{:.0f} %", self._layer_from_ui)
        self._slider(f, 3, "Blur edges (blend):", self.l_feather, 0, 200, "{:.0f} px", self._layer_from_ui)
        self._slider(f, 4, "Opacity:", self.l_opacity, 10, 100, "{:.0f} %", self._layer_from_ui)
        self._slider(f, 5, "Left ↔ Right:", self.l_x, -20, 120, "{:.0f}", self._layer_from_ui)
        self._slider(f, 6, "Up ↕ Down:", self.l_y, -20, 120, "{:.0f}", self._layer_from_ui)

        b = ttk.Frame(f)
        b.grid(row=7, column=0, columnspan=3, sticky="w", pady=8)
        ttk.Button(b, text="Bring to front", command=self._bring_front).pack(side="left")
        ttk.Button(b, text="Center", command=self._center).pack(side="left", padx=4)
        ttk.Button(b, text="Fill screen", command=self._fill).pack(side="left")

        ttk.Separator(f).grid(row=8, column=0, columnspan=3, sticky="we", pady=8)
        ttk.Label(f, text="Quick layouts:", font=(FONT, 10, "bold")).grid(row=9, column=0, sticky="w")
        q = ttk.Frame(f)
        q.grid(row=10, column=0, columnspan=3, sticky="w", pady=4)
        ttk.Button(q, text="Webcam full + clip top-right", command=lambda: self._preset(1)).grid(row=0, column=0, sticky="we", pady=2)
        ttk.Button(q, text="Clip full + webcam bottom-right", command=lambda: self._preset(2)).grid(row=1, column=0, sticky="we", pady=2)
        ttk.Button(q, text="Clip full + webcam bottom-left", command=lambda: self._preset(3)).grid(row=2, column=0, sticky="we", pady=2)
        ttk.Button(q, text="Side by side", command=lambda: self._preset(4)).grid(row=3, column=0, sticky="we", pady=2)

        self.outline_var = tk.BooleanVar(value=True)
        ttk.Checkbutton(f, text="Show yellow outline in preview (never recorded)",
                        variable=self.outline_var).grid(row=11, column=0, columnspan=3, sticky="w", pady=(10, 0))

    # ---------------- Source / Clips tab ----------------
    def _tab_clips(self, nb):
        f = ttk.Frame(nb, padding=12)
        nb.add(f, text="  Source / Clips  ")
        src = ttk.LabelFrame(f, text=" What do you want to react to? ", padding=8)
        src.pack(fill="x")
        src.columnconfigure(1, weight=1)

        self.src_mode = tk.StringVar(value="file")
        self.cap_sound = tk.BooleanVar(value=True)
        self.win_list, self.mon_list, self.snd_list = [], [], []

        ttk.Radiobutton(src, text="🎬 Video file (built-in player - list below)", value="file",
                        variable=self.src_mode, command=self._apply_source
                        ).grid(row=0, column=0, columnspan=3, sticky="w", pady=2)
        ttk.Radiobutton(src, text="🪟 A window (Chrome, VLC, a game…)", value="window",
                        variable=self.src_mode, command=self._apply_source
                        ).grid(row=1, column=0, columnspan=3, sticky="w", pady=(6, 2))
        self.win_box = ttk.Combobox(src, state="readonly", width=44)
        self.win_box.grid(row=2, column=0, columnspan=2, sticky="we", padx=(22, 0))
        ttk.Button(src, text="Refresh", command=self._refresh_sources).grid(row=2, column=2, padx=4)
        self.win_box.bind("<<ComboboxSelected>>", lambda e: (self.src_mode.set("window"), self._apply_source()))

        ttk.Radiobutton(src, text="🖥 Whole screen", value="screen",
                        variable=self.src_mode, command=self._apply_source
                        ).grid(row=3, column=0, columnspan=3, sticky="w", pady=(6, 2))
        self.mon_box = ttk.Combobox(src, state="readonly", width=44)
        self.mon_box.grid(row=4, column=0, columnspan=2, sticky="we", padx=(22, 0))
        self.mon_box.bind("<<ComboboxSelected>>", lambda e: (self.src_mode.set("screen"), self._apply_source()))

        ttk.Checkbutton(src, text="Include PC sound (game / Chrome / player audio)", variable=self.cap_sound,
                        command=self._apply_source).grid(row=5, column=0, columnspan=3, sticky="w", pady=(10, 2))
        ttk.Label(src, text="PC sound from:").grid(row=6, column=0, sticky="w", padx=(22, 0))
        self.snd_box = ttk.Combobox(src, state="readonly", width=34)
        self.snd_box.grid(row=6, column=1, columnspan=2, sticky="we", padx=4)
        self.snd_box.bind("<<ComboboxSelected>>", lambda e: self._apply_source())
        self.src_status = ttk.Label(src, text="", foreground=MUTED, wraplength=400, justify="left")
        self.src_status.grid(row=7, column=0, columnspan=3, sticky="w", pady=(8, 0))

        clips = ttk.LabelFrame(f, text=" Video files ", padding=8)
        clips.pack(fill="both", expand=True, pady=(10, 0))
        self.playlist = tk.Listbox(clips, height=8, activestyle="dotbox")
        self.playlist.pack(fill="both", expand=True, pady=4)
        self.playlist.bind("<Double-Button-1>", self._play_from_list)
        self.playlist_paths = []
        b = ttk.Frame(clips)
        b.pack(fill="x")
        ttk.Button(b, text="Add clips…", command=self._add_clips).pack(side="left")
        ttk.Button(b, text="Remove", command=self._remove_clip).pack(side="left", padx=4)
        ttk.Button(b, text="Load selected", command=self._play_from_list).pack(side="right")
        self._refresh_sources()

    def _refresh_sources(self):
        old_win = self.win_box.get()
        self.win_list = list_windows()
        self.win_box["values"] = [t if len(t) < 70 else t[:67] + "…" for _, t in self.win_list]
        titles = [t for _, t in self.win_list]
        if old_win in self.win_box["values"]:
            self.win_box.current(list(self.win_box["values"]).index(old_win))

        self.mon_list = list_monitors()
        self.mon_box["values"] = [n for _, n in self.mon_list]
        if self.mon_list and self.mon_box.current() < 0:
            self.mon_box.current(0)

        old_snd = self.snd_box.get()
        try:
            self.snd_list = DesktopAudio.devices()
        except Exception:
            self.snd_list = []
        names = [n for _, n in self.snd_list]
        self.snd_box["values"] = names
        if old_snd in names:
            self.snd_box.current(names.index(old_snd))
        elif names:
            self.snd_box.current(0)        # default speakers / headphones
        return titles

    def _apply_source(self):
        mode = self.src_mode.get()
        target = None
        if mode == "window":
            i = self.win_box.current()
            if i < 0 or i >= len(self.win_list):
                self.src_status.configure(text="👉 Pick a window from the list (press Refresh if it's missing).",
                                          foreground=AMBER)
                return
            target = self.win_list[i][0]
            self.clip_name.configure(text="Source: window - " + self.win_list[i][1])
        elif mode == "screen":
            i = self.mon_box.current()
            target = self.mon_list[i][0] if 0 <= i < len(self.mon_list) else 1
            self.clip_name.configure(text=f"Source: whole screen {target}")
        else:
            path = self.studio.clip.path
            self.clip_name.configure(text=os.path.basename(path) if path else "No clip loaded")
        j = self.snd_box.current()
        snd = self.snd_list[j][0] if 0 <= j < len(self.snd_list) else None
        ok = self.studio.set_source(mode, target, snd, self.cap_sound.get())
        if mode != "file" and self.cap_sound.get() and not ok:
            messagebox.showwarning("PC sound", self.studio.desktop_audio.status)
        self._select(self.studio.clip_layer)

    # ---------------- Audio tab ----------------
    def _tab_audio(self, nb):
        f = ttk.Frame(nb, padding=12)
        nb.add(f, text="  Audio / Ducking  ")
        f.columnconfigure(1, weight=1)

        try:
            self.ins, self.outs = AudioEngine.devices()
        except Exception as e:
            self.ins, self.outs = [], []
            messagebox.showerror("Audio", f"Could not list audio devices:\n{e}")

        ttk.Label(f, text="Microphone:").grid(row=0, column=0, sticky="w")
        self.mic_box = ttk.Combobox(f, state="readonly", values=[n for _, n in self.ins], width=40)
        self.mic_box.grid(row=0, column=1, columnspan=2, sticky="we", pady=3)
        ttk.Label(f, text="Headphones:").grid(row=1, column=0, sticky="w")
        self.out_box = ttk.Combobox(f, state="readonly", values=[n for _, n in self.outs], width=40)
        self.out_box.grid(row=1, column=1, columnspan=2, sticky="we", pady=3)
        self.mic_box.bind("<<ComboboxSelected>>", lambda e: self._start_audio())
        self.out_box.bind("<<ComboboxSelected>>", lambda e: self._start_audio())

        ttk.Label(f, text="Your voice level:").grid(row=2, column=0, sticky="w", pady=(10, 3))
        self.meter = tk.Canvas(f, width=300, height=20, bg=PANEL2, highlightthickness=0)
        self.meter.grid(row=2, column=1, columnspan=2, sticky="w", pady=(10, 3))

        a = self.studio.audio
        self.duck_on = tk.BooleanVar(value=True)
        self.threshold = tk.DoubleVar(value=-35)
        self.duck_pct = tk.DoubleVar(value=12)
        self.hold = tk.DoubleVar(value=0.8)
        self.clip_vol = tk.DoubleVar(value=100)
        self.mic_vol = tk.DoubleVar(value=100)
        self.mon_vol = tk.DoubleVar(value=100)

        def push(*_):
            a.auto_duck = self.duck_on.get()
            a.threshold_db = self.threshold.get()
            a.duck_level = self.duck_pct.get() / 100
            a.hold = self.hold.get()
            a.clip_volume = self.clip_vol.get() / 100
            a.mic_volume = self.mic_vol.get() / 100
            a.monitor_volume = self.mon_vol.get() / 100

        ttk.Checkbutton(f, text="AUTO-DUCK: lower the movie when I talk", variable=self.duck_on,
                        command=push).grid(row=3, column=0, columnspan=3, sticky="w", pady=6)
        self._slider(f, 4, "Voice sensitivity (red line):", self.threshold, -70, -5, "{:.0f} dB", push)
        self._slider(f, 5, "Movie volume while talking:", self.duck_pct, 0, 50, "{:.0f} %", push)
        self._slider(f, 6, "Wait after I stop talking:", self.hold, 0.2, 3.0, "{:.1f} s", push)
        ttk.Separator(f).grid(row=7, column=0, columnspan=3, sticky="we", pady=8)
        self._slider(f, 8, "Movie volume (normal):", self.clip_vol, 0, 150, "{:.0f} %", push)
        self._slider(f, 9, "Mic volume (in video):", self.mic_vol, 0, 300, "{:.0f} %", push)
        self._slider(f, 10, "Headphone volume:", self.mon_vol, 0, 100, "{:.0f} %", push)
        self._push_audio = push
        ttk.Label(f, foreground=MUTED, justify="left", text=(
            "Tip: set the red line just above the bar when you are silent.\n"
            "Use headphones - speakers will make the mic hear the movie.")
        ).grid(row=11, column=0, columnspan=3, sticky="w", pady=(10, 0))

    # ---------------- Camera tab ----------------
    def _tab_camera(self, nb):
        f = ttk.Frame(nb, padding=12)
        nb.add(f, text="  Webcam  ")
        self.cam_index = tk.IntVar(value=0)
        self.mirror = tk.BooleanVar(value=True)
        ttk.Label(f, text="Webcam number:").grid(row=0, column=0, sticky="w")
        ttk.Spinbox(f, from_=0, to=9, width=5, textvariable=self.cam_index).grid(row=0, column=1, sticky="w", padx=6)
        ttk.Button(f, text="Start / switch webcam", command=self._start_camera).grid(row=0, column=2, padx=4)
        ttk.Button(f, text="Turn off", command=self.studio.camera.stop).grid(row=0, column=3)
        ttk.Checkbutton(f, text="Mirror (flip left-right)", variable=self.mirror,
                        command=lambda: setattr(self.studio.camera, "mirror", self.mirror.get())
                        ).grid(row=1, column=0, columnspan=3, sticky="w", pady=8)
        ttk.Label(f, text="Background colour (behind everything):").grid(row=2, column=0, columnspan=2, sticky="w")
        ttk.Button(f, text="Choose…", command=self._pick_bg).grid(row=2, column=2, sticky="w")
        ttk.Label(f, foreground=MUTED, text="If the wrong camera shows, try number 1, 2…").grid(
            row=3, column=0, columnspan=4, sticky="w", pady=8)

    # ---------------- Live / Record tab ----------------
    def _tab_live(self, nb):
        f = ttk.Frame(nb, padding=12)
        nb.add(f, text="  Stream / Record settings  ")
        f.columnconfigure(1, weight=1)

        self.server = tk.StringVar(value=YOUTUBE_SERVER)
        self.key = tk.StringVar()
        self.bitrate = tk.StringVar(value="4500")
        self.rec_bitrate = tk.StringVar(value="8000")
        self.rec_dir = tk.StringVar(value=os.path.join(os.path.expanduser("~"), "Videos", APP_NAME))
        self.ask_save = tk.BooleanVar(value=True)

        ttk.Label(f, text="📡 YouTube live stream", font=(FONT, 10, "bold")).grid(row=0, column=0, columnspan=3, sticky="w")
        ttk.Label(f, text="Server URL:").grid(row=1, column=0, sticky="w", pady=3)
        ttk.Entry(f, textvariable=self.server).grid(row=1, column=1, columnspan=2, sticky="we")
        ttk.Label(f, text="Stream key:").grid(row=2, column=0, sticky="w", pady=3)
        self.key_entry = ttk.Entry(f, textvariable=self.key, show="•")
        self.key_entry.grid(row=2, column=1, sticky="we")
        self.show_key = tk.BooleanVar(value=False)
        ttk.Checkbutton(f, text="show", variable=self.show_key,
                        command=lambda: self.key_entry.configure(show="" if self.show_key.get() else "•")
                        ).grid(row=2, column=2, padx=4)
        ttk.Label(f, text="Stream quality (kbps):").grid(row=3, column=0, sticky="w", pady=3)
        ttk.Combobox(f, textvariable=self.bitrate, values=["2500", "3500", "4500", "6000"], width=8
                     ).grid(row=3, column=1, sticky="w")
        ttk.Label(f, foreground=MUTED, justify="left", text=(
            "Stream key: YouTube Studio → Create → Go live → Stream → copy 'Stream key'.")
        ).grid(row=4, column=0, columnspan=3, sticky="w", pady=(2, 0))

        ttk.Separator(f).grid(row=5, column=0, columnspan=3, sticky="we", pady=12)
        ttk.Label(f, text="⏺ Recording (saved as MP4)", font=(FONT, 10, "bold")).grid(row=6, column=0, columnspan=3, sticky="w")
        ttk.Label(f, text="Save folder:").grid(row=7, column=0, sticky="w", pady=3)
        ttk.Entry(f, textvariable=self.rec_dir).grid(row=7, column=1, sticky="we")
        ttk.Button(f, text="Browse…", command=self._pick_dir).grid(row=7, column=2, padx=4)
        ttk.Label(f, text="Recording quality (kbps):").grid(row=8, column=0, sticky="w", pady=3)
        ttk.Combobox(f, textvariable=self.rec_bitrate, values=["4500", "6000", "8000", "12000"], width=8
                     ).grid(row=8, column=1, sticky="w")
        ttk.Checkbutton(f, text="Ask me where to save (Save As…) when I stop recording",
                        variable=self.ask_save).grid(row=9, column=0, columnspan=3, sticky="w", pady=4)
        ttk.Button(f, text="📁 Open recordings folder", command=self._open_folder).grid(row=10, column=0, columnspan=2, sticky="w", pady=4)
        self.saved_lbl = ttk.Label(f, text="", foreground=GREEN, wraplength=380, justify="left")
        self.saved_lbl.grid(row=11, column=0, columnspan=3, sticky="w", pady=(6, 0))
        ttk.Label(f, foreground=MUTED, justify="left", text=(
            "Output: 1280×720, 30 fps. Streaming and recording at the same time\n"
            "uses more CPU - lower the qualities if the video stutters.")
        ).grid(row=12, column=0, columnspan=3, sticky="w", pady=(12, 0))

    # ---------------- About tab ----------------
    def _tab_about(self, nb):
        f = ttk.Frame(nb, padding=16)
        nb.add(f, text="  About  ")
        try:
            self._about_logo = load_logo("onvox_cast_banner.png", width=420)
            tk.Label(f, image=self._about_logo, bg=BG, bd=0).pack(pady=(0, 6))
        except Exception:
            pass
        ttk.Label(f, text=f"{APP_NAME}  -  version {APP_VERSION}", style="Title.TLabel").pack()
        ttk.Label(f, text="Live streaming & recording studio for reaction videos",
                  style="Muted.TLabel").pack(pady=(2, 14))
        ttk.Separator(f).pack(fill="x", pady=6)
        ttk.Label(f, text="Developed by", style="Muted.TLabel").pack(pady=(8, 2))
        try:
            self._about_company = load_logo("onvox_technologies_banner.png", width=360)
            tk.Label(f, image=self._about_company, bg=BG, bd=0).pack()
        except Exception:
            ttk.Label(f, text=COMPANY, style="Title.TLabel").pack()
        ttk.Label(f, text=f"© {datetime.date.today().year} {COMPANY}. All rights reserved.",
                  style="Muted.TLabel").pack(pady=(10, 0))

    # ======================================================================
    # Layer editing
    # ======================================================================
    def _select(self, layer):
        self.selected = layer
        self.sel_var.set("clip" if layer is self.studio.clip_layer else "cam")
        self._layer_to_ui()

    def _select_from_radio(self):
        self._select(self.studio.clip_layer if self.sel_var.get() == "clip" else self.studio.cam_layer)

    def _layer_to_ui(self):
        l = self.selected
        self._sync_guard = True
        self.l_visible.set(l.visible)
        self.l_size.set(round(l.width * 100))
        self.l_feather.set(l.feather)
        self.l_opacity.set(round(l.opacity * 100))
        self.l_x.set(round(l.cx * 100))
        self.l_y.set(round(l.cy * 100))
        self._sync_guard = False

    def _layer_from_ui(self):
        if self._sync_guard:
            return
        l = self.selected
        l.visible = self.l_visible.get()
        l.width = self.l_size.get() / 100
        l.feather = int(self.l_feather.get())
        l.opacity = self.l_opacity.get() / 100
        l.cx = self.l_x.get() / 100
        l.cy = self.l_y.get() / 100

    def _bring_front(self):
        self.studio.bring_to_front(self.selected)

    def _center(self):
        self.selected.cx, self.selected.cy = 0.5, 0.5
        self._layer_to_ui()

    def _fill(self):
        l = self.selected
        fw, fh = l.last_size
        l.width = max(1.0, (H / W) * fw / fh)     # cover the whole screen
        l.cx, l.cy = 0.5, 0.5
        self._layer_to_ui()

    def _preset(self, n):
        c, k = self.studio.clip_layer, self.studio.cam_layer
        for l in (c, k):
            l.visible, l.opacity = True, 1.0
        if n == 1:
            k.cx, k.cy, k.width, k.feather = 0.5, 0.5, 1.0, 0
            c.cx, c.cy, c.width, c.feather = 0.70, 0.32, 0.55, 40
            self.studio.layers[:] = [k, c]
        elif n in (2, 3):
            c.cx, c.cy, c.width, c.feather = 0.5, 0.5, 1.0, 0
            k.width, k.feather = 0.30, 30
            k.cx = 0.83 if n == 2 else 0.17
            k.cy = 0.78
            self.studio.layers[:] = [c, k]
        else:
            c.cx, c.cy, c.width, c.feather = 0.25, 0.5, 0.5, 20
            k.cx, k.cy, k.width, k.feather = 0.75, 0.5, 0.5, 20
        self._layer_to_ui()

    def _p_xy(self, e):
        return e.x * W / self.pw, e.y * H / self.ph

    def _p_press(self, e):
        x, y = self._p_xy(e)
        layer = self.studio.layer_at(x, y)
        if layer is not None:
            self._select(layer)
        l = self.selected
        self._drag = (x - l.cx * W, y - l.cy * H)

    def _p_drag(self, e):
        if not self._drag:
            return
        x, y = self._p_xy(e)
        l = self.selected
        l.cx = (x - self._drag[0]) / W
        l.cy = (y - self._drag[1]) / H
        self._layer_to_ui()

    def _p_wheel(self, e):
        l = self.selected
        l.width = max(0.1, min(2.0, l.width * (1.06 if e.delta > 0 else 1 / 1.06)))
        self._layer_to_ui()

    def _pick_bg(self):
        b, g, r = self.studio.bg_color
        c = colorchooser.askcolor(color=f"#{r:02x}{g:02x}{b:02x}")
        if c and c[0]:
            r, g, b = (int(v) for v in c[0])
            self.studio.bg_color = (b, g, r)

    # ======================================================================
    # Clip controls
    # ======================================================================
    def open_clip(self, path=None):
        if path is None:
            path = filedialog.askopenfilename(
                title="Open movie clip",
                filetypes=[("Video files", "*.mp4 *.mkv *.mov *.avi *.webm *.m4v *.wmv *.flv *.ts"),
                           ("All files", "*.*")])
            if not path:
                return
        try:
            self.studio.clip.open(path)
        except Exception as e:
            messagebox.showerror("Open clip", f"Could not open this clip:\n{e}")
            return
        if self.src_mode.get() != "file":
            self.src_mode.set("file")
            self.studio.set_source("file")
        self.clip_name.configure(text=os.path.basename(path))
        self.seek.configure(to=max(1.0, self.studio.clip.duration()))
        if path not in self.playlist_paths:
            self.playlist_paths.append(path)
            self.playlist.insert("end", os.path.basename(path))

    def toggle_play(self):
        if self.studio.source_mode != "file":
            if self.studio.clip.state == "empty":
                return
            self.src_mode.set("file")
            self._apply_source()
        self.studio.clip.toggle()

    def stop_clip(self):
        self.studio.clip.stop()

    def _skip(self, s):
        c = self.studio.clip
        c.seek(c.position() + s)

    def _seek_release(self, e):
        self._seeking = False
        self.studio.clip.seek(self.seek_var.get())

    def _space(self, e):
        if isinstance(self.root.focus_get(), (tk.Entry, ttk.Entry, ttk.Combobox, ttk.Spinbox)):
            return
        self.toggle_play()
        return "break"

    def _add_clips(self):
        paths = filedialog.askopenfilenames(
            title="Add clips",
            filetypes=[("Video files", "*.mp4 *.mkv *.mov *.avi *.webm *.m4v *.wmv *.flv *.ts"),
                       ("All files", "*.*")])
        for p in paths:
            if p not in self.playlist_paths:
                self.playlist_paths.append(p)
                self.playlist.insert("end", os.path.basename(p))

    def _remove_clip(self):
        sel = self.playlist.curselection()
        if sel:
            i = sel[0]
            self.playlist.delete(i)
            del self.playlist_paths[i]

    def _play_from_list(self, e=None):
        sel = self.playlist.curselection()
        if sel:
            self.open_clip(self.playlist_paths[sel[0]])

    # ======================================================================
    # Devices
    # ======================================================================
    def _start_audio(self):
        mic = self.ins[self.mic_box.current()][0] if self.mic_box.current() >= 0 else None
        out = self.outs[self.out_box.current()][0] if self.out_box.current() >= 0 else None
        try:
            self.studio.audio.start(mic, out)
        except Exception as e:
            messagebox.showerror("Audio", f"Could not start audio devices:\n{e}\n\n"
                                          "Pick another microphone / headphones in the Audio tab.")

    def _start_camera(self, show_error=True):
        try:
            self.studio.camera.mirror = self.mirror.get()
            self.studio.camera.start(int(self.cam_index.get()))
        except Exception as e:
            if show_error:
                messagebox.showerror("Webcam", str(e))

    def _pick_dir(self):
        d = filedialog.askdirectory(initialdir=self.rec_dir.get())
        if d:
            self.rec_dir.set(d)

    # ======================================================================
    # Recording
    # ======================================================================
    @staticmethod
    def _kbps(var, default):
        try:
            return int(var.get())
        except ValueError:
            return default

    def start_record(self):
        if self.studio._active(self.studio.rec_out) or self._rec_finishing:
            return
        stamp = datetime.datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
        path = os.path.join(self.rec_dir.get(), f"OnVOXCast_{stamp}.mkv")
        try:
            self.studio.start_record(path, self._kbps(self.rec_bitrate, 8000))
        except Exception as e:
            messagebox.showerror("Record", f"Could not start recording:\n{e}")

    def pause_record(self):
        out = self.studio.rec_out
        if not self.studio._active(out):
            return
        if out.paused:
            self.studio.resume_record()
        else:
            self.studio.pause_record()

    def stop_record(self):
        out = self.studio.rec_out
        if not self.studio._active(out):
            return
        self.studio.stop_record()
        self._rec_finishing = True

        def finish():
            while out.proc and out.proc.poll() is None:
                time.sleep(0.1)
            final = None
            if out.record_path and os.path.exists(out.record_path):
                final = remux_to_mp4(self.studio.ffmpeg, out.record_path) or out.record_path
            self._rec_done = final or ""      # picked up by tick() on the main thread
        threading.Thread(target=finish, daemon=True).start()

    def _record_saved(self, path):
        self._rec_finishing = False
        if not path:
            self.saved_lbl.configure(text="Recording failed - nothing was saved.", foreground=RED)
            return
        if self.ask_save.get():
            ext = os.path.splitext(path)[1]
            target = filedialog.asksaveasfilename(
                title="Save recording as",
                initialdir=os.path.dirname(path), initialfile=os.path.basename(path),
                defaultextension=ext, filetypes=[("Video", "*" + ext), ("All files", "*.*")])
            if target and os.path.abspath(target) != os.path.abspath(path):
                try:
                    shutil.move(path, target)
                    path = target
                except Exception as e:
                    messagebox.showerror("Save", f"Could not move the file:\n{e}\n\nIt is still at:\n{path}")
        self.saved_lbl.configure(text=f"✔ Saved: {path}", foreground=GREEN)
        self.rec_lbl.configure(text="✔ Saved", fg=GREEN)
        self._last_saved = path

    def _open_folder(self):
        folder = self.rec_dir.get()
        os.makedirs(folder, exist_ok=True)
        try:
            os.startfile(folder)
        except Exception:
            messagebox.showinfo("Recordings", folder)

    # ======================================================================
    # Streaming
    # ======================================================================
    def start_stream(self):
        if self.studio._active(self.studio.stream_out):
            return
        key = self.key.get().strip()
        if not key:
            messagebox.showwarning("Go Live", "Paste your YouTube stream key first\n"
                                              "(Stream / Record settings tab).")
            return
        url = self.server.get().strip().rstrip("/") + "/" + key
        try:
            self.studio.start_stream(url, self._kbps(self.bitrate, 4500))
        except Exception as e:
            messagebox.showerror("Go Live", f"Could not start the stream:\n{e}")

    def stop_stream(self):
        out = self.studio.stream_out
        if self.studio._active(out):
            if messagebox.askyesno("End stream", "End the live stream now?"):
                self.studio.stop_stream()

    @staticmethod
    def _enable(btn, on):
        btn.state(["!disabled"] if on else ["disabled"])

    # ======================================================================
    # Main UI loop
    # ======================================================================
    def tick(self):
        s = self.studio
        # preview
        frame = s.latest
        pw, ph = self.pw, self.ph
        interp = cv2.INTER_AREA if pw < W else cv2.INTER_LINEAR
        small = cv2.resize(frame, (pw, ph), interpolation=interp)
        if self.outline_var.get() and self.selected.visible:
            x, y, w, h = self.selected.rect()
            sx, sy = pw / W, ph / H
            cv2.rectangle(small, (int(x * sx), int(y * sy)), (int((x + w) * sx), int((y + h) * sy)),
                          (0, 220, 255), 1)
        img = ImageTk.PhotoImage(Image.fromarray(cv2.cvtColor(small, cv2.COLOR_BGR2RGB)))
        self.preview.configure(image=img, width=pw, height=ph)
        self.preview.image = img

        # clip time / button
        c = s.clip
        if c.state != "empty":
            pos = min(c.position(), c.duration())
            self.time_lbl.configure(text=f"{fmt_time(pos)} / {fmt_time(c.duration())}")
            if not self._seeking:
                self.seek_var.set(pos)
        self.play_btn.configure(text="⏸ Pause" if c.state == "playing" else "▶ Play")

        # mic meter + ducking
        a = s.audio
        lvl, thr = a.level_db, a.threshold_db
        mw = 300
        x = int(max(0, min(1, (lvl + 70) / 70)) * mw)
        tx = int(max(0, min(1, (thr + 70) / 70)) * mw)
        self.meter.delete("all")
        self.meter.create_rectangle(0, 0, x, 20, fill=CYAN if lvl > thr else "#3a4a7a", width=0)
        self.meter.create_line(tx, 0, tx, 20, fill=RED, width=2)
        if a.ducked and a.auto_duck:
            self.duck_lbl.configure(text=f"🎤 TALKING - movie {a.gain * 100:.0f}%", fg=RED)
        else:
            self.duck_lbl.configure(text=f"🎧 movie {a.gain * 100:.0f}%", fg=GREEN)

        self.perf_lbl.configure(text=f"Scene render {s.render_ms:.0f} ms  •  1280×720 @ 30 fps")

        # source status
        if s.source_mode == "file":
            self.src_status.configure(text="Using the built-in player.", foreground=MUTED)
        else:
            snd = s.desktop_audio.status if self.cap_sound.get() else "off"
            tip = ("\nTip: if you capture the screen this app is on, you'll see a mirror effect - "
                   "pick a window or your other screen." if s.source_mode == "screen" else "")
            self.src_status.configure(text=f"{s.screen.status}\nPC sound: {snd}{tip}", foreground=GREEN)

        # recording status
        rec = s.rec_out
        rec_on = s._active(rec)
        if self._rec_done is not None:
            done, self._rec_done = self._rec_done, None
            self._record_saved(done)
        if rec_on:
            if rec.paused:
                self.rec_lbl.configure(text=f"⏸ PAUSED {fmt_time(rec.elapsed())}", fg=AMBER)
            elif rec.ready:
                self.rec_lbl.configure(text=f"⏺ REC {fmt_time(rec.elapsed())}", fg=RED)
            else:
                self.rec_lbl.configure(text="Starting…", fg=AMBER)
            self.pause_btn.configure(text="▶ Resume" if rec.paused else "⏸ Pause")
        elif self._rec_finishing:
            self.rec_lbl.configure(text="Saving…", fg=AMBER)
        self._enable(self.rec_btn, not rec_on and not self._rec_finishing)
        self._enable(self.pause_btn, rec_on)
        self._enable(self.rstop_btn, rec_on)
        if not rec_on:
            self.pause_btn.configure(text="⏸ Pause")

        # streaming status
        st_out = s.stream_out
        live_on = s._active(st_out)
        if live_on:
            if st_out.ready:
                self.stream_lbl.configure(text=f"● LIVE {fmt_time(st_out.elapsed())}", fg=RED)
            else:
                self.stream_lbl.configure(text="Connecting…", fg=AMBER)
        else:
            self.stream_lbl.configure(text="Offline", fg=MUTED)
        self._enable(self.live_btn, not live_on)
        self._enable(self.end_btn, live_on)

        # top bar
        parts = []
        if live_on:
            parts.append("LIVE")
        if rec_on:
            parts.append("REC (paused)" if rec.paused else "REC")
        if parts:
            self.live_lbl.configure(text="● " + " + ".join(parts), fg=RED)
        else:
            self.live_lbl.configure(text="● OFFLINE", fg=MUTED)

        # errors (shown once)
        for o, name in ((rec, "Recording"), (st_out, "Live stream")):
            if o is not None and not o.running and o.error and id(o) not in self._errors_shown:
                self._errors_shown.add(id(o))
                if o is rec:
                    self._rec_finishing = False
                messagebox.showerror(name, f"The {name.lower()} stopped:\n\n" + o.error[-800:])

        self.root.after(40, self.tick)

    # ======================================================================
    # Settings
    # ======================================================================
    def _load_settings(self):
        try:
            with open(SETTINGS_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return {}

    def _apply_settings(self):
        st = self.settings
        s = self.studio
        if "clip_layer" in st:
            s.clip_layer.from_dict(st["clip_layer"])
        if "cam_layer" in st:
            s.cam_layer.from_dict(st["cam_layer"])
        if st.get("clip_on_top", True):
            s.layers[:] = [s.cam_layer, s.clip_layer]
        else:
            s.layers[:] = [s.clip_layer, s.cam_layer]
        if "bg_color" in st:
            s.bg_color = tuple(st["bg_color"])

        for var, key in [(self.threshold, "threshold"), (self.duck_pct, "duck_pct"),
                         (self.hold, "hold"), (self.clip_vol, "clip_vol"), (self.mic_vol, "mic_vol"),
                         (self.mon_vol, "mon_vol"), (self.duck_on, "duck_on"),
                         (self.cam_index, "cam_index"), (self.mirror, "mirror"),
                         (self.server, "server"), (self.key, "key"), (self.bitrate, "bitrate"),
                         (self.rec_dir, "rec_dir"), (self.rec_bitrate, "rec_bitrate"),
                         (self.ask_save, "ask_save")]:
            if key in st:
                try:
                    var.set(st[key])
                except Exception:
                    pass
        self._push_audio()

        def pick(box, items, name, default_idx):
            names = [n for _, n in items]
            if name in names:
                box.current(names.index(name))
            elif items:
                ids = [i for i, _ in items]
                box.current(ids.index(default_idx) if default_idx in ids else 0)
        try:
            import sounddevice as sd
            din, dout = sd.default.device
        except Exception:
            din = dout = None
        pick(self.mic_box, self.ins, st.get("mic"), din)
        pick(self.out_box, self.outs, st.get("out"), dout)

        self.cap_sound.set(st.get("cap_sound", True))
        names = list(self.snd_box["values"])
        if st.get("src_sound") in names:
            self.snd_box.current(names.index(st["src_sound"]))
        if isinstance(st.get("src_screen"), int) and 0 <= st["src_screen"] < len(self.mon_list):
            self.mon_box.current(st["src_screen"])
        wins = list(self.win_box["values"])
        mode = st.get("src_mode", "file")
        if mode == "window" and st.get("src_window") in wins:
            self.win_box.current(wins.index(st["src_window"]))
            self.src_mode.set("window")
            self._apply_source()
        elif mode == "screen" and self.mon_list:
            self.src_mode.set("screen")
            self._apply_source()

        for p in st.get("playlist", []):
            if os.path.exists(p):
                self.playlist_paths.append(p)
                self.playlist.insert("end", os.path.basename(p))
        self._select(s.clip_layer)
        if isinstance(st.get("divider"), int):
            self.root.after(400, lambda: self._place_divider(st["divider"]))

    def _divider_pos(self):
        try:
            return int(self.paned.sash_coord(0)[0])
        except Exception:
            return None

    def _place_divider(self, x):
        try:
            self.paned.sash_place(0, int(x), 1)
        except Exception:
            pass

    def _save_settings(self):
        s = self.studio
        st = {
            "clip_layer": s.clip_layer.to_dict(),
            "cam_layer": s.cam_layer.to_dict(),
            "clip_on_top": s.layers[-1] is s.clip_layer,
            "bg_color": list(s.bg_color),
            "threshold": self.threshold.get(), "duck_pct": self.duck_pct.get(),
            "hold": self.hold.get(), "clip_vol": self.clip_vol.get(),
            "mic_vol": self.mic_vol.get(), "mon_vol": self.mon_vol.get(),
            "duck_on": self.duck_on.get(), "cam_index": int(self.cam_index.get()),
            "mirror": self.mirror.get(), "server": self.server.get(), "key": self.key.get(),
            "bitrate": self.bitrate.get(), "rec_dir": self.rec_dir.get(),
            "rec_bitrate": self.rec_bitrate.get(), "ask_save": self.ask_save.get(),
            "mic": self.mic_box.get(), "out": self.out_box.get(),
            "playlist": self.playlist_paths,
            "divider": self._divider_pos(),
            "src_mode": self.src_mode.get(), "src_window": self.win_box.get(),
            "src_screen": self.mon_box.current(), "src_sound": self.snd_box.get(),
            "cap_sound": self.cap_sound.get(),
        }
        try:
            with open(SETTINGS_FILE, "w", encoding="utf-8") as f:
                json.dump(st, f, indent=2)
        except Exception:
            pass

    def on_close(self):
        s = self.studio
        rec_on, live_on = s._active(s.rec_out), s._active(s.stream_out)
        if rec_on or live_on:
            what = " and ".join(x for x, y in (("recording", rec_on), ("live", live_on)) if y)
            if not messagebox.askyesno(APP_NAME, f"You are {what}. Stop and quit?\n"
                                                      "(The recording will be saved.)"):
                return
        s.stop_stream()
        rec = s.stop_record()
        if rec_on and rec is not None:
            self.root.title(f"{APP_NAME} - saving recording…")
            deadline = time.time() + 15
            while rec.proc and rec.proc.poll() is None and time.time() < deadline:
                self.root.update()
                time.sleep(0.1)
            if rec.record_path and os.path.exists(rec.record_path):
                remux_to_mp4(s.ffmpeg, rec.record_path)
        self._save_settings()
        s.shutdown()
        self.root.destroy()


def show_splash(root):
    """Small OnVOX splash screen while the studio starts."""
    sp = tk.Toplevel(root)
    sp.overrideredirect(True)
    sp.configure(bg=BG)
    try:
        img = load_logo("onvox_cast_banner.png", width=560)
        tk.Label(sp, image=img, bg=BG, bd=0).pack(padx=2, pady=(2, 0))
    except Exception:
        tk.Label(sp, text=APP_NAME, bg=BG, fg=CYAN, font=(FONT, 28, "bold")).pack(padx=40, pady=30)
    tk.Label(sp, text=f"Starting studio…   v{APP_VERSION}   •   by {COMPANY}",
             bg=BG, fg=MUTED, font=(FONT, 9)).pack(pady=(0, 10))
    sp.update_idletasks()
    w, h = sp.winfo_reqwidth(), sp.winfo_reqheight()
    sp.geometry(f"+{(sp.winfo_screenwidth() - w) // 2}+{(sp.winfo_screenheight() - h) // 2}")
    sp.attributes("-topmost", True)
    sp.update()
    return sp


if __name__ == "__main__":
    try:
        import ctypes
        ctypes.windll.shcore.SetProcessDpiAwareness(1)   # sharp text on Windows
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("OnVOXTechnologies.OnVOXCast")
    except Exception:
        pass
    root = tk.Tk()
    root.withdraw()
    set_window_icon(root)
    t0 = time.time()
    splash = show_splash(root)
    App(root)
    root.update_idletasks()
    wait = max(0, int((1.6 - (time.time() - t0)) * 1000))

    def _go():
        splash.destroy()
        root.deiconify()
        try:
            root.state("zoomed")
        except Exception:
            pass
    root.after(wait, _go)
    root.mainloop()
