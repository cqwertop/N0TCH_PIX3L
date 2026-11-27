"""Live video wallpaper: plays an .mp4 / .webm / .mkv / .mov behind the desktop icons.

How it works: Windows draws the desktop in a window called Progman. We ask it to split off a separate
wallpaper layer (message 0x052C), then put our video window behind the icon layer (SHELLDLL_DefView):
  Windows 11 24H2+   the layers are children of Progman -> our window becomes a child of Progman, z-ordered
                     between the icons and the static wallpaper.
  older Windows      the icons live in a top-level WorkerW and the WorkerW right after it is the wallpaper
                     layer -> our window becomes a child of that WorkerW.
Stopping restores the normal wallpaper. Playback pauses during full-screen apps and on battery (optional),
so it costs nothing while you can't see it. Uses hardware video decoding through Qt Multimedia.
"""

import ctypes
import hashlib
import logging
import os
from ctypes import wintypes
from pathlib import Path

from PySide6.QtCore import QObject, QSize, Qt, QTimer, QUrl, Signal

# Software decoding: same CPU for a wallpaper-sized loop, ~20 MB less memory than the GPU decoder's buffers.
os.environ.setdefault("QT_FFMPEG_DECODING_HW_DEVICE_TYPES", "none")
from PySide6.QtGui import QGuiApplication, QImage
from PySide6.QtWidgets import QWidget, QVBoxLayout

# Qt Multimedia (FFmpeg, ~40 MB) is only loaded once a live wallpaper is actually used.

from . import services, store

log = logging.getLogger("n0tch.wallpaper")
u = ctypes.windll.user32
u.FindWindowW.restype = wintypes.HWND
u.FindWindowExW.restype = wintypes.HWND
u.FindWindowExW.argtypes = [wintypes.HWND, wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR]
u.SetParent.restype = wintypes.HWND
u.SetParent.argtypes = [wintypes.HWND, wintypes.HWND]
u.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                           ctypes.c_uint]
u.GetWindowLongPtrW.restype = ctypes.c_ssize_t
u.GetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int]
u.SetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t]
u.SendMessageTimeoutW.argtypes = [wintypes.HWND, ctypes.c_uint, wintypes.WPARAM, wintypes.LPARAM, ctypes.c_uint,
                                  ctypes.c_uint, ctypes.POINTER(ctypes.c_size_t)]

VIDEO_FILTER = "Videos (*.mp4 *.webm *.mkv *.mov *.avi *.m4v *.wmv)"
VIDEO_EXT = {".mp4", ".webm", ".mkv", ".mov", ".avi", ".m4v", ".wmv"}
THUMBS = store.DATA_DIR / "wallpaper_thumbs"
SWP_NOACTIVATE, SWP_NOMOVE, SWP_NOSIZE, SWP_SHOWWINDOW = 0x10, 0x2, 0x1, 0x40


def _desktop_layers():
    """Returns (parent, insert_after) for the wallpaper window, or (None, None)."""
    progman = u.FindWindowW("Progman", None)
    if not progman:
        return None, None
    res = ctypes.c_size_t()
    u.SendMessageTimeoutW(progman, 0x052C, 0xD, 0x1, 0, 1000, ctypes.byref(res))
    u.SendMessageTimeoutW(progman, 0x052C, 0, 0, 0, 1000, ctypes.byref(res))
    defview = u.FindWindowExW(progman, None, "SHELLDLL_DefView", None)
    if defview:  # Windows 11 24H2 and newer
        return progman, defview
    found = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def cb(hwnd, _):
        if u.FindWindowExW(hwnd, None, "SHELLDLL_DefView", None):
            found.append(u.FindWindowExW(None, hwnd, "WorkerW", None))
        return True

    u.EnumWindows(cb, 0)
    return (found[0], None) if found and found[0] else (None, None)


def refresh_static_wallpaper():
    buf = ctypes.create_unicode_buffer(520)
    u.SystemParametersInfoW(0x73, 520, buf, 0)        # SPI_GETDESKWALLPAPER
    u.SystemParametersInfoW(0x14, 0, buf, 0x2)        # SPI_SETDESKWALLPAPER, send change -> repaints


class VideoLayer(QWidget):
    """One screen's video, embedded in the desktop."""

    def __init__(self, screen):
        from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer
        from PySide6.QtMultimediaWidgets import QVideoWidget

        super().__init__(None, Qt.FramelessWindowHint | Qt.Tool | Qt.WindowDoesNotAcceptFocus)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setStyleSheet("background: black;")
        self.screen_ = screen
        self.video = QVideoWidget(self)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(self.video)
        self.player = QMediaPlayer(self)
        self.audio = QAudioOutput(self)
        self.player.setAudioOutput(self.audio)
        self.player.setVideoOutput(self.video)
        self.player.setLoops(QMediaPlayer.Loops.Infinite)
        self.setGeometry(screen.geometry())

    def attach(self) -> bool:
        self.show()
        parent, after = _desktop_layers()
        if not parent:
            log.warning("Couldn't find the desktop wallpaper layer.")
            return False
        hwnd = int(self.winId())
        style = u.GetWindowLongPtrW(hwnd, -16)
        u.SetWindowLongPtrW(hwnd, -16, (style & ~0x80000000 & ~0x00C00000) | 0x40000000)   # WS_CHILD
        ex = u.GetWindowLongPtrW(hwnd, -20)
        u.SetWindowLongPtrW(hwnd, -20, (ex & ~0x80 & ~0x08000000))
        u.SetParent(hwnd, parent)
        # child coordinates are relative to the virtual screen (top-left of all monitors), in physical pixels
        dpr = self.screen_.devicePixelRatio()
        g = self.screen_.geometry()
        vx, vy = u.GetSystemMetrics(76), u.GetSystemMetrics(77)
        x, y = int(g.x() * dpr) - vx, int(g.y() * dpr) - vy
        w, h = int(g.width() * dpr), int(g.height() * dpr)
        u.SetWindowPos(hwnd, after, x, y, w, h, SWP_NOACTIVATE | SWP_SHOWWINDOW)
        if after:  # 24H2: keep the static wallpaper layer behind us
            worker = u.FindWindowExW(parent, None, "WorkerW", None)
            if worker:
                u.SetWindowPos(worker, wintypes.HWND(hwnd), 0, 0, 0, 0, SWP_NOACTIVATE | SWP_NOMOVE | SWP_NOSIZE)
        return True


class WallpaperEngine(QObject):
    changed = Signal()

    def __init__(self, ctx):
        super().__init__()
        self.ctx = ctx
        self.config = ctx.config
        self.layers: list[VideoLayer] = []
        self.paused_by: str = ""     # "", "user", "fullscreen", "battery"
        self._thumbers: list = []
        self._watch = QTimer(self, interval=1500, timeout=self._auto_pause)
        self._unload_timer = QTimer(self, singleShot=True, interval=20_000, timeout=self._unload)
        self.config.changed.connect(self._on_config)
        if self.config["wallpaper_enabled"] and Path(self.config["wallpaper_path"]).is_file():
            QTimer.singleShot(1200, self.start)

    # ------------------------------------------------------------------ library
    @property
    def library(self) -> list[str]:
        return [p for p in self.config["wallpaper_library"] if Path(p).is_file()]

    def import_files(self, paths: list[str]) -> int:
        lib = list(self.config["wallpaper_library"])
        added = 0
        for p in paths:
            if Path(p).suffix.lower() in VIDEO_EXT and p not in lib:
                lib.append(p)
                added += 1
                self.make_thumbnail(p)
        self.config.set("wallpaper_library", lib)
        return added

    def remove(self, path: str):
        self.config.set("wallpaper_library", [p for p in self.config["wallpaper_library"] if p != path])
        if self.config["wallpaper_path"] == path:
            self.stop()

    @staticmethod
    def thumb_path(path: str) -> Path:
        return THUMBS / (hashlib.sha1(path.lower().encode()).hexdigest()[:16] + ".jpg")

    def make_thumbnail(self, path: str):
        """Grab one frame from about a second in, using a throwaway muted player."""
        from PySide6.QtMultimedia import QMediaPlayer, QVideoSink

        out = self.thumb_path(path)
        if out.exists():
            return
        THUMBS.mkdir(parents=True, exist_ok=True)
        player = QMediaPlayer(self)
        sink = QVideoSink(self)
        player.setVideoSink(sink)
        state = {"done": False}

        def frame(f):
            if state["done"] or not f.isValid() or player.position() < 500:
                return
            state["done"] = True
            img = f.toImage()
            if not img.isNull():
                img.scaled(QSize(320, 180), Qt.KeepAspectRatioByExpanding, Qt.SmoothTransformation).save(str(out),
                                                                                                         "JPG", 85)
            QTimer.singleShot(0, finish)

        def finish():
            player.stop()
            player.deleteLater()
            sink.deleteLater()
            if (player, sink) in self._thumbers:
                self._thumbers.remove((player, sink))
            self.changed.emit()

        sink.videoFrameChanged.connect(frame)
        player.setSource(QUrl.fromLocalFile(path))
        player.setPlaybackRate(4.0)
        player.play()
        self._thumbers.append((player, sink))
        QTimer.singleShot(8000, lambda: None if state["done"] else finish())

    # ------------------------------------------------------------------ playback
    @property
    def running(self) -> bool:
        return bool(self.layers)

    def set_wallpaper(self, path: str):
        self.config.set("wallpaper_path", path)
        self.config.set("wallpaper_enabled", True)
        self.start()

    def start(self):
        self.stop(restore=False)
        path = self.config["wallpaper_path"]
        if not Path(path).is_file():
            return
        screens = QGuiApplication.screens() if self.config["wallpaper_all_screens"] else [
            QGuiApplication.primaryScreen()]
        for i, screen in enumerate(screens):
            layer = VideoLayer(screen)
            layer.player.setSource(QUrl.fromLocalFile(path))
            layer.audio.setMuted(self.config["wallpaper_muted"] or i > 0)   # only one screen ever plays sound
            layer.audio.setVolume(self.config["wallpaper_volume"] / 100)
            layer.player.setPlaybackRate(self.config["wallpaper_speed"])
            self._apply_fit(layer)
            if not layer.attach():
                layer.deleteLater()
                self.ctx.toast("Live wallpaper", "Couldn't reach the desktop layer on this Windows version", "desktop")
                self.stop()
                return
            layer.player.play()
            self.layers.append(layer)
        self.paused_by = ""
        self._watch.start()
        self.changed.emit()

    def stop(self, restore: bool = True):
        self._watch.stop()
        for layer in self.layers:
            layer.player.stop()
            layer.setParent(None)
            layer.close()
            layer.deleteLater()
        had = bool(self.layers)
        self.layers = []
        if restore and had:
            refresh_static_wallpaper()
        self.changed.emit()

    def disable(self):
        self.config.set("wallpaper_enabled", False)
        self.stop()

    def toggle_pause(self):
        if not self.layers:
            return
        if self.paused_by:
            self._resume()
        else:
            self._pause("user")

    def _pause(self, why: str):
        self.paused_by = why
        for layer in self.layers:
            layer.player.pause()
        if why != "user":
            # covered by a full-screen window: after a while, drop the decoder and its frame buffers
            self._unload_timer.start()
        self.changed.emit()

    def _unload(self):
        if self.paused_by and self.paused_by != "user":
            for layer in self.layers:
                layer.position = layer.player.position()
                layer.player.stop()
                layer.player.setSource(QUrl())
                layer.unloaded = True
            from .app import trim_memory

            QTimer.singleShot(500, trim_memory)

    def _resume(self):
        self.paused_by = ""
        self._unload_timer.stop()
        for layer in self.layers:
            if getattr(layer, "unloaded", False):
                layer.unloaded = False
                layer.player.setSource(QUrl.fromLocalFile(self.config["wallpaper_path"]))
                layer.player.setPosition(getattr(layer, "position", 0))
            layer.player.play()
        self.changed.emit()

    def _auto_pause(self):
        if not self.layers or self.paused_by == "user":
            return
        why = ""
        if self.config["wallpaper_pause_fullscreen"] and services.foreground_is_fullscreen(0):
            why = "fullscreen"
        bat = (self.ctx.system.state or {}).get("battery")
        if self.config["wallpaper_pause_battery"] and bat and not bat["plugged"]:
            why = "battery"
        if why and not self.paused_by:
            self._pause(why)
        elif not why and self.paused_by:
            self._resume()

    def _apply_fit(self, layer: VideoLayer):
        mode = {"fill": Qt.KeepAspectRatioByExpanding, "fit": Qt.KeepAspectRatio,
                "stretch": Qt.IgnoreAspectRatio}.get(self.config["wallpaper_fit"], Qt.KeepAspectRatioByExpanding)
        layer.video.setAspectRatioMode(mode)

    def _on_config(self, key: str):
        if not self.layers:
            return
        if key in ("wallpaper_muted", "wallpaper_volume"):
            for i, layer in enumerate(self.layers):
                layer.audio.setMuted(self.config["wallpaper_muted"] or i > 0)
                layer.audio.setVolume(self.config["wallpaper_volume"] / 100)
        elif key == "wallpaper_speed":
            for layer in self.layers:
                layer.player.setPlaybackRate(self.config["wallpaper_speed"])
        elif key == "wallpaper_fit":
            for layer in self.layers:
                self._apply_fit(layer)
        elif key == "wallpaper_all_screens":
            self.start()
