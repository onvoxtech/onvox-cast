"""
OnVOX Cast updater (OnVOX Technologies).

Checks the latest GitHub release of onvoxtech/onvox-cast, compares it with the
running version, downloads the new Setup.exe and runs it.
"""

import os
import re
import sys
import json
import tempfile
import subprocess
import urllib.request

GITHUB_REPO = "onvoxtech/onvox-cast"
API_URL = f"https://api.github.com/repos/{GITHUB_REPO}/releases/latest"
RELEASES_PAGE = f"https://github.com/{GITHUB_REPO}/releases/latest"
UA = {"User-Agent": "OnVOX-Cast-Updater", "Accept": "application/vnd.github+json"}


def parse_version(v):
    """'v1.4.0' / '1.4' / 'OnVOX Cast 1.4.0' -> (1, 4, 0)"""
    m = re.search(r"(\d+)(?:\.(\d+))?(?:\.(\d+))?", v or "")
    if not m:
        return (0, 0, 0)
    return tuple(int(x or 0) for x in m.groups())


def is_newer(latest, current):
    return parse_version(latest) > parse_version(current)


def check_latest(api_url=None, timeout=8):
    """Returns a dict about the newest release, or raises on network problems."""
    req = urllib.request.Request(api_url or API_URL, headers=UA)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        data = json.loads(r.read().decode("utf-8", "replace"))
    assets = [a for a in data.get("assets", []) if a.get("name", "").lower().endswith(".exe")]
    # prefer the installer
    assets.sort(key=lambda a: ("setup" not in a["name"].lower(), a["name"]))
    asset = assets[0] if assets else None
    tag = data.get("tag_name") or data.get("name") or ""
    return {
        "version": ".".join(map(str, parse_version(tag))),
        "tag": tag,
        "title": data.get("name") or tag,
        "notes": (data.get("body") or "").strip(),
        "page": data.get("html_url") or RELEASES_PAGE,
        "url": asset["browser_download_url"] if asset else None,
        "size": asset.get("size", 0) if asset else 0,
        "file": asset["name"] if asset else None,
    }


def download(url, progress=None, cancel=None, dest_dir=None, timeout=20):
    """Downloads the installer to the temp folder. progress(done_bytes, total_bytes)."""
    dest_dir = dest_dir or tempfile.gettempdir()
    name = os.path.basename(url.split("?")[0]) or "OnVOX_Cast_Setup.exe"
    path = os.path.join(dest_dir, "OnVOXCast_update_" + name)
    req = urllib.request.Request(url, headers={"User-Agent": UA["User-Agent"]})
    try:
        return _download(req, path, progress, cancel, timeout)
    except Exception:
        try:
            os.remove(path + ".part")       # don't leave half-downloaded files behind
        except OSError:
            pass
        raise


def _download(req, path, progress, cancel, timeout):
    with urllib.request.urlopen(req, timeout=timeout) as r, open(path + ".part", "wb") as f:
        total = int(r.headers.get("Content-Length") or 0)
        done = 0
        while True:
            if cancel and cancel():
                raise RuntimeError("Download cancelled.")
            chunk = r.read(256 * 1024)
            if not chunk:
                break
            f.write(chunk)
            done += len(chunk)
            if progress:
                progress(done, total)
    if total and done < total:
        raise RuntimeError("The download was incomplete - please try again.")
    if os.path.exists(path):
        os.remove(path)
    os.replace(path + ".part", path)
    return path


def run_installer(path):
    """Starts the new installer. It shows its progress, replaces the program and
    starts OnVOX Cast again when it's done. The app must close right after this."""
    flags = 0x00000008 | 0x00000200 if sys.platform == "win32" else 0   # DETACHED | NEW_GROUP
    subprocess.Popen([path, "/SILENT", "/SP-", "/SUPPRESSMSGBOXES", "/CLOSEAPPLICATIONS", "/NORESTART"],
                     close_fds=True, creationflags=flags)


def can_self_update():
    """Only the installed .exe can update itself (not when running from the .py files)."""
    return bool(getattr(sys, "frozen", False)) and sys.platform == "win32"
