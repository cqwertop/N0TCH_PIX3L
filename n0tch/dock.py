"""The dock: a macOS-style replacement for the Windows taskbar.

- Start button, pinned apps, open apps (one icon per app), and a status cluster (Wi-Fi, sound, battery, clock).
- Hover magnification with a smooth fisheye, launch bounce, running-app dots, name tooltips, icons that
  grow in / shrink out as apps open and close.
- Click: launch / bring to front / minimize if already in front. Several windows: click cycles them.
  Right-click: window list, new window, pin / unpin, close.
- Optionally hides the Windows taskbar (restored when N0TCH_PIX3L quits, or at next start after a crash) and
  reserves space at the bottom so maximized windows stop above the dock.
"""

import ctypes
import datetime as dt
import logging
import math
import os
import shutil
import subprocess
import time
from ctypes import wintypes
from pathlib import Path

import psutil
from PySide6.QtCore import QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QCursor, QFont, QFontMetrics, QGuiApplication, QImage, QLinearGradient, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import QFileIconProvider, QMenu, QWidget

from . import services, store, theme

log = logging.getLogger("n0tch.dock")
user32 = ctypes.windll.user32
shell32 = ctypes.windll.shell32
dwmapi = ctypes.windll.dwmapi

user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
user32.GetWindow.restype = wintypes.HWND
user32.GetWindow.argtypes = [wintypes.HWND, ctypes.c_uint]
user32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
user32.FindWindowW.restype = wintypes.HWND
user32.GetForegroundWindow.restype = wintypes.HWND
user32.PostMessageW.argtypes = [wintypes.HWND, ctypes.c_uint, wintypes.WPARAM, wintypes.LPARAM]
user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
user32.SetForegroundWindow.argtypes = [wintypes.HWND]
user32.IsIconic.argtypes = [wintypes.HWND]

GAP = 14         # space between icons (wide, airy spacing)
PAD = 5          # vertical padding inside the dock (keeps it short)
PAD_X = 16       # horizontal padding at the dock's ends
MARGIN = 6       # gap between dock and screen bottom
RANGE = 2.4      # how many icons the magnification spreads over


class Spring:
    """A critically damped spring: the smooth, no-wobble easing macOS uses for the dock."""

    __slots__ = ("x", "v")

    def __init__(self, x: float = 0.0):
        self.x = x
        self.v = 0.0

    def step(self, target: float, dt: float, stiffness: float = 320.0, damping: float | None = None) -> bool:
        if damping is None:
            damping = 2 * math.sqrt(stiffness)  # critical damping
        a = stiffness * (target - self.x) - damping * self.v
        self.v += a * dt
        self.x += self.v * dt
        if abs(target - self.x) < 0.0005 and abs(self.v) < 0.005:
            self.x, self.v = target, 0.0
            return False
        return True


# =========================================================================== windows & icons

def _cloaked(hwnd) -> bool:
    val = ctypes.c_int(0)
    dwmapi.DwmGetWindowAttribute(wintypes.HWND(hwnd), 14, ctypes.byref(val), ctypes.sizeof(val))
    return val.value != 0


def _title(hwnd) -> str:
    n = user32.GetWindowTextLengthW(hwnd)
    buf = ctypes.create_unicode_buffer(n + 1)
    user32.GetWindowTextW(hwnd, buf, n + 1)
    return buf.value


def _class(hwnd) -> str:
    buf = ctypes.create_unicode_buffer(128)
    user32.GetClassNameW(hwnd, buf, 128)
    return buf.value


def _pid(hwnd) -> int:
    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return pid.value


_exe_cache: dict[int, str] = {}


def _exe(pid: int) -> str:
    if pid not in _exe_cache:
        try:
            _exe_cache[pid] = psutil.Process(pid).exe()
        except (psutil.Error, OSError):
            _exe_cache[pid] = ""
    return _exe_cache[pid]


def open_windows(skip_pid: int) -> list[tuple[int, str, str]]:
    """(hwnd, exe path, title) for every window that would appear on the taskbar."""
    out = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def cb(hwnd, _):
        if not user32.IsWindowVisible(hwnd) or user32.GetWindow(hwnd, 4):  # GW_OWNER
            return True
        ex = user32.GetWindowLongW(hwnd, -20)
        if ex & 0x80 and not ex & 0x40000:  # tool window, not app window
            return True
        if not user32.GetWindowTextLengthW(hwnd) or _cloaked(hwnd):
            return True
        if _class(hwnd) in ("Progman", "WorkerW", "Shell_TrayWnd", "Shell_SecondaryTrayWnd"):
            return True
        pid = _pid(hwnd)
        if pid == skip_pid:
            return True
        exe = _exe(pid)
        if exe.lower().endswith("applicationframehost.exe"):
            exe = _uwp_exe(hwnd) or exe
        if exe:
            out.append((int(hwnd), exe, _title(hwnd)))
        return True

    user32.EnumWindows(cb, 0)
    return out


def _uwp_exe(frame_hwnd) -> str:
    """Store apps live inside ApplicationFrameHost; find the real app's process from its child window."""
    found = []
    host = _pid(frame_hwnd)

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def cb(child, _):
        pid = _pid(child)
        if pid != host:
            found.append(_exe(pid))
            return False
        return True

    user32.EnumChildWindows(frame_hwnd, cb, 0)
    return found[0] if found else ""


# =========================================================================== modern (Store / MSIX) app icons

# Old System32 launchers that now open a Store app, and that app's executable name.
STUBS = {"notepad.exe": "notepad.exe", "calc.exe": "calculatorapp.exe", "mspaint.exe": "mspaint.exe",
         "wt.exe": "windowsterminal.exe", "snippingtool.exe": "snippingtool.exe"}
PACKAGED: dict[str, dict] = {}   # exe filename (lower) -> {"exe": full path, "logo": png path, "aumid": ...}


def _best_logo(folder: Path, rel: str) -> str:
    """Store apps ship many sizes of each logo; pick the biggest 'unplated' one (no tile background)."""
    if not rel:
        return ""
    base = folder / rel
    stem, parent = base.stem, base.parent
    try:
        files = [f for f in parent.glob(stem + "*.png")]
    except OSError:
        return ""

    def rank(f: Path):
        n = f.name.lower()
        if "lightunplated" in n or "contrast" in n:
            return (-1, 0)
        size = 0
        for part in n.replace("_", ".").replace("-", ".").split("."):
            if part.isdigit():
                size = max(size, int(part))
        if "targetsize" in n:
            return (2 if "unplated" in n else 1, size)
        if "scale" in n:
            return (0, size)
        return (0, 0)

    files = [f for f in files if rank(f)[0] >= 0]
    if not files and base.is_file():
        return str(base)
    return str(max(files, key=rank)) if files else ""


def load_packaged_apps():
    """Reads every installed Store app's manifest once (in the background) to find its modern icon."""
    import json
    import xml.etree.ElementTree as ET

    cache = store.DATA_DIR / "packaged_apps.json"
    try:
        out = subprocess.run(
            ["powershell", "-NoProfile", "-Command",
             "Get-AppxPackage | Where-Object { -not $_.IsFramework -and $_.InstallLocation } | "
             "Select-Object Name, PackageFamilyName, InstallLocation | ConvertTo-Json -Compress"],
            capture_output=True, text=True, timeout=30, creationflags=subprocess.CREATE_NO_WINDOW).stdout
        packages = json.loads(out or "[]")
    except Exception as exc:
        log.info("Store app list unavailable: %r", exc)
        packages = []
    if isinstance(packages, dict):
        packages = [packages]
    found: dict[str, dict] = {}
    for pkg in packages:
        folder = Path(pkg.get("InstallLocation") or "")
        try:
            root_el = ET.parse(folder / "AppxManifest.xml").getroot()
        except (OSError, ET.ParseError):
            continue
        for app in root_el.iter():
            if not app.tag.endswith("}Application") or not app.get("Executable"):
                continue
            visual = next((c for c in app.iter() if c.tag.endswith("}VisualElements")), None)
            if visual is None or visual.get("AppListEntry") == "none":
                continue
            exe = folder / app.get("Executable")
            logo = _best_logo(folder, visual.get("Square44x44Logo") or visual.get("Square150x150Logo") or "")
            if logo:
                found.setdefault(exe.name.lower(), {"exe": str(exe), "logo": logo,
                                                    "aumid": f"{pkg['PackageFamilyName']}!{app.get('Id')}"})
    if found:
        PACKAGED.clear()
        PACKAGED.update(found)
        try:
            store.save("packaged_apps", found)
        except OSError:
            pass
    return found


def load_packaged_cache():
    PACKAGED.update(store.load("packaged_apps", {}))


def modern_target(path: str) -> str:
    """If `path` is an old launcher (System32 notepad.exe...) for a Store app, the Store app's exe instead."""
    name = Path(path).name.lower()
    windir = os.environ.get("WINDIR", "C:\\Windows").lower()
    if path.lower().startswith(windir) and name in STUBS and STUBS[name] in PACKAGED:
        return PACKAGED[STUBS[name]]["exe"]
    return path


_icon_cache: dict[str, QPixmap] = {}


def app_icon(path: str, size: int = 128) -> QPixmap:
    key = path.lower()
    if key in _icon_cache:
        return _icon_cache[key]
    pm = QPixmap()
    info = PACKAGED.get(Path(path).name.lower())
    if info and Path(info["exe"]).name.lower() == Path(path).name.lower() and \
            (key == info["exe"].lower() or "windowsapps" in key or modern_target(path) != path):
        img = QImage(info["logo"])
        if not img.isNull():
            pm = QPixmap.fromImage(img).scaled(size, size, Qt.KeepAspectRatio, Qt.SmoothTransformation)
    if not pm.isNull():
        _icon_cache[key] = pm
        return pm
    try:
        hicons = (wintypes.HICON * 1)()
        ids = (wintypes.UINT * 1)()
        if path.lower().endswith(".exe") and user32.PrivateExtractIconsW(path, 0, 256, 256, hicons, ids, 1, 0) == 1 \
                and hicons[0]:
            img = QImage.fromHICON(hicons[0])
            user32.DestroyIcon(hicons[0])
            if not img.isNull():
                pm = QPixmap.fromImage(img).scaled(size, size, Qt.KeepAspectRatio, Qt.SmoothTransformation)
    except Exception as exc:
        log.debug("icon %s: %r", path, exc)
    if pm.isNull():
        from PySide6.QtCore import QFileInfo

        pm = QFileIconProvider().icon(QFileInfo(path)).pixmap(size, size)
    _icon_cache[key] = pm
    return pm


def friendly_name(exe: str) -> str:
    name = Path(exe).stem
    return {"explorer": "File Explorer", "chrome": "Google Chrome", "msedge": "Microsoft Edge", "Code": "VS Code",
            "WindowsTerminal": "Terminal", "notepad": "Notepad", "Spotify": "Spotify", "Discord": "Discord",
            "firefox": "Firefox", "CalculatorApp": "Calculator", "Notepad": "Notepad", "SystemSettings": "Settings",
            "Taskmgr": "Task Manager", "mspaint": "Paint", "steam": "Steam"}.get(name, name[:1].upper() + name[1:])


def default_pins() -> list[str]:
    home = Path.home()
    local = Path(os.environ.get("LOCALAPPDATA", home / "AppData/Local"))
    pf = Path(os.environ.get("ProgramFiles", "C:/Program Files"))
    pf86 = Path(os.environ.get("ProgramFiles(x86)", "C:/Program Files (x86)"))
    windir = Path(os.environ.get("WINDIR", "C:/Windows"))
    candidates = [
        windir / "explorer.exe",
        pf / "Google/Chrome/Application/chrome.exe", pf86 / "Google/Chrome/Application/chrome.exe",
        pf86 / "Microsoft/Edge/Application/msedge.exe",
        Path(os.environ.get("APPDATA", "")) / "Spotify/Spotify.exe",
        local / "Programs/Microsoft VS Code/Code.exe",
        windir / "System32/notepad.exe",
    ]
    pins, seen = [], set()
    for c in candidates:
        if c.is_file() and c.stem.lower() not in seen:
            seen.add(c.stem.lower())
            pins.append(str(c))
    return pins


# =========================================================================== the Windows taskbar

class APPBARDATA(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.DWORD), ("hWnd", wintypes.HWND), ("uCallbackMessage", wintypes.UINT),
                ("uEdge", wintypes.UINT), ("rc", wintypes.RECT), ("lParam", wintypes.LPARAM)]


shell32.SHAppBarMessage.argtypes = [wintypes.DWORD, ctypes.POINTER(APPBARDATA)]
shell32.SHAppBarMessage.restype = ctypes.c_size_t
ABM_NEW, ABM_REMOVE, ABM_QUERYPOS, ABM_SETPOS, ABM_GETSTATE, ABM_SETSTATE = 0, 1, 2, 3, 4, 10
TASKBAR_STATE = "taskbar_state"


def _taskbars() -> list[int]:
    out = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def cb(hwnd, _):
        if _class(hwnd) in ("Shell_TrayWnd", "Shell_SecondaryTrayWnd"):
            out.append(hwnd)
        return True

    user32.EnumWindows(cb, 0)
    return out


def _abd(hwnd=None) -> APPBARDATA:
    abd = APPBARDATA()
    abd.cbSize = ctypes.sizeof(APPBARDATA)
    abd.hWnd = hwnd or user32.FindWindowW("Shell_TrayWnd", None)
    return abd


def hide_windows_taskbar():
    saved = store.load(TASKBAR_STATE, {})
    if not saved.get("hidden"):
        prev = shell32.SHAppBarMessage(ABM_GETSTATE, ctypes.byref(_abd()))
        store.save(TASKBAR_STATE, {"hidden": True, "prev_state": int(prev)})
    abd = _abd()
    abd.lParam = 1  # ABS_AUTOHIDE: give the screen space back
    shell32.SHAppBarMessage(ABM_SETSTATE, ctypes.byref(abd))
    for h in _taskbars():
        user32.ShowWindow(h, 0)


_peek_until = 0.0


def keep_taskbar_hidden():
    if time.monotonic() < _peek_until:
        return
    for h in _taskbars():
        if user32.IsWindowVisible(h):
            user32.ShowWindow(h, 0)


def restore_windows_taskbar():
    saved = store.load(TASKBAR_STATE, {})
    for h in _taskbars():
        user32.ShowWindow(h, 5)
    if saved.get("hidden"):
        abd = _abd()
        abd.lParam = saved.get("prev_state", 2)  # 2 = ABS_ALWAYSONTOP (normal)
        shell32.SHAppBarMessage(ABM_SETSTATE, ctypes.byref(abd))
        store.save(TASKBAR_STATE, {"hidden": False})


def peek_windows_taskbar(seconds: float = 8):
    """Show the real taskbar for a moment (its tray icons are still there)."""
    global _peek_until
    _peek_until = time.monotonic() + seconds
    for h in _taskbars():
        user32.ShowWindow(h, 5)
        user32.SetForegroundWindow(h)


# =========================================================================== items

class Item:
    def __init__(self, kind: str, key: str = "", name: str = "", path: str = "", pinned: bool = False):
        self.kind = kind          # start | app | sep | status
        self.key = key
        self.name = name
        self.path = path
        self.pinned = pinned
        self.windows: list[tuple[int, str]] = []
        self.icon: QPixmap | None = None
        self.presence_s = Spring(0.0)   # 0..1, grows in / shrinks out
        self.scale_s = Spring(1.0)      # magnification
        self.scale_target = 1.0
        self.target = 1.0
        self.bounce_until = 0.0
        self.rest_x = 0.0         # centre x without magnification
        self.x = 0.0              # current centre x (layout)
        self.w = 0.0              # current width incl. gap
        self.cycle = 0

    @property
    def running(self) -> bool:
        return bool(self.windows)

    @property
    def presence(self) -> float:
        return max(0.0, self.presence_s.x)

    @presence.setter
    def presence(self, v: float):
        self.presence_s.x = v

    @property
    def scale(self) -> float:
        return self.scale_s.x


class Dock(QWidget):
    packages_changed = Signal()

    def __init__(self, ctx):
        super().__init__(None, Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool |
                         Qt.WindowDoesNotAcceptFocus)
        self.ctx = ctx
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setMouseTracking(True)
        self.setWindowTitle("N0TCH_PIX3L Dock")
        c = ctx.config
        if not c.get("dock_pins"):
            c.set("dock_pins", default_pins())
        self.items: list[Item] = []
        self.hover_s = Spring(0.0)  # 0..1 eases in while the mouse is over the dock
        self.mouse_x: float | None = None
        self.hovered: Item | None = None
        self.hidden_s = Spring(1.0)  # 0 = shown, 1 = slid away; starts hidden so the dock rises in
        self.want_hidden = False
        self.last_inside = time.monotonic()
        self.press_item: Item | None = None
        self._appbar = False
        self._foreground = 0
        self.status_text = ""

        load_packaged_cache()
        self._build_static()
        self.refresh_windows()
        for it in self.items:
            it.presence = 1.0
        import threading

        def refresh_packages():
            before = dict(PACKAGED)
            load_packaged_apps()
            if PACKAGED != before:
                self.packages_changed.emit()

        self.packages_changed.connect(self._rebuild_icons)
        threading.Thread(target=refresh_packages, daemon=True, name="store-apps").start()
        self._place()

        self._last_tick = time.monotonic()
        self.anim = QTimer(self, interval=8, timeout=self._animate)
        self.anim.setTimerType(Qt.PreciseTimer)
        self.kick()
        self.win_timer = QTimer(self, interval=700, timeout=self.refresh_windows)
        self.win_timer.start()
        self.edge_timer = QTimer(self, interval=40, timeout=self._watch_edge)
        self.edge_timer.start()
        c.changed.connect(self._on_config)
        QGuiApplication.primaryScreen().geometryChanged.connect(lambda _g: self._place())

    @property
    def hover(self) -> float:
        return max(0.0, min(1.0, self.hover_s.x))

    @property
    def hidden_amount(self) -> float:
        return self.hidden_s.x

    def kick(self):
        """Start the animation loop (it stops itself when everything has settled)."""
        anim = getattr(self, "anim", None)
        if anim is not None and not anim.isActive():
            self._last_tick = time.monotonic()
            self.anim.start()

    # ------------------------------------------------------------------ geometry
    @property
    def base(self) -> float:
        return float(self.ctx.config["dock_icon_size"])

    @property
    def magnify(self) -> float:
        return float(self.ctx.config["dock_magnify"]) if self.ctx.config["dock_magnify"] else 1.0

    def _screen(self):
        return QGuiApplication.primaryScreen()

    def _place(self):
        g = self._screen().geometry()
        h = int(self.base * max(self.magnify, 1.0) + PAD * 2 + MARGIN + 46)
        self.setGeometry(g.x(), g.y() + g.height() - h, g.width(), h)
        c = self.ctx.config
        follows = c["dock_follow_island"] and c["island_autohide"]
        if c["dock_reserve_space"] and not c["dock_autohide"] and not follows:
            self._register_appbar()
        else:
            self._unregister_appbar()

    def _register_appbar(self):
        g = self._screen().geometry()
        dpr = self._screen().devicePixelRatio()
        hwnd = int(self.winId())
        abd = _abd(hwnd)
        if not self._appbar:
            abd.uCallbackMessage = 0x0400 + 77
            shell32.SHAppBarMessage(ABM_NEW, ctypes.byref(abd))
            self._appbar = True
        reserve = int((self.base + PAD * 2 + MARGIN + 2) * dpr)
        abd.uEdge = 3  # ABE_BOTTOM
        abd.rc.left, abd.rc.right = int(g.x() * dpr), int((g.x() + g.width()) * dpr)
        abd.rc.bottom = int((g.y() + g.height()) * dpr)
        abd.rc.top = abd.rc.bottom - reserve
        shell32.SHAppBarMessage(ABM_QUERYPOS, ctypes.byref(abd))
        abd.rc.top = abd.rc.bottom - reserve
        shell32.SHAppBarMessage(ABM_SETPOS, ctypes.byref(abd))

    def _unregister_appbar(self):
        if self._appbar:
            shell32.SHAppBarMessage(ABM_REMOVE, ctypes.byref(_abd(int(self.winId()))))
            self._appbar = False

    # ------------------------------------------------------------------ items
    def _build_static(self):
        pins = self.ctx.config["dock_pins"]
        start = Item("start", "start", "Start")
        pins = [modern_target(p) for p in pins]
        apps = []
        for p in pins:
            if p.lower() not in {a.key for a in apps}:
                apps.append(Item("app", p.lower(), friendly_name(p), p, pinned=True))
        for it in apps:
            it.icon = app_icon(it.path)
        keep_running = [it for it in self.items if it.kind == "app" and not it.pinned and it.key not in
                        {a.key for a in apps}]
        self.items = [start, *apps, *keep_running, Item("sep", "sep"), Item("status", "status", "")]
        for it in self.items:
            it.presence = 1.0

    def refresh_windows(self):
        if self.ctx.config["dock_hide_taskbar"]:
            keep_taskbar_hidden()
        try:
            wins = open_windows(os.getpid())
        except Exception as exc:
            log.debug("enum windows: %r", exc)
            return
        fg = int(user32.GetForegroundWindow() or 0)
        if fg and _pid(fg) != os.getpid():
            self._foreground = fg
        by_app: dict[str, list[tuple[int, str]]] = {}
        paths: dict[str, str] = {}
        for hwnd, exe, title in wins:
            key = exe.lower()
            by_app.setdefault(key, []).append((hwnd, title))
            paths[key] = exe
        apps = [it for it in self.items if it.kind == "app"]
        known = {it.key for it in apps}
        for it in apps:
            it.windows = by_app.get(it.key, [])
            if it.running:
                it.bounce_until = 0.0
            if not it.pinned and not it.running:
                it.target = 0.0
            elif not it.pinned:
                it.target = 1.0
        insert_at = next(i for i, it in enumerate(self.items) if it.kind == "sep")
        for key, windows in by_app.items():
            if key not in known:
                it = Item("app", key, friendly_name(paths[key]), paths[key])
                it.icon = app_icon(paths[key])
                it.windows = windows
                it.presence = 0.0
                self.items.insert(insert_at, it)
                insert_at += 1
        self.items = [it for it in self.items if not (it.kind == "app" and not it.pinned and it.target == 0
                                                       and it.presence <= 0.01)]
        now = dt.datetime.now()
        self.status_text = now.strftime("%I:%M %p").lstrip("0")
        self.kick()

    # ------------------------------------------------------------------ animation
    def _layout(self):
        """Lay out icons left to right. Magnification is measured against the resting layout (like macOS),
        and each icon's actual size follows its own spring, so the wave glides instead of snapping."""
        base = self.base
        unit = base + GAP

        def width(it, scale):
            if it.kind == "sep":
                return 18 * it.presence
            if it.kind == "status":
                return self._status_width() * it.presence
            return (base * scale + GAP) * it.presence

        rest = [width(it, 1.0) for it in self.items]
        rest_total = sum(rest) + PAD_X * 2 - GAP
        x = (self.width() - rest_total) / 2 + PAD_X
        for it, w in zip(self.items, rest):
            it.rest_x = x + (w - GAP) / 2 if it.kind in ("app", "start") else x + w / 2
            x += w
        for it in self.items:
            target = 1.0
            if self.mouse_x is not None and self.magnify > 1 and it.kind in ("app", "start"):
                d = abs(self.mouse_x - it.rest_x) / unit
                target = 1 + (self.magnify - 1) * math.exp(-(d / (RANGE / 2)) ** 2)
            it.scale_target = target
        widths = [width(it, it.scale) for it in self.items]
        total = sum(widths) + PAD_X * 2 - GAP
        x = (self.width() - total) / 2 + PAD_X
        for it, w in zip(self.items, widths):
            it.w = w
            it.x = x + (w - GAP) / 2 if it.kind in ("app", "start") else x + w / 2
            x += w
        return total, rest_total

    def _status_width(self) -> float:
        fm = QFontMetrics(theme.font(10, QFont.DemiBold))
        fm2 = QFontMetrics(theme.font(8.5))
        date = dt.datetime.now().strftime("%a %b %d").replace(" 0", " ")
        return 3 * 26 + max(fm.horizontalAdvance(self.status_text or "12:00 PM"), fm2.horizontalAdvance(date)) + 26

    def _animate(self):
        now = time.monotonic()
        dt = min(max(now - self._last_tick, 0.001), 1 / 30)
        self._last_tick = now
        moving = False
        moving |= self.hover_s.step(1.0 if self.mouse_x is not None else 0.0, dt, 260)
        moving |= self.hidden_s.step(1.0 if self.want_hidden else 0.0, dt, 180)
        self._layout()
        for it in self.items:
            moving |= it.scale_s.step(it.scale_target, dt, 380)
            moving |= it.presence_s.step(it.target, dt, 220)
            if it.bounce_until > now:
                moving = True
        self.update()
        if not moving:
            self.anim.stop()

    def _watch_edge(self):
        c = self.ctx.config
        fullscreen = services.foreground_is_fullscreen(int(self.winId())) and c["hide_in_fullscreen"]
        pos = QCursor.pos()
        g = self._screen().geometry()
        at_edge = pos.y() >= g.y() + g.height() - 3 and g.x() <= pos.x() <= g.x() + g.width()
        if self.mouse_x is not None or at_edge:
            self.last_inside = time.monotonic()
        notch = self.ctx.notch
        if c["dock_follow_island"] and c["island_autohide"]:
            # comes up together with the island, and stays while the mouse is on it
            self.want_hidden = not (notch.revealed or notch.mode == "expanded" or self.mouse_x is not None)
        elif fullscreen and not at_edge and self.mouse_x is None:
            self.want_hidden = True
        elif c["dock_autohide"]:
            self.want_hidden = time.monotonic() - self.last_inside > 0.9
        else:
            self.want_hidden = False
        if self.want_hidden != getattr(self, "_was_hidden", None):
            self._was_hidden = self.want_hidden
            self.kick()

    # ------------------------------------------------------------------ painting
    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setRenderHint(QPainter.SmoothPixmapTransform)
        total = sum(it.w for it in self.items) + PAD_X * 2 - GAP
        base = self.base
        bar_h = base + PAD * 2
        slide = (bar_h + MARGIN + 6) * self.hidden_amount
        bottom = self.height() - MARGIN + slide
        bar = QRectF((self.width() - total) / 2, bottom - bar_h, total, bar_h)
        self._bar = bar

        # glass bar
        path = QPainterPath()
        radius = bar_h * 0.32
        path.addRoundedRect(bar, radius, radius)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(0, 0, 0, 70))
        p.drawRoundedRect(bar.adjusted(-1, 2, 1, 4), radius + 1, radius + 1)  # soft shadow
        grad = QLinearGradient(bar.topLeft(), bar.bottomLeft())
        grad.setColorAt(0, QColor(48, 48, 56, 215))
        grad.setColorAt(1, QColor(24, 24, 30, 225))
        p.fillPath(path, grad)
        p.setPen(QPen(QColor(255, 255, 255, 34), 1))
        p.drawPath(path)

        now = time.monotonic()
        for it in self.items:
            if it.presence < 0.02:
                continue
            if it.kind == "sep":
                p.setPen(QPen(QColor(255, 255, 255, 40), 1))
                p.drawLine(QPointF(it.x, bar.top() + 12), QPointF(it.x, bar.bottom() - 12))
                continue
            if it.kind == "status":
                self._paint_status(p, it, bar)
                continue
            size = base * it.scale * (0.4 + 0.6 * it.presence)
            bounce = 0.0
            if it.bounce_until > now:
                phase = (it.bounce_until - now) / 1.4
                bounce = abs(math.sin(phase * math.pi * 3)) * base * 0.45 * phase
            rect = QRectF(it.x - size / 2, bar.bottom() - PAD - size - bounce, size, size)
            p.setOpacity(min(1.0, it.presence * 1.2))
            if it.kind == "start":
                tile = QPainterPath()
                tile.addRoundedRect(rect, size * 0.24, size * 0.24)
                g2 = QLinearGradient(rect.topLeft(), rect.bottomRight())
                g2.setColorAt(0, QColor(self.ctx.accent).lighter(125))
                g2.setColorAt(1, QColor(self.ctx.accent).darker(130))
                p.fillPath(tile, g2)
                inner = size * 0.46
                p.drawPixmap(QRectF(rect.center().x() - inner / 2, rect.center().y() - inner / 2, inner, inner),
                             theme.icon_pixmap("windows", "#FFFFFF", 48), QRectF(0, 0, 96, 96))
            elif it.icon is not None:
                p.drawPixmap(rect, it.icon, QRectF(0, 0, it.icon.width(), it.icon.height()))
            p.setOpacity(1.0)
            if it.running:
                active = any(h == self._foreground for h, _t in it.windows)
                p.setPen(Qt.NoPen)
                p.setBrush(QColor(255, 255, 255, 235 if active else 140))
                dots = min(len(it.windows), 3)
                for d in range(dots):
                    p.drawEllipse(QPointF(it.x + (d - (dots - 1) / 2) * 6, bar.bottom() - 2.5), 1.8, 1.8)

        if self.hovered is not None and self.hover > 0.5 and self.hovered.kind in ("app", "start"):
            self._paint_tooltip(p, self.hovered, bar)
        p.end()

    def _paint_tooltip(self, p: QPainter, it: Item, bar: QRectF):
        text = it.name
        if len(it.windows) > 1:
            text += f"  ·  {len(it.windows)} windows"
        f = theme.font(9.5, QFont.DemiBold)
        p.setFont(f)
        fm = QFontMetrics(f)
        w = fm.horizontalAdvance(text) + 22
        h = 26
        top = bar.bottom() - PAD - self.base * it.scale - h - 10
        r = QRectF(it.x - w / 2, max(2, top), w, h)
        p.setOpacity(min(1.0, (self.hover - 0.5) * 2))
        p.setPen(QPen(QColor(255, 255, 255, 30), 1))
        p.setBrush(QColor(30, 30, 36, 235))
        p.drawRoundedRect(r, 8, 8)
        p.setPen(QColor(theme.TEXT))
        p.drawText(r, Qt.AlignCenter, text)
        p.setOpacity(1.0)

    def _paint_status(self, p: QPainter, it: Item, bar: QRectF):
        x = it.x - it.w / 2 + 6
        cy = bar.center().y()
        vol = self.ctx.audio.get()
        bat = (self.ctx.system.state or {}).get("battery")
        icons = [("wifi", "wifi"), ("mute" if vol and (vol[1] or vol[0] == 0) else "volume", "sound"),
                 ("battery" if bat else "bell", "battery" if bat else "notifications")]
        self._status_hits = []
        for name, what in icons:
            r = QRectF(x, cy - 11, 22, 22)
            hovered = self.mouse_x is not None and r.adjusted(-3, -14, 3, 14).contains(QPointF(self.mouse_x, cy))
            if hovered:
                p.setPen(Qt.NoPen)
                p.setBrush(QColor(255, 255, 255, 30))
                p.drawRoundedRect(r.adjusted(-3, -4, 3, 4), 8, 8)
            p.drawPixmap(r, theme.icon_pixmap(name, theme.TEXT, 22), QRectF(0, 0, 44, 44))
            self._status_hits.append((r.adjusted(-3, -14, 3, 14), what))
            x += 26
        p.setFont(theme.font(10, QFont.DemiBold))
        p.setPen(QColor(theme.TEXT))
        fm = QFontMetrics(p.font())
        tw = fm.horizontalAdvance(self.status_text)
        tr = QRectF(x + 6, bar.top(), tw + 6, bar.height())
        date = dt.datetime.now().strftime("%a %b %d").replace(" 0", " ")
        p.drawText(QRectF(tr.x(), cy - 17, tr.width() + 30, 18), Qt.AlignLeft | Qt.AlignVCenter, self.status_text)
        p.setFont(theme.font(8.5))
        p.setPen(QColor(theme.DIM))
        p.drawText(QRectF(tr.x(), cy + 1, tr.width() + 40, 16), Qt.AlignLeft | Qt.AlignVCenter, date)
        self._status_hits.append((tr.adjusted(0, 0, 10, 0), "clock"))

    # ------------------------------------------------------------------ input
    def _item_at(self, x: float, y: float) -> Item | None:
        bar = getattr(self, "_bar", None)
        if bar is None or y < bar.top() - self.base * (self.magnify - 1) - 6:
            return None
        for it in self.items:
            if it.kind in ("app", "start", "status") and abs(x - it.x) <= it.w / 2:
                return it
        return None

    def mouseMoveEvent(self, e):
        pos = e.position()
        bar = getattr(self, "_bar", None)
        if bar is not None and (bar.adjusted(0, -self.base * (self.magnify - 1), 0, MARGIN).contains(pos)):
            self.mouse_x = pos.x()
            self.hovered = self._item_at(pos.x(), pos.y())
        else:
            self.mouse_x = None
            self.hovered = None
        self.kick()

    def leaveEvent(self, e):
        self.mouse_x = None
        self.hovered = None
        self.kick()

    def mousePressEvent(self, e):
        self.press_item = self._item_at(e.position().x(), e.position().y())

    def mouseReleaseEvent(self, e):
        it = self._item_at(e.position().x(), e.position().y())
        if it is None or it is not self.press_item:
            return
        if e.button() == Qt.RightButton:
            self._menu(it, e.globalPosition().toPoint())
            return
        if it.kind == "start":
            _tap_keys([0x5B])                      # Windows key
        elif it.kind == "status":
            self._status_click(e.position())
        else:
            self._activate(it)

    def _status_click(self, pos):
        for r, what in getattr(self, "_status_hits", []):
            if r.contains(QPointF(pos.x(), r.center().y())):
                if what == "clock":
                    _tap_keys([0x5B, 0x4E])           # Win+N: notifications + calendar
                else:
                    _tap_keys([0x5B, 0x41])           # Win+A: quick settings (Wi-Fi, sound, battery)
                return

    def _activate(self, it: Item):
        fg = int(user32.GetForegroundWindow() or 0)
        if not it.windows:
            self._launch(it)
            return
        hwnds = [h for h, _t in it.windows]
        if fg in hwnds:
            if len(hwnds) == 1:
                user32.ShowWindow(fg, 6)            # SW_MINIMIZE
                return
            it.cycle = (hwnds.index(fg) + 1) % len(hwnds)
        else:
            it.cycle = 0
        focus_window(hwnds[it.cycle])

    def _launch(self, it: Item):
        it.bounce_until = time.monotonic() + 1.4
        self.kick()
        target = it.path
        info = PACKAGED.get(Path(it.path).name.lower())
        if "windowsapps" in it.path.lower() and info:
            target = "shell:AppsFolder\\" + info["aumid"]
        try:
            os.startfile(target)
        except OSError as exc:
            self.ctx.toast("Couldn't open", f"{it.name}: {exc.strerror or exc}", "launch")

    def _menu(self, it: Item, at):
        m = QMenu()
        if it.kind == "status":
            m.addAction("Show Windows taskbar (tray icons)", peek_windows_taskbar)
            m.addAction("Quick settings", lambda: _tap_keys([0x5B, 0x41]))
            m.addAction("Notifications & calendar", lambda: _tap_keys([0x5B, 0x4E]))
            m.addSeparator()
            m.addAction("Show desktop", lambda: _tap_keys([0x5B, 0x44]))
        elif it.kind == "start":
            m.addAction("Search", lambda: _tap_keys([0x5B, 0x53]))
            m.addAction("Settings", lambda: os.startfile("ms-settings:"))
            m.addAction("Task Manager", lambda: subprocess.Popen(["taskmgr.exe"]))
            m.addAction("File Explorer", lambda: subprocess.Popen(["explorer.exe"]))
            m.addSeparator()
            m.addAction("Dock settings", lambda: self.ctx.notch.expand("desktop"))
        else:
            for hwnd, title in it.windows[:12]:
                m.addAction(title[:60] or it.name, lambda h=hwnd: focus_window(h))
            if it.windows:
                m.addSeparator()
            m.addAction("New window" if it.windows else "Open", lambda: self._launch(it))
            if it.pinned:
                m.addAction("Remove from dock", lambda: self._set_pinned(it, False))
            else:
                m.addAction("Keep in dock", lambda: self._set_pinned(it, True))
            if it.windows:
                m.addAction(f"Close {'all windows' if len(it.windows) > 1 else 'window'}",
                            lambda: [user32.PostMessageW(h, 0x0010, 0, 0) for h, _t in it.windows])
        self.hovered = None
        m.exec(at)

    def _rebuild_icons(self):
        _icon_cache.clear()
        self._build_static()
        self.refresh_windows()
        for it in self.items:
            if it.kind == "app":
                it.icon = app_icon(it.path)
        self.kick()

    def _set_pinned(self, it: Item, pinned: bool):
        pins = list(self.ctx.config["dock_pins"])
        if pinned and it.path not in pins:
            pins.append(it.path)
        if not pinned:
            pins = [p for p in pins if p.lower() != it.key]
        it.pinned = pinned
        self.ctx.config.set("dock_pins", pins)

    def _on_config(self, key: str):
        if key == "dock_pins":
            self._build_static()
            self.refresh_windows()
        elif key in ("dock_icon_size", "dock_magnify", "dock_reserve_space", "dock_autohide",
                     "dock_follow_island"):
            self._place()
        elif key == "dock_hide_taskbar":
            if self.ctx.config["dock_hide_taskbar"]:
                hide_windows_taskbar()
            else:
                restore_windows_taskbar()
        self.update()

    def shutdown(self):
        self._unregister_appbar()
        if self.ctx.config["dock_hide_taskbar"]:
            restore_windows_taskbar()


def focus_window(hwnd: int):
    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, 9)                   # SW_RESTORE
    if user32.SetForegroundWindow(hwnd):
        return
    # Windows sometimes refuses; borrowing the foreground window's input queue is the standard workaround.
    kernel32 = ctypes.windll.kernel32
    fg = user32.GetForegroundWindow()
    fg_thread = user32.GetWindowThreadProcessId(fg, None)
    me = kernel32.GetCurrentThreadId()
    user32.AttachThreadInput(me, fg_thread, True)
    user32.BringWindowToTop(wintypes.HWND(hwnd))
    user32.SetForegroundWindow(hwnd)
    user32.AttachThreadInput(me, fg_thread, False)


def _tap_keys(vks: list[int]):
    for vk in vks:
        user32.keybd_event(vk, 0, 0, 0)
    for vk in reversed(vks):
        user32.keybd_event(vk, 0, 2, 0)
