"""Everything N0TCH_PIX3L watches or controls. Services that block run on their own threads and report back
through Qt signals, which Qt delivers on the UI thread."""

import ast
import asyncio
import ctypes
import datetime as dt
import difflib
import html
import http.server
import json
import logging
import math
import operator
import os
import secrets
import socket
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
import uuid
from ctypes import wintypes
from pathlib import Path

import psutil
from PySide6.QtCore import QObject, QTimer, Signal

from . import store

log = logging.getLogger("n0tch.services")
user32 = ctypes.windll.user32
kernel32 = ctypes.windll.kernel32


# =========================================================================== media (any app: Spotify, Chrome...)

class MediaService(QObject):
    """Now-playing info from Windows' media controls (the same source as the volume flyout)."""

    updated = Signal(dict)

    def __init__(self):
        super().__init__()
        self._loop = asyncio.new_event_loop()
        self._session = None
        self._last_key = None
        self._art = b""
        self.state: dict = {"active": False}
        threading.Thread(target=self._run, daemon=True, name="media").start()

    def _run(self):
        asyncio.set_event_loop(self._loop)
        self._loop.run_until_complete(self._poll())

    async def _poll(self):
        try:
            from winrt.windows.media.control import GlobalSystemMediaTransportControlsSessionManager as Manager
            manager = await Manager.request_async()
        except Exception as exc:
            log.warning("Media controls unavailable: %r", exc)
            return
        while True:
            try:
                await self._tick(manager)
            except Exception as exc:
                log.debug("media poll: %r", exc)
            await asyncio.sleep(1)

    async def _tick(self, manager):
        session = manager.get_current_session()
        self._session = session
        if session is None:
            if self.state.get("active"):
                self.state = {"active": False}
                self.updated.emit(self.state)
            return
        props = await session.try_get_media_properties_async()
        key = (props.title, props.artist, session.source_app_user_model_id)
        if key != self._last_key:
            self._last_key = key
            self._art = await self._read_thumbnail(props)
        playing = session.get_playback_info().playback_status == 4  # 4 = Playing
        timeline = session.get_timeline_properties()
        position = timeline.position.total_seconds()
        duration = timeline.end_time.total_seconds()
        try:
            if playing and timeline.last_updated_time.year > 2000:
                position += (dt.datetime.now(dt.timezone.utc) - timeline.last_updated_time).total_seconds()
        except Exception:
            pass
        self.state = {
            "active": bool(props.title),
            "title": props.title or "",
            "artist": props.artist or props.album_artist or "",
            "album": props.album_title or "",
            "playing": playing,
            "position": max(0.0, min(position, duration)) if duration else 0.0,
            "duration": duration,
            "app": _pretty_app(session.source_app_user_model_id),
            "art": self._art,
        }
        self.updated.emit(self.state)

    @staticmethod
    async def _read_thumbnail(props) -> bytes:
        if not props.thumbnail:
            return b""
        try:
            from winrt.windows.storage.streams import Buffer, InputStreamOptions

            stream = await props.thumbnail.open_read_async()
            buf = Buffer(stream.size)
            await stream.read_async(buf, buf.capacity, InputStreamOptions.READ_AHEAD)
            return bytes(buf)
        except Exception as exc:
            log.debug("thumbnail: %r", exc)
            return b""

    def command(self, action: str):
        session = self._session
        if session is None:
            _media_key(action)
            return
        method = {"play_pause": "try_toggle_play_pause_async", "next": "try_skip_next_async",
                  "prev": "try_skip_previous_async"}[action]

        async def go():
            try:
                await getattr(session, method)()
            except Exception as exc:
                log.debug("media command: %r", exc)
                _media_key(action)

        asyncio.run_coroutine_threadsafe(go(), self._loop)


def _pretty_app(app_id: str) -> str:
    name = (app_id or "").split("!")[-1].removesuffix(".exe")
    name = name.split(".")[-1] if "." in name else name
    return {"SpotifyMusic": "Spotify", "chrome": "Chrome", "msedge": "Edge", "firefox": "Firefox",
            "ZuneMusic": "Media Player", "App": "Media"}.get(name, name or "Media")


def _media_key(action: str):
    vk = {"play_pause": 0xB3, "next": 0xB0, "prev": 0xB1}[action]
    user32.keybd_event(vk, 0, 0, 0)
    user32.keybd_event(vk, 0, 2, 0)


# =========================================================================== audio

class AudioService(QObject):
    """Master volume, mute, and the output peak level (drives the visualizer). Lives on the UI thread."""

    volume_changed = Signal(int, bool)  # percent, muted

    def __init__(self):
        super().__init__()
        self._vol = None
        self._meter = None
        self._last = None
        self.ignore_until = 0.0
        self._connect()
        self._timer = QTimer(self, interval=250, timeout=self._check)
        self._timer.start()

    def _connect(self):
        try:
            from ctypes import POINTER, cast

            from comtypes import CLSCTX_ALL
            from pycaw.pycaw import AudioUtilities, IAudioMeterInformation

            dev = AudioUtilities.GetSpeakers()
            self._vol = dev.EndpointVolume
            meter = dev._dev.Activate(IAudioMeterInformation._iid_, CLSCTX_ALL, None)
            self._meter = cast(meter, POINTER(IAudioMeterInformation))
        except Exception as exc:
            log.warning("Audio control unavailable: %r", exc)
            self._vol = self._meter = None

    def _check(self):
        cur = self.get()
        if cur is None:
            return
        if self._last is not None and cur != self._last and time.monotonic() > self.ignore_until:
            self.volume_changed.emit(*cur)
        self._last = cur

    def get(self):
        if not self._vol:
            return None
        try:
            return round(self._vol.GetMasterVolumeLevelScalar() * 100), bool(self._vol.GetMute())
        except Exception:
            self._connect()  # the default output device changed (headphones plugged in...)
            return None

    def set_volume(self, percent: int):
        if self._vol:
            self.ignore_until = time.monotonic() + 0.6
            self._vol.SetMasterVolumeLevelScalar(max(0, min(100, percent)) / 100, None)
            if percent > 0:
                self._vol.SetMute(0, None)

    def toggle_mute(self):
        if self._vol:
            self._vol.SetMute(0 if self._vol.GetMute() else 1, None)

    def peak(self) -> float:
        try:
            return float(self._meter.GetPeakValue()) if self._meter else 0.0
        except Exception:
            return 0.0


class BrightnessService(QObject):
    """Laptop screen brightness (does nothing on most desktop monitors). Calls are slow, so they're threaded."""

    level = Signal(int)

    def refresh(self):
        threading.Thread(target=self._get, daemon=True).start()

    def _get(self):
        try:
            import screen_brightness_control as sbc

            self.level.emit(int(sbc.get_brightness(display=0)[0]))
        except Exception:
            self.level.emit(-1)

    def set(self, value: int):
        def go():
            try:
                import screen_brightness_control as sbc

                sbc.set_brightness(value, display=0)
            except Exception as exc:
                log.debug("brightness: %r", exc)

        threading.Thread(target=go, daemon=True).start()


# =========================================================================== system stats

class SystemService(QObject):
    updated = Signal(dict)

    def __init__(self):
        super().__init__()
        self.state: dict = {}
        threading.Thread(target=self._run, daemon=True, name="system").start()

    def _run(self):
        psutil.cpu_percent(None)
        net = psutil.net_io_counters()
        t_prev = time.monotonic()
        tick = 0
        procs: list = []
        while True:
            time.sleep(1)
            try:
                now = time.monotonic()
                new = psutil.net_io_counters()
                span = max(now - t_prev, 0.001)
                down = (new.bytes_recv - net.bytes_recv) / span
                up = (new.bytes_sent - net.bytes_sent) / span
                net, t_prev = new, now
                mem = psutil.virtual_memory()
                disk = psutil.disk_usage(os.environ.get("SystemDrive", "C:") + "\\")
                bat = psutil.sensors_battery()
                if tick % 3 == 0:
                    procs = _top_processes()
                tick += 1
                self.state = {
                    "cpu": psutil.cpu_percent(None),
                    "per_cpu_count": psutil.cpu_count(),
                    "ram": mem.percent,
                    "ram_used": mem.used, "ram_total": mem.total,
                    "disk": disk.percent, "disk_free": disk.free,
                    "down": down, "up": up,
                    "battery": None if bat is None else {
                        "percent": round(bat.percent), "plugged": bool(bat.power_plugged),
                        "secs": bat.secsleft if bat.secsleft not in (psutil.POWER_TIME_UNLIMITED,
                                                                     psutil.POWER_TIME_UNKNOWN) else None},
                    "uptime": time.time() - psutil.boot_time(),
                    "procs": procs,
                }
                self.updated.emit(self.state)
            except Exception as exc:
                log.debug("system poll: %r", exc)


_proc_cache: dict = {}


def _top_processes(n: int = 5) -> list:
    rows = []
    for p in psutil.process_iter(["name", "memory_info"]):
        try:
            if p.pid not in _proc_cache:
                _proc_cache[p.pid] = p
                p.cpu_percent(None)
                continue
            cpu = _proc_cache[p.pid].cpu_percent(None) / max(psutil.cpu_count(), 1)
            rows.append((cpu, p.info["name"] or "?", p.info["memory_info"].rss if p.info["memory_info"] else 0))
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
    alive = {p.pid for p in psutil.process_iter()}
    for pid in list(_proc_cache):
        if pid not in alive:
            del _proc_cache[pid]
    rows = [r for r in rows if r[1] not in ("System Idle Process", "Idle")]
    rows.sort(reverse=True)
    return rows[:n]


def human_bytes(n: float) -> str:
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if abs(n) < 1024 or unit == "TB":
            return f"{n:.0f} {unit}" if unit in ("B", "KB") else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} TB"


# =========================================================================== weather (Open-Meteo, no key needed)

WEATHER_CODES = {
    0: ("Clear", "sun"), 1: ("Mostly clear", "sun"), 2: ("Partly cloudy", "cloud"), 3: ("Overcast", "cloud"),
    45: ("Fog", "fog"), 48: ("Fog", "fog"), 51: ("Drizzle", "rain"), 53: ("Drizzle", "rain"), 55: ("Drizzle", "rain"),
    61: ("Light rain", "rain"), 63: ("Rain", "rain"), 65: ("Heavy rain", "rain"), 66: ("Freezing rain", "rain"),
    67: ("Freezing rain", "rain"), 71: ("Light snow", "snow"), 73: ("Snow", "snow"), 75: ("Heavy snow", "snow"),
    77: ("Snow grains", "snow"), 80: ("Showers", "rain"), 81: ("Showers", "rain"), 82: ("Heavy showers", "rain"),
    85: ("Snow showers", "snow"), 86: ("Snow showers", "snow"), 95: ("Thunderstorm", "storm"),
    96: ("Thunderstorm", "storm"), 99: ("Thunderstorm", "storm"),
}


def _get_json(url: str, timeout: float = 10):
    req = urllib.request.Request(url, headers={"User-Agent": "N0TCH_PIX3L"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


class WeatherService(QObject):
    updated = Signal(dict)

    def __init__(self, config):
        super().__init__()
        self.config = config
        self.state: dict = {}
        self._timer = QTimer(self, interval=20 * 60 * 1000, timeout=self.refresh)
        self._timer.start()
        config.changed.connect(lambda k: self.refresh() if k in ("weather_city", "fahrenheit") else None)
        QTimer.singleShot(1500, self.refresh)

    def refresh(self):
        city = self.config["weather_city"].strip()
        if not city:
            self.state = {"error": "Set your city in Settings"}
            self.updated.emit(self.state)
            return
        threading.Thread(target=self._fetch, args=(city, self.config["fahrenheit"]), daemon=True).start()

    def _fetch(self, city: str, fahrenheit: bool):
        try:
            geo = _get_json("https://geocoding-api.open-meteo.com/v1/search?count=1&name=" + urllib.parse.quote(city))
            if not geo.get("results"):
                self.updated.emit({"error": f"City not found: {city}"})
                return
            place = geo["results"][0]
            unit = "&temperature_unit=fahrenheit&wind_speed_unit=mph" if fahrenheit else ""
            data = _get_json(
                f"https://api.open-meteo.com/v1/forecast?latitude={place['latitude']}&longitude={place['longitude']}"
                "&current=temperature_2m,apparent_temperature,weather_code,wind_speed_10m,relative_humidity_2m,is_day"
                "&daily=weather_code,temperature_2m_max,temperature_2m_min&forecast_days=4&timezone=auto" + unit)
            cur = data["current"]
            label, icon = WEATHER_CODES.get(cur["weather_code"], ("Weather", "cloud"))
            if icon == "sun" and not cur.get("is_day", 1):
                icon = "moon"
            days = []
            daily = data["daily"]
            for i, day in enumerate(daily["time"]):
                days.append({"day": dt.date.fromisoformat(day).strftime("%a"),
                             "icon": WEATHER_CODES.get(daily["weather_code"][i], ("", "cloud"))[1],
                             "hi": round(daily["temperature_2m_max"][i]), "lo": round(daily["temperature_2m_min"][i])})
            self.state = {
                "city": place["name"], "temp": round(cur["temperature_2m"]), "feels": round(cur["apparent_temperature"]),
                "label": label, "icon": icon, "wind": round(cur["wind_speed_10m"]),
                "humidity": cur["relative_humidity_2m"], "unit": "°F" if fahrenheit else "°C",
                "wind_unit": "mph" if fahrenheit else "km/h", "days": days,
            }
            self.updated.emit(self.state)
        except Exception as exc:
            log.info("weather: %r", exc)
            self.updated.emit({"error": "Weather unavailable (offline?)"})


# =========================================================================== clipboard history

# Password managers (Bitwarden, 1Password, KeePass...) put these formats on the clipboard to say "don't record this".
# Windows' own clipboard history honours them, so we do too.
_PRIVATE_FORMATS = ("ExcludeClipboardContentFromMonitorProcessing", "Clipboard Viewer Ignore")
_HISTORY_FLAGS = ("CanIncludeInClipboardHistory", "CanUploadToCloudClipboard")


def is_private_clip(mime) -> bool:
    for fmt in mime.formats():
        if any(name in fmt for name in _PRIVATE_FORMATS):
            return True
        if any(name in fmt for name in _HISTORY_FLAGS):
            data = bytes(mime.data(fmt))
            if len(data) >= 4 and int.from_bytes(data[:4], "little") == 0:
                return True
    return False


class ClipboardHistory(QObject):
    changed = Signal()
    MAX = 60

    def __init__(self, clipboard):
        super().__init__()
        self.cb = clipboard
        self.items: list[dict] = store.load("clipboard", [])
        self._skip = False
        clipboard.dataChanged.connect(self._on_change)

    def _on_change(self):
        if self._skip:
            self._skip = False
            return
        mime = self.cb.mimeData()
        if mime is None or is_private_clip(mime):
            return
        if mime.hasImage():
            img = self.cb.image()
            if not img.isNull():
                self._add({"kind": "image", "image": img, "text": f"Image {img.width()}x{img.height()}"})
            return
        if mime.hasUrls() and all(u.isLocalFile() for u in mime.urls()):
            files = [u.toLocalFile() for u in mime.urls()]
            self._add({"kind": "files", "text": "\n".join(files)})
            return
        text = mime.text()
        if text and text.strip():
            self._add({"kind": classify_text(text), "text": text[:20000]})

    def _add(self, item: dict):
        item["time"] = time.time()
        item["id"] = uuid.uuid4().hex
        item.setdefault("pinned", False)
        if item["kind"] != "image":
            self.items = [i for i in self.items if i.get("text") != item["text"] or i.get("pinned")]
        self.items.insert(0, item)
        pinned = [i for i in self.items if i.get("pinned")]
        rest = [i for i in self.items if not i.get("pinned")]
        images = [i for i in rest if i["kind"] == "image"][:8]
        rest = [i for i in rest if i["kind"] != "image" or i in images][: self.MAX]
        self.items = pinned + rest
        self.items.sort(key=lambda i: (not i.get("pinned"), -i["time"]))
        self._save()
        self.changed.emit()

    def copy(self, item: dict):
        self._skip = True
        if item["kind"] == "image":
            self.cb.setImage(item["image"])
        else:
            self.cb.setText(item["text"])

    def toggle_pin(self, item: dict):
        item["pinned"] = not item.get("pinned")
        self.items.sort(key=lambda i: (not i.get("pinned"), -i["time"]))
        self._save()
        self.changed.emit()

    def remove(self, item: dict):
        self.items = [i for i in self.items if i["id"] != item["id"]]
        self._save()
        self.changed.emit()

    def clear(self):
        self.items = [i for i in self.items if i.get("pinned")]
        self._save()
        self.changed.emit()

    def _save(self):
        store.save("clipboard", [{k: v for k, v in i.items() if k != "image"} for i in self.items if i["kind"] != "image"])


def classify_text(text: str) -> str:
    t = text.strip()
    if t.startswith(("http://", "https://", "www.")) and " " not in t:
        return "link"
    if len(t) in (4, 7, 9) and t.startswith("#") and all(c in "0123456789abcdefABCDEF" for c in t[1:]):
        return "color"
    if "@" in t and " " not in t and "." in t.split("@")[-1]:
        return "email"
    if any(tok in t for tok in ("def ", "function ", "=>", "{\n", "};", "import ", "#include", "</")):
        return "code"
    return "text"


# =========================================================================== timers, reminders, pomodoro, todos

class TaskService(QObject):
    """Countdown timers, reminders at a clock time, a pomodoro cycle and a to-do list. Ticks once a second."""

    fired = Signal(str, str)   # title, message
    changed = Signal()

    def __init__(self):
        super().__init__()
        data = store.load("tasks", {"timers": [], "todos": [], "pomodoro": None, "stats": {"pomodoros": 0}})
        self.timers: list[dict] = data.get("timers", [])
        self.todos: list[dict] = data.get("todos", [])
        self.pomodoro: dict | None = data.get("pomodoro")
        self.stats: dict = data.get("stats", {"pomodoros": 0})
        self.paused: dict = {}  # timer id -> seconds left
        self._timer = QTimer(self, interval=1000, timeout=self._tick)
        self._timer.start()
        QTimer.singleShot(0, self._tick)  # anything that came due while we were closed

    def save(self):
        store.save("tasks", {"timers": self.timers, "todos": self.todos, "pomodoro": self.pomodoro, "stats": self.stats})

    def add_timer(self, seconds: float, label: str = "Timer", kind: str = "timer"):
        self.timers.append({"id": uuid.uuid4().hex, "label": label, "end": time.time() + seconds,
                            "total": seconds, "kind": kind})
        self.save()
        self.changed.emit()

    def add_reminder_at(self, when: dt.datetime, label: str):
        self.timers.append({"id": uuid.uuid4().hex, "label": label, "end": when.timestamp(),
                            "total": max(when.timestamp() - time.time(), 1), "kind": "reminder"})
        self.save()
        self.changed.emit()

    def cancel(self, tid: str):
        self.timers = [t for t in self.timers if t["id"] != tid]
        self.paused.pop(tid, None)
        self.save()
        self.changed.emit()

    def toggle_pause(self, tid: str):
        for t in self.timers:
            if t["id"] == tid:
                if tid in self.paused:
                    t["end"] = time.time() + self.paused.pop(tid)
                else:
                    self.paused[tid] = max(t["end"] - time.time(), 0)
        self.changed.emit()

    def remaining(self, t: dict) -> float:
        return self.paused.get(t["id"], max(t["end"] - time.time(), 0))

    # pomodoro: 25 focus / 5 break, a 15 minute break after every 4th focus block
    def start_pomodoro(self, focus=25, short=5, long=15):
        self.stop_pomodoro()
        self.pomodoro = {"focus": focus, "short": short, "long": long, "round": 1, "phase": "focus"}
        self.add_timer(focus * 60, "Focus #1", "pomodoro")

    def stop_pomodoro(self):
        self.pomodoro = None
        self.timers = [t for t in self.timers if t["kind"] != "pomodoro"]
        self.save()
        self.changed.emit()

    def soonest(self) -> dict | None:
        running = [t for t in self.timers if t["id"] not in self.paused]
        return min(running, key=lambda t: t["end"]) if running else None

    def _tick(self):
        now = time.time()
        due = [t for t in self.timers if t["end"] <= now and t["id"] not in self.paused]
        if not due:
            return
        for t in due:
            self.timers.remove(t)
            late = now - t["end"] > 120
            if t["kind"] == "pomodoro" and self.pomodoro:
                self._next_pomodoro_phase()
            elif t["kind"] == "reminder":
                self.fired.emit("Reminder" + (" (missed)" if late else ""), t["label"])
            else:
                self.fired.emit("Time's up" + (" (while closed)" if late else ""), t["label"])
        self.save()
        self.changed.emit()

    def _next_pomodoro_phase(self):
        p = self.pomodoro
        if p["phase"] == "focus":
            self.stats["pomodoros"] = self.stats.get("pomodoros", 0) + 1
            long_break = p["round"] % 4 == 0
            p["phase"] = "break"
            mins = p["long"] if long_break else p["short"]
            self.fired.emit("Focus block done", f"Take a {mins} minute break.")
            self.add_timer(mins * 60, "Long break" if long_break else "Break", "pomodoro")
        else:
            p["round"] += 1
            p["phase"] = "focus"
            self.fired.emit("Break over", f"Focus round {p['round']} - let's go.")
            self.add_timer(p["focus"] * 60, f"Focus #{p['round']}", "pomodoro")

    # to-dos
    def add_todo(self, text: str):
        self.todos.insert(0, {"id": uuid.uuid4().hex, "text": text, "done": False})
        self.save()
        self.changed.emit()

    def toggle_todo(self, tid: str):
        for t in self.todos:
            if t["id"] == tid:
                t["done"] = not t["done"]
        self.save()
        self.changed.emit()

    def remove_todo(self, tid: str):
        self.todos = [t for t in self.todos if t["id"] != tid]
        self.save()
        self.changed.emit()

    def clear_done(self):
        self.todos = [t for t in self.todos if not t["done"]]
        self.save()
        self.changed.emit()


def parse_duration(text: str) -> float | None:
    """'5' -> 5 min, '90s', '1h30m', '2:30' (min:sec), '1.5h'."""
    import re

    t = text.strip().lower().replace(" ", "")
    if not t:
        return None
    if re.fullmatch(r"\d+(\.\d+)?", t):
        return float(t) * 60
    if re.fullmatch(r"\d+:\d{1,2}(:\d{1,2})?", t):
        parts = [int(x) for x in t.split(":")]
        return parts[0] * 60 + parts[1] if len(parts) == 2 else parts[0] * 3600 + parts[1] * 60 + parts[2]
    total, found = 0.0, False
    for num, unit in re.findall(r"(\d+(?:\.\d+)?)(h|hr|hrs|hours?|m|min|mins|minutes?|s|sec|secs|seconds?)", t):
        found = True
        total += float(num) * (3600 if unit.startswith("h") else 60 if unit.startswith("m") else 1)
    return total if found else None


def fmt_secs(secs: float) -> str:
    secs = int(round(secs))
    h, rem = divmod(secs, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"


# =========================================================================== app launcher

class AppIndex:
    """Start Menu shortcuts, searchable by name."""

    BUILTIN = {
        "File Explorer": "explorer.exe", "Notepad": "notepad.exe", "Calculator": "calc.exe",
        "Settings": "ms-settings:", "Task Manager": "taskmgr.exe", "Terminal": "wt.exe",
        "Command Prompt": "cmd.exe", "PowerShell": "powershell.exe", "Paint": "mspaint.exe",
        "Snipping Tool": "ms-screenclip:", "Control Panel": "control.exe", "Wi-Fi settings": "ms-settings:network-wifi",
        "Bluetooth settings": "ms-settings:bluetooth", "Display settings": "ms-settings:display",
        "Sound settings": "ms-settings:sound", "Downloads": str(Path.home() / "Downloads"),
        "Documents": str(Path.home() / "Documents"), "Recycle Bin": "shell:RecycleBinFolder",
    }

    def __init__(self):
        self.apps: dict[str, str] = dict(self.BUILTIN)
        threading.Thread(target=self._scan, daemon=True).start()

    def _scan(self):
        roots = [Path(os.environ.get("ProgramData", "C:/ProgramData")) / "Microsoft/Windows/Start Menu/Programs",
                 Path(os.environ.get("APPDATA", "")) / "Microsoft/Windows/Start Menu/Programs"]
        found = {}
        for root in roots:
            if root.exists():
                for lnk in root.rglob("*.lnk"):
                    name = lnk.stem
                    if any(w in name.lower() for w in ("uninstall", "readme", "help", "documentation")):
                        continue
                    found.setdefault(name, str(lnk))
        found.update(self.apps)
        self.apps = found

    def search(self, query: str, n: int = 6) -> list[str]:
        q = query.lower().strip()
        if not q:
            return []
        names = list(self.apps)
        starts = [a for a in names if a.lower().startswith(q)]
        contains = [a for a in names if q in a.lower() and a not in starts]
        words = [a for a in names if a not in starts and a not in contains
                 and all(any(w.startswith(part) for w in a.lower().split()) for part in q.split())]
        fuzzy = [a for a in difflib.get_close_matches(q, [a.lower() for a in names], n=n, cutoff=0.6)]
        fuzzy = [a for a in names if a.lower() in fuzzy and a not in starts + contains + words]
        return (sorted(starts, key=len) + sorted(contains, key=len) + words + fuzzy)[:n]

    def launch(self, name: str):
        target = self.apps.get(name, name)
        os.startfile(target)


# =========================================================================== calculator

_OPS = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.Div: operator.truediv,
        ast.FloorDiv: operator.floordiv, ast.Mod: operator.mod, ast.Pow: operator.pow,
        ast.USub: operator.neg, ast.UAdd: operator.pos}
_FUNCS = {k: getattr(math, k) for k in ("sqrt", "sin", "cos", "tan", "asin", "acos", "atan", "log", "log10", "log2",
                                        "exp", "floor", "ceil", "factorial", "radians", "degrees", "hypot")}
_FUNCS.update({"abs": abs, "round": round, "min": min, "max": max})
_NAMES = {"pi": math.pi, "e": math.e, "tau": math.tau}


def calculate(expr: str):
    """A safe calculator: numbers, + - * / // % ** ^, and math functions. No other code can run."""
    expr = expr.replace("^", "**").replace("×", "*").replace("÷", "/").replace(",", "")
    if len(expr) > 300:
        raise ValueError("too long")

    def ev(node):
        if isinstance(node, ast.Expression):
            return ev(node.body)
        if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
            return node.value
        if isinstance(node, ast.BinOp) and type(node.op) in _OPS:
            left, right = ev(node.left), ev(node.right)
            if isinstance(node.op, ast.Pow):
                if abs(right) > 1000 or (abs(left) > 1 and abs(right) * math.log10(abs(left)) > 4000):
                    raise ValueError("number too large")
            result = _OPS[type(node.op)](left, right)
            if isinstance(result, int) and result.bit_length() > 14000:   # ~4000 digits
                raise ValueError("number too large")
            return result
        if isinstance(node, ast.UnaryOp) and type(node.op) in _OPS:
            return _OPS[type(node.op)](ev(node.operand))
        if isinstance(node, ast.Name) and node.id in _NAMES:
            return _NAMES[node.id]
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in _FUNCS \
                and not node.keywords and len(node.args) <= 8:
            args = [ev(a) for a in node.args]
            if node.func.id == "factorial" and (not args or abs(args[0]) > 1000):
                raise ValueError("number too large")
            return _FUNCS[node.func.id](*args)
        raise ValueError("not allowed")

    result = ev(ast.parse(expr, mode="eval"))
    if isinstance(result, float) and result.is_integer() and abs(result) < 1e15:
        result = int(result)
    return round(result, 10) if isinstance(result, float) else result


# =========================================================================== send files to a phone (same Wi-Fi)

class PhoneShare:
    """A tiny web server that serves only the files you choose, at a secret link, for 15 minutes.
    Scan the QR code with your phone (on the same Wi-Fi) to download them."""

    LIFETIME = 15 * 60

    def __init__(self):
        self.server: http.server.ThreadingHTTPServer | None = None
        self.files: list[Path] = []
        self.token = ""
        self.expires = 0.0

    def share(self, files: list[str]) -> str:
        self.stop()
        self.files = [Path(f) for f in files if Path(f).is_file()]
        if not self.files:
            raise ValueError("Only files (not folders) can be sent to a phone.")
        self.token = token = secrets.token_urlsafe(16)
        self.expires = time.time() + self.LIFETIME
        share = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                if time.time() > share.expires:
                    return self.send_error(410, "This link has expired")
                parts = urllib.parse.urlparse(self.path).path.strip("/").split("/")
                if not parts or not secrets.compare_digest(parts[0].encode(), token.encode()):
                    return self.send_error(404)
                if len(parts) == 1:
                    rows = "".join(
                        f'<a href="/{share.token}/{i}"><div>{html.escape(f.name)}<small>{human_bytes(f.stat().st_size)}'
                        f"</small></div></a>" for i, f in enumerate(share.files))
                    body = (
                        "<!doctype html><meta name=viewport content='width=device-width'><title>Files</title>"
                        "<style>body{background:#000;color:#f2f2f5;font:16px -apple-system,'Segoe UI',sans-serif;"
                        "padding:20px;max-width:560px;margin:auto}h2{font-weight:600}a{color:inherit;"
                        "text-decoration:none}div{background:#16161a;padding:16px;margin:10px 0;border-radius:16px}"
                        "small{display:block;color:#8e8e99;margin-top:4px;font-size:13px}</style>"
                        f"<h2>Shared files</h2>{rows}").encode()
                    self.send_response(200)
                    self.send_header("Cache-Control", "no-store")
                    self.send_header("X-Content-Type-Options", "nosniff")
                    self.send_header("Content-Security-Policy", "default-src 'none'; style-src 'unsafe-inline'")
                    self.send_header("Referrer-Policy", "no-referrer")
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                try:
                    f = share.files[int(parts[1])]
                except (ValueError, IndexError):
                    return self.send_error(404)
                self.send_response(200)
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.send_header("Content-Type", "application/octet-stream")
                self.send_header("Content-Disposition", f"attachment; filename*=UTF-8''{urllib.parse.quote(f.name)}")
                self.send_header("Content-Length", str(f.stat().st_size))
                self.end_headers()
                with open(f, "rb") as fh:
                    while chunk := fh.read(1 << 16):
                        self.wfile.write(chunk)

        ip = lan_ip()
        self.server = http.server.ThreadingHTTPServer((ip, 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True, name="phone-share").start()
        server = self.server
        t = threading.Timer(self.LIFETIME + 5, lambda: self.stop() if self.server is server else None)
        t.daemon = True
        t.start()
        return f"http://{ip}:{self.server.server_address[1]}/{self.token}"

    def stop(self):
        if self.server:
            srv, self.server = self.server, None
            threading.Thread(target=srv.shutdown, daemon=True).start()


def lan_ip() -> str:
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("10.255.255.255", 1))  # no packet is sent; this just picks the Wi-Fi/LAN address
        return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        s.close()


# =========================================================================== Windows helpers

RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"


def set_autostart(enabled: bool, command: str):
    import winreg

    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
        if enabled:
            winreg.SetValueEx(key, store.APP_NAME, 0, winreg.REG_SZ, command)
        else:
            try:
                winreg.DeleteValue(key, store.APP_NAME)
            except FileNotFoundError:
                pass


class MONITORINFO(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", wintypes.RECT), ("rcWork", wintypes.RECT),
                ("dwFlags", wintypes.DWORD)]


def foreground_is_fullscreen(own_hwnd: int) -> bool:
    hwnd = user32.GetForegroundWindow()
    if not hwnd or hwnd == own_hwnd:
        return False
    cls = ctypes.create_unicode_buffer(64)
    user32.GetClassNameW(hwnd, cls, 64)
    if cls.value in ("Progman", "WorkerW", "Shell_TrayWnd", "Shell_SecondaryTrayWnd"):
        return False
    rect = wintypes.RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(rect))
    mon = user32.MonitorFromWindow(hwnd, 2)
    info = MONITORINFO(cbSize=ctypes.sizeof(MONITORINFO))
    user32.GetMonitorInfoW(mon, ctypes.byref(info))
    m = info.rcMonitor
    return rect.left <= m.left and rect.top <= m.top and rect.right >= m.right and rect.bottom >= m.bottom


def keep_awake(on: bool):
    ES_CONTINUOUS, ES_SYSTEM_REQUIRED, ES_DISPLAY_REQUIRED = 0x80000000, 0x1, 0x2
    kernel32.SetThreadExecutionState(ES_CONTINUOUS | (ES_SYSTEM_REQUIRED | ES_DISPLAY_REQUIRED if on else 0))


def lock_pc():
    user32.LockWorkStation()


def sleep_pc():
    ctypes.windll.powrprof.SetSuspendState(0, 1, 0)


THEME_KEY = r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize"


def toggle_dark_mode() -> bool:
    """Flip Windows between light and dark mode. Returns True if it's now dark."""
    import winreg

    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, THEME_KEY, 0, winreg.KEY_READ | winreg.KEY_SET_VALUE) as key:
        try:
            light = winreg.QueryValueEx(key, "AppsUseLightTheme")[0]
        except FileNotFoundError:
            light = 1
        new = 0 if light else 1
        winreg.SetValueEx(key, "AppsUseLightTheme", 0, winreg.REG_DWORD, new)
        winreg.SetValueEx(key, "SystemUsesLightTheme", 0, winreg.REG_DWORD, new)
    return new == 0


def is_packaged() -> bool:
    """True when running as an installed MSIX package."""
    n = wintypes.UINT(0)
    try:
        return ctypes.windll.kernel32.GetCurrentPackageFullName(ctypes.byref(n), None) != 15700  # APPMODEL_ERROR_NO_PACKAGE
    except (AttributeError, OSError):
        return False


def open_target(target: str):
    os.startfile(target)


def web_search(query: str):
    os.startfile("https://www.google.com/search?q=" + urllib.parse.quote(query))


# =========================================================================== sound: soft chimes

# (start time s, frequency Hz, length s) - soft sine "glass" tones, rendered once to small WAV files.
CHIMES = {
    "alarm": [(0, 880, 0.5), (0.18, 1174.7, 0.5), (0.36, 1568, 0.9), (1.1, 880, 0.5), (1.28, 1174.7, 0.5),
              (1.46, 1568, 0.9)],
    "done": [(0, 1046.5, 0.6), (0.12, 1568, 0.8)],
    "pop": [(0, 1318.5, 0.25)],
    "error": [(0, 392, 0.5), (0.16, 311.1, 0.7)],
}


def _render_chime(name: str) -> Path:
    import struct
    import wave

    path = store.DATA_DIR / "sounds" / f"{name}.wav"
    if path.exists():
        return path
    path.parent.mkdir(exist_ok=True)
    rate = 44100
    notes = CHIMES[name]
    total = max(s + d for s, _f, d in notes) + 0.05
    buf = [0.0] * int(total * rate)
    for start, freq, dur in notes:
        s0 = int(start * rate)
        for i in range(int(dur * rate)):
            t = i / rate
            env = min(1.0, t / 0.008) * math.exp(-t * 6 / dur)
            v = env * (math.sin(2 * math.pi * freq * t) + 0.25 * math.sin(4 * math.pi * freq * t))
            if s0 + i < len(buf):
                buf[s0 + i] += v * 0.22
    peak = max(1e-9, max(abs(v) for v in buf))
    scale = min(1.0, 0.9 / peak)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(b"".join(struct.pack("<h", int(v * scale * 32767)) for v in buf))
    return path


def play_jingle(name: str, enabled: bool = True):
    if not enabled:
        return

    def go():
        import winsound

        try:
            winsound.PlaySound(str(_render_chime(name if name in CHIMES else "pop")),
                               winsound.SND_FILENAME | winsound.SND_ASYNC | winsound.SND_NODEFAULT)
        except Exception as exc:
            log.debug("sound: %r", exc)

    threading.Thread(target=go, daemon=True).start()
