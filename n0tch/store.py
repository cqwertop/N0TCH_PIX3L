"""Settings and saved data for N0TCH_PIX3L.

Everything lives in %APPDATA%\\N0TCH_PIX3L as small JSON files, written atomically (temp file + rename)
so a crash can never leave a half-written file. A file that can't be read is kept as *.corrupt.json.
"""

import copy
import json
import logging
import os
import tempfile
from pathlib import Path

from PySide6.QtCore import QObject, Signal

APP_NAME = "N0TCH_PIX3L"
DATA_DIR = Path(os.environ.get("APPDATA", str(Path.home()))) / APP_NAME
DATA_DIR.mkdir(parents=True, exist_ok=True)
log = logging.getLogger("n0tch.store")


def load(name: str, default):
    path = DATA_DIR / f"{name}.json"
    try:
        return json.loads(path.read_text("utf-8"))
    except FileNotFoundError:
        return copy.deepcopy(default)
    except Exception as exc:
        log.warning("Couldn't read %s (%r); starting fresh and keeping the old file.", path.name, exc)
        try:
            path.replace(path.with_suffix(".corrupt.json"))
        except OSError:
            pass
        return copy.deepcopy(default)


def save(name: str, data) -> None:
    path = DATA_DIR / f"{name}.json"
    fd, tmp = tempfile.mkstemp(dir=DATA_DIR, prefix=f".{name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
        for attempt in range(8):
            try:
                os.replace(tmp, path)
                return
            except PermissionError:
                # another program (antivirus, backup, a second copy) has the file open for a moment
                import time

                time.sleep(0.05 * (attempt + 1))
        log.warning("Couldn't save %s (file in use); will try again next time.", path.name)
        os.unlink(tmp)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


DEFAULTS = {
    "accent": "#4F8BFF",
    "collapsed_width": 200,
    "collapsed_height": 34,
    "expanded_width": 880,
    "expanded_height": 390,
    "open_delay_ms": 140,
    "close_delay_ms": 500,
    "hotkey": "ctrl+alt+n",
    "weather_city": "",
    "fahrenheit": True,
    "autostart": False,
    "hide_in_fullscreen": True,
    "sounds": True,
    "visualizer": True,
    "jarvis_path": "",
    "jarvis_speak_replies": True,
    "jarvis_auto_connect": False,
    "pinned_apps": ["File Explorer", "Notepad", "Calculator", "Settings", "Task Manager", "Terminal"],
    "screen": 0,
    "shape": "island",
    "island_gap": 8,
    "island_autohide": True,
    "reveal_zone": 520,
    "reveal_from_bottom": True,
    "dock_follow_island": True,
    "dock_enabled": True,
    "dock_hide_taskbar": True,
    "dock_reserve_space": True,
    "dock_autohide": False,
    "dock_icon_size": 36,
    "dock_magnify": 1.7,
    "dock_pins": [],
    "wallpaper_enabled": False,
    "wallpaper_path": "",
    "wallpaper_library": [],
    "wallpaper_fit": "fill",
    "wallpaper_muted": True,
    "wallpaper_volume": 30,
    "wallpaper_speed": 1.0,
    "wallpaper_pause_fullscreen": True,
    "wallpaper_pause_battery": True,
    "wallpaper_all_screens": True,
}


class Config(QObject):
    """User settings with defaults. Emits changed(key) whenever a value is set."""

    changed = Signal(str)

    def __init__(self):
        super().__init__()
        saved = load("settings", {})
        self._data = copy.deepcopy(DEFAULTS)
        self._data.update({k: v for k, v in saved.items() if k in DEFAULTS})

    def __getitem__(self, key):
        return self._data[key]

    def get(self, key, default=None):
        return self._data.get(key, default)

    def set(self, key, value):
        if self._data.get(key) == value:
            return
        self._data[key] = value
        save("settings", self._data)
        self.changed.emit(key)
