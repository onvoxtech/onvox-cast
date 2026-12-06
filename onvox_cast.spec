# -*- mode: python ; coding: utf-8 -*-
# PyInstaller recipe for OnVOX Cast  (used by build.bat)

from PyInstaller.utils.hooks import collect_all

datas = [("assets", "assets")]
binaries = []
hiddenimports = ["imageio_ffmpeg", "pyaudiowpatch", "mss", "sounddevice", "PIL._tkinter_finder",
                 "scipy.signal", "scipy._lib.messagestream"]

# ffmpeg.exe, PortAudio and the PC-sound driver live inside these packages
for pkg in ("imageio_ffmpeg", "pyaudiowpatch", "_sounddevice_data", "mss"):
    try:
        d, b, h = collect_all(pkg)
        datas += d
        binaries += b
        hiddenimports += h
    except Exception:
        pass

a = Analysis(
    ["app.py"],
    pathex=[],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    excludes=["matplotlib", "pandas", "PyQt5", "PyQt6", "PySide2", "PySide6",
              "IPython", "notebook", "pytest"],
    noarchive=False,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="OnVOX Cast",
    icon="assets/icon.ico",
    version="version_info.txt",
    console=False,          # no black console window
    upx=False,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    name="OnVOX Cast",
    upx=False,
)
