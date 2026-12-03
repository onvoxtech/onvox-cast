"""OnVOX Cast look & feel: dark navy + neon cyan / blue / purple (from the OnVOX logo)."""

import os
import sys
import tkinter as tk
from tkinter import ttk

APP_NAME = "OnVOX Cast"
APP_VERSION = "1.0.0"
COMPANY = "OnVOX Technologies"

# ---- colours taken from the logo ----
BG = "#020a1e"        # logo background (deep navy)
PANEL = "#0a1430"     # cards / tabs
PANEL2 = "#111d42"    # inputs
BORDER = "#1f2f66"
FG = "#e9f3ff"        # main text
MUTED = "#8494c4"     # secondary text
CYAN = "#14e0ff"      # neon cyan
BLUE = "#2f6bff"      # electric blue
PURPLE = "#9a4dff"    # violet
PINK = "#d65cff"      # magenta edge of the ring
RED = "#ff3b5c"       # record dot
GREEN = "#2ee6a0"
AMBER = "#ffb52e"

FONT = "Segoe UI"


def resource_path(*parts):
    """Works both from source and inside the packaged .exe (PyInstaller)."""
    base = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(base, *parts)


def data_dir():
    """Where settings are kept (writable even when installed in Program Files)."""
    root = os.environ.get("APPDATA") or os.path.join(os.path.expanduser("~"), ".config")
    d = os.path.join(root, APP_NAME)
    os.makedirs(d, exist_ok=True)
    return d


def apply_theme(root):
    root.configure(bg=BG)
    # classic tk widgets (Label, Listbox, Canvas…)
    root.option_add("*Background", BG)
    root.option_add("*Foreground", FG)
    root.option_add("*Font", (FONT, 10))
    root.option_add("*Listbox.background", PANEL2)
    root.option_add("*Listbox.foreground", FG)
    root.option_add("*Listbox.selectBackground", BLUE)
    root.option_add("*Listbox.selectForeground", "#ffffff")
    root.option_add("*Listbox.highlightThickness", 0)
    root.option_add("*Listbox.borderWidth", 0)
    root.option_add("*TCombobox*Listbox.background", PANEL2)
    root.option_add("*TCombobox*Listbox.foreground", FG)
    root.option_add("*TCombobox*Listbox.selectBackground", BLUE)
    root.option_add("*TCombobox*Listbox.selectForeground", "#ffffff")

    s = ttk.Style(root)
    s.theme_use("clam")
    s.configure(".", background=BG, foreground=FG, fieldbackground=PANEL2,
                bordercolor=BORDER, lightcolor=PANEL, darkcolor=PANEL,
                troughcolor=PANEL2, focuscolor=CYAN, selectbackground=BLUE,
                selectforeground="#ffffff", insertcolor=CYAN, font=(FONT, 10))
    s.map(".", foreground=[("disabled", "#4a5884")])

    s.configure("TFrame", background=BG)
    s.configure("Card.TFrame", background=PANEL)
    s.configure("TLabel", background=BG, foreground=FG)
    s.configure("Muted.TLabel", background=BG, foreground=MUTED)
    s.configure("Title.TLabel", background=BG, foreground=CYAN, font=(FONT, 11, "bold"))
    s.configure("Card.TLabel", background=PANEL, foreground=FG)
    s.configure("TLabelframe", background=BG, bordercolor=BORDER, relief="solid", borderwidth=1)
    s.configure("TLabelframe.Label", background=BG, foreground=CYAN, font=(FONT, 10, "bold"))
    s.configure("TSeparator", background=BORDER)

    # buttons
    s.configure("TButton", background=PANEL2, foreground=FG, bordercolor=BORDER,
                lightcolor=PANEL2, darkcolor=PANEL2, padding=(10, 5), relief="flat")
    s.map("TButton",
          background=[("disabled", PANEL), ("pressed", BLUE), ("active", "#1a2a5c")],
          bordercolor=[("active", CYAN)])
    for name, col, hover in (("Accent", BLUE, "#4a80ff"), ("Rec", "#c8183a", RED),
                             ("Live", "#6a2ae6", PURPLE)):
        s.configure(f"{name}.TButton", background=col, foreground="#ffffff",
                    bordercolor=col, lightcolor=col, darkcolor=col,
                    font=(FONT, 10, "bold"), padding=(12, 6))
        s.map(f"{name}.TButton",
              background=[("disabled", PANEL), ("pressed", hover), ("active", hover)],
              foreground=[("disabled", "#4a5884")],
              bordercolor=[("active", CYAN)])

    # check / radio
    for w in ("TCheckbutton", "TRadiobutton"):
        s.configure(w, background=BG, foreground=FG, indicatorbackground=PANEL2,
                    indicatorforeground=CYAN, indicatorcolor=PANEL2, padding=2)
        s.map(w, background=[("active", BG)], foreground=[("active", CYAN)],
              indicatorcolor=[("selected", CYAN), ("pressed", BLUE)],
              indicatorbackground=[("selected", CYAN)])

    # inputs
    for w in ("TEntry", "TCombobox", "TSpinbox"):
        s.configure(w, fieldbackground=PANEL2, foreground=FG, background=PANEL2,
                    bordercolor=BORDER, lightcolor=PANEL2, darkcolor=PANEL2,
                    arrowcolor=CYAN, insertcolor=CYAN, padding=4)
        s.map(w, bordercolor=[("focus", CYAN)], lightcolor=[("focus", CYAN)],
              fieldbackground=[("readonly", PANEL2)], foreground=[("readonly", FG)],
              selectbackground=[("readonly", PANEL2)], selectforeground=[("readonly", FG)])

    # sliders
    s.configure("Horizontal.TScale", background=CYAN, troughcolor=PANEL2,
                bordercolor=BORDER, lightcolor=CYAN, darkcolor=BLUE, gripcount=0)
    s.map("Horizontal.TScale", background=[("active", "#7ff0ff")])

    # tabs
    s.configure("TNotebook", background=BG, bordercolor=BORDER, tabmargins=(2, 4, 2, 0))
    s.configure("TNotebook.Tab", background=PANEL, foreground=MUTED, bordercolor=BORDER,
                lightcolor=PANEL, padding=(12, 6), font=(FONT, 10, "bold"))
    s.map("TNotebook.Tab",
          background=[("selected", PANEL2), ("active", "#16245a")],
          foreground=[("selected", CYAN), ("active", FG)],
          lightcolor=[("selected", CYAN)])
    s.configure("TScrollbar", background=PANEL2, troughcolor=BG, arrowcolor=CYAN, bordercolor=BG)
    return s


_img_cache = []


def load_logo(name, height=None, width=None):
    """Load an image from assets/ as a Tk PhotoImage, scaled to the given height or width."""
    from PIL import Image, ImageTk
    im = Image.open(resource_path("assets", name))
    if height:
        im = im.resize((max(1, int(im.width * height / im.height)), height), Image.LANCZOS)
    elif width:
        im = im.resize((width, max(1, int(im.height * width / im.width))), Image.LANCZOS)
    ph = ImageTk.PhotoImage(im)
    _img_cache.append(ph)        # keep a reference so Tk doesn't drop it
    return ph


def set_window_icon(win):
    try:
        if sys.platform == "win32":
            win.iconbitmap(default=resource_path("assets", "icon.ico"))
        else:
            win.iconphoto(True, load_logo("icon_256.png", height=64))
    except Exception:
        pass
