"""The notch itself: a window glued to the top-centre of the screen that morphs between
  collapsed  a slim pill with live activities (now playing + visualizer, timers, KAIRO, the clock)
  peek       a short drop-down for alerts (timer done, volume, charger, KAIRO announcements)
  expanded   the full panel with every tab
"""

import ctypes
import datetime as dt
import logging
import logging.handlers
import math
import random
import sys
import time
from ctypes import wintypes
from pathlib import Path

from PySide6.QtCore import QEasingCurve, QPointF, QPropertyAnimation, QRect, QRectF, QSize, Qt, QTimer
from PySide6.QtGui import QAction, QColor, QCursor, QFont, QFontMetrics, QGuiApplication, QIcon, QImage, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (QApplication, QHBoxLayout, QLineEdit, QMenu, QPlainTextEdit, QStackedWidget,
                               QSystemTrayIcon, QToolButton, QVBoxLayout, QWidget)

from . import panels, services, store, theme
from .jarvis_link import JarvisLink
from .wallpaper import WallpaperEngine

log = logging.getLogger("n0tch")
FLARE = 9
VERSION = "1.0.0"


class Context:
    """Shared services, handed to every panel."""

    def __init__(self, app: QApplication, notch: "Notch"):
        self.config = store.Config()
        self.notch = notch
        self.media = services.MediaService()
        self.audio = services.AudioService()
        self.bright = services.BrightnessService()
        self.system = services.SystemService()
        self.weather = services.WeatherService(self.config)
        self.clip = services.ClipboardHistory(app.clipboard())
        self.tasks = services.TaskService()
        self.apps = services.AppIndex()
        self.phone = services.PhoneShare()
        self.jarvis = JarvisLink(self.config)
        self.wallpaper = WallpaperEngine(self)
        self.dock = None

    @property
    def accent(self) -> str:
        return self.config["accent"]

    def toast(self, title: str, message: str = "", icon: str = "bolt", sound: str | None = None):
        self.notch.toast(title, message, icon, sound)


TABS = [("home", "Home"), ("clip", "Clipboard"), ("shelf", "File shelf"), ("tasks", "Timers, reminders & to-dos"),
        ("notes", "Notes"), ("launch", "Launcher & quick actions"), ("system", "System"),
        ("jarvis", "KAIRO"), ("desktop", "Live wallpaper & dock"), ("settings", "Settings")]


class Notch(QWidget):
    def __init__(self, app: QApplication):
        super().__init__(None, Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool)
        self.app = app
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setAcceptDrops(True)
        self.setWindowTitle("N0TCH_PIX3L")
        self.mode = "collapsed"
        self.pinned = False
        self.pinned_until_leave = False
        self.engaged = False          # the user clicked inside: stay open until they click elsewhere
        self.toasts: list[dict] = []
        self.current_toast: dict | None = None
        self.bars = [0.0] * 5
        self.t = 0
        self._art_cache = (None, None)
        self._last_battery = None
        self._fullscreen_hidden = False
        self.revealed = not self.ctx_autohide_default()
        self._last_in_zone = 0.0
        self.panels: dict[str, QWidget] = {}
        self.stack = None
        self.tab_buttons: dict = {}

        self.ctx = Context(app, self)
        c = self.ctx.config
        app.setStyleSheet(theme.stylesheet(c["accent"]))
        c.changed.connect(self._on_config)

        self.expanded = QWidget(self)
        self.expanded.setObjectName("expanded")
        self.expanded.hide()
        from PySide6.QtWidgets import QGraphicsOpacityEffect

        self._fx = QGraphicsOpacityEffect(self.expanded)
        self._fx.setOpacity(0.0)
        self.expanded.setGraphicsEffect(self._fx)
        self.fade = QPropertyAnimation(self._fx, b"opacity", self)
        # tabs are freed after the island has been closed for a while, and rebuilt when it next opens
        self.release_timer = QTimer(self, singleShot=True, interval=45_000, timeout=self._release_expanded)

        self.anim = QPropertyAnimation(self, b"geometry", self)
        self.open_timer = QTimer(self, singleShot=True, timeout=self.expand)
        self.close_timer = QTimer(self, singleShot=True, timeout=self._auto_collapse)
        self.toast_timer = QTimer(self, singleShot=True, timeout=self._next_toast)
        self.frame_timer = QTimer(self, interval=33, timeout=self._frame)
        self.frame_timer.start()
        self.fs_timer = QTimer(self, interval=1000, timeout=self._check_fullscreen)
        self.fs_timer.start()
        self.reveal_timer = QTimer(self, interval=50, timeout=self._watch_top_edge)
        self.reveal_timer.start()

        x = self.ctx
        x.tasks.fired.connect(lambda title, msg: self.toast(title, msg, "tasks", "alarm", secs=8))
        x.audio.volume_changed.connect(self._on_volume)
        x.system.updated.connect(self._on_system)
        x.media.updated.connect(lambda m: self.update())
        x.jarvis.announce.connect(self._on_announce)
        x.jarvis.reply.connect(self._on_jarvis_reply)
        x.jarvis.state_changed.connect(lambda s, d: self.update())
        x.jarvis.found_changed.connect(self._on_jarvis_found)
        app.applicationStateChanged.connect(self._on_app_state)

        self.setGeometry(self._rect_for("collapsed"))
        self._build_tray()

    # ================================================================== layout
    @property
    def island(self) -> bool:
        return self.ctx.config["shape"] == "island"

    @property
    def flare(self) -> int:
        return 0 if self.island else FLARE

    def _screen(self):
        screens = QGuiApplication.screens()
        idx = self.ctx.config["screen"]
        return screens[idx] if 0 <= idx < len(screens) else QGuiApplication.primaryScreen()

    def _size_for(self, mode: str) -> QSize:
        c = self.ctx.config
        if mode == "expanded":
            return QSize(c["expanded_width"], c["expanded_height"])
        if mode == "peek":
            return QSize(470, 78)
        w = c["collapsed_width"] - (40 if self.island else 0)
        live = self.live()
        if live == "media":
            w = max(w, 340)
        elif live in ("timer", "jarvis"):
            w = max(w, 300)
        return QSize(w, c["collapsed_height"])

    @staticmethod
    def ctx_autohide_default() -> bool:
        return store.Config().get("island_autohide", True)

    @property
    def autohide(self) -> bool:
        return bool(self.ctx.config["island_autohide"])

    @property
    def showing(self) -> bool:
        """Is the island on screen (revealed, peeking with an alert, or open)?"""
        return self.mode != "collapsed" or self.revealed or not self.autohide

    def _rect_for(self, mode: str) -> QRect:
        size = self._size_for(mode)
        g = self._screen().geometry()
        top = g.y() + (self.ctx.config["island_gap"] if self.island else 0)
        if mode == "collapsed" and self.autohide and not self.revealed:
            top = g.y() - size.height() - 12   # tucked away above the screen
        return QRect(g.x() + (g.width() - size.width()) // 2, top, size.width(), size.height())

    def _animate_to(self, mode: str):
        target = self._rect_for(mode)
        if self.anim.state() == QPropertyAnimation.Running and self.anim.endValue() == target:
            return
        self.anim.stop()
        growing = target.width() * target.height() > self.width() * self.height()
        self.anim.setDuration(520 if growing else 360)
        curve = QEasingCurve(QEasingCurve.OutBack if growing else QEasingCurve.OutQuint)
        if growing:
            curve.setOvershoot(0.75)
        self.anim.setEasingCurve(curve)
        self.anim.setStartValue(self.geometry())
        self.anim.setEndValue(target)
        self.anim.start()

    def _build_expanded(self):
        a = self.ctx.accent
        for w in self.expanded.findChildren(QWidget, options=Qt.FindDirectChildrenOnly):
            w.deleteLater()
        old = self.expanded.layout()
        if old is not None:
            QWidget().setLayout(old)  # detach the old layout so a new one can be set
        self.stack = QStackedWidget()
        self.tab_buttons: dict[str, QToolButton] = {}
        tabs = QHBoxLayout()
        tabs.setSpacing(2)
        builders = {
            "home": panels.HomePanel, "clip": panels.ClipPanel, "shelf": panels.ShelfPanel, "tasks": panels.TasksPanel,
            "notes": panels.NotesPanel, "launch": panels.LaunchPanel, "system": panels.SystemPanel,
            "jarvis": panels.JarvisPanel, "desktop": panels.DesktopPanel,
            "settings": panels.SettingsPanel,
        }
        self._builders = builders
        self.panels = {}
        for key, tip in TABS:
            b = QToolButton()
            b.setProperty("tab", True)
            b.setCheckable(True)
            b.setIcon(theme.icon(key, a, 18))
            b.setIconSize(QSize(18, 18))
            b.setToolTip(tip)
            b.setCursor(Qt.PointingHandCursor)
            b.clicked.connect(lambda _=False, k=key: self.show_tab(k))
            self.tab_buttons[key] = b
            tabs.addWidget(b)
        tabs.addStretch(1)
        title = panels.label("N0TCH_PIX3L", dim=True)
        title.setStyleSheet(f"font-weight:bold; letter-spacing:2px; color:{theme.DIM};")
        tabs.addWidget(title)
        self.pin_btn = QToolButton()
        self.pin_btn.setProperty("tab", True)
        self.pin_btn.setCheckable(True)
        self.pin_btn.setChecked(self.pinned)
        self.pin_btn.setIcon(theme.icon("pin", a, 16))
        self.pin_btn.setToolTip("Keep the notch open")
        self.pin_btn.toggled.connect(lambda v: setattr(self, "pinned", v))
        tabs.addWidget(self.pin_btn)
        lay = QVBoxLayout(self.expanded)
        lay.setContentsMargins(16, 8, 16, 14)
        lay.setSpacing(8)
        lay.addLayout(tabs)
        lay.addWidget(self.stack, 1)
        self.tab_buttons["jarvis"].setVisible(self.ctx.jarvis.found)
        self.show_tab(getattr(self, "_tab", "home"))
        self._place_expanded()

    def _fade_content(self, to: float, ms: int, delay: int = 0):
        """Content fades in just after the island starts growing, like macOS's morph."""
        self.fade.stop()
        self._fx.setOpacity(0.0 if to else self._fx.opacity())

        def go():
            self.fade.setDuration(ms)
            self.fade.setEasingCurve(QEasingCurve.OutCubic)
            self.fade.setStartValue(self._fx.opacity())
            self.fade.setEndValue(to)
            self.fade.start()

        QTimer.singleShot(delay, go) if delay else go()

    def _place_expanded(self):
        s = self._size_for("expanded")
        self.expanded.setGeometry(self.flare, 0, s.width() - 2 * self.flare, s.height())

    def _ensure_expanded(self):
        if self.stack is None:
            self._build_expanded()

    def _release_expanded(self):
        """Free every tab while the island is closed: they're rebuilt in a few ms when it next opens."""
        if self.mode == "expanded" or self.stack is None:
            return
        for w in self.panels.values():
            t = getattr(w, "_save_timer", None)
            if t is not None and t.isActive():   # don't lose a note that was typed a moment ago
                t.stop()
                w._save()
        for w in self.expanded.findChildren(QWidget, options=Qt.FindDirectChildrenOnly):
            w.setParent(None)
            w.deleteLater()
        old = self.expanded.layout()
        if old is not None:
            QWidget().setLayout(old)
        self.panels = {}
        self.stack = None
        self.tab_buttons = {}
        from PySide6.QtGui import QPixmapCache

        QPixmapCache.clear()
        QTimer.singleShot(400, trim_memory)

    def panel(self, key: str) -> QWidget:
        """Tabs are built on first use, so unused features cost no memory."""
        self._ensure_expanded()
        if key not in self.panels:
            w = self._builders[key](self.ctx)
            self.panels[key] = w
            self.stack.addWidget(w)
        return self.panels[key]

    def show_tab(self, key: str):
        self._ensure_expanded()
        if key == "jarvis" and not self.ctx.jarvis.found:
            key = "home"
        changed = getattr(self, "_tab", None) != key
        self._tab = key
        self.stack.setCurrentWidget(self.panel(key))
        if changed and self.mode == "expanded" and hasattr(self, "_fx"):
            self._fade_content(1.0, 180)
        for k, b in self.tab_buttons.items():
            b.setChecked(k == key)

    # ================================================================== state changes
    def expand(self, tab: str | None = None):
        self.release_timer.stop()
        self._ensure_expanded()
        self.wake()
        self.open_timer.stop()
        self.close_timer.stop()
        self.toast_timer.stop()
        self.current_toast = None
        if tab:
            self.show_tab(tab)
        if self.mode != "expanded":
            self.mode = "expanded"
            self._place_expanded()
            self.expanded.show()
            self._animate_to("expanded")
            self._fade_content(1.0, 260, delay=90)
        self.update()

    def collapse(self):
        self.open_timer.stop()
        self.close_timer.stop()
        self._last_in_zone = time.monotonic()
        self.engaged = False
        self.pinned_until_leave = False
        if self.mode == "expanded":
            self.mode = "collapsed"
            self.release_timer.start()
            self._fx.setOpacity(0.0)
            self.expanded.hide()
            self._animate_to("collapsed")
            if self.isActiveWindow():
                # hand keyboard focus back to whatever was in front before
                self.clearFocus()
        if self.toasts and not self.current_toast:
            QTimer.singleShot(300, self._next_toast)
        self.update()

    def _auto_collapse(self):
        if self.pinned or self.pinned_until_leave and self.underMouse():
            return
        if self.underMouse():
            return
        if self.engaged and self.isActiveWindow():
            return
        self.collapse()

    def toggle(self, tab: str | None = None):
        if self.mode == "expanded" and (tab is None or self._tab == tab):
            self.collapse()
        else:
            self.expand(tab)

    def open_with_command_bar(self):
        self.revealed = True
        self.expand("launch")
        self.engaged = True
        self.raise_()
        self.activateWindow()
        _force_foreground(int(self.winId()))
        QTimer.singleShot(60, self.panel("launch").focus_bar)

    def ask_jarvis(self, text: str):
        if not self.ctx.jarvis.found:
            self.toast("KAIRO isn't installed", "Install KAIRO to use it from the notch", "jarvis")
            return
        self.expand("jarvis")
        self.panel("jarvis").ask(text)

    # ================================================================== mouse / keyboard
    def enterEvent(self, e):
        self.close_timer.stop()
        if self.mode != "expanded":
            self.open_timer.start(self.ctx.config["open_delay_ms"])

    def leaveEvent(self, e):
        self.open_timer.stop()
        self.pinned_until_leave = False
        if self.mode == "expanded":
            self.close_timer.start(self.ctx.config["close_delay_ms"])

    def mousePressEvent(self, e):
        if self.mode != "expanded":
            self.expand()
        self.engaged = True
        self.activateWindow()

    def keyPressEvent(self, e):
        if e.key() == Qt.Key_Escape:
            self.collapse()
            return
        if e.modifiers() & Qt.ControlModifier and Qt.Key_1 <= e.key() <= Qt.Key_9:
            if not self.tab_buttons:
                return
            visible = [k for k, _ in TABS if self.tab_buttons[k].isVisible()]
            i = e.key() - Qt.Key_1
            if i < len(visible):
                self.show_tab(visible[i])
            return
        super().keyPressEvent(e)

    def _on_app_state(self, state):
        if state != Qt.ApplicationActive and self.mode == "expanded" and self.engaged and not self.pinned:
            self.engaged = False
            if not self.underMouse():
                self.collapse()

    # drag files onto the notch -> file shelf
    def dragEnterEvent(self, e):
        if e.mimeData().hasUrls():
            e.acceptProposedAction()
            self.expand("shelf")

    def dragMoveEvent(self, e):
        if e.mimeData().hasUrls():
            e.acceptProposedAction()

    def dropEvent(self, e):
        files = [u.toLocalFile() for u in e.mimeData().urls() if u.isLocalFile()]
        if files:
            self.panel("shelf").add(files)
            self.show_tab("shelf")
            e.acceptProposedAction()
            services.play_jingle("pop", self.ctx.config["sounds"])

    # ================================================================== toasts (peek)
    def toast(self, *a, **k):
        self.wake()
        return self._toast(*a, **k)

    def _toast(self, title: str, message: str = "", icon: str = "bolt", sound: str | None = None, secs: float = 3.5,
              kind: str = "toast", value: int = 0):
        if sound:
            services.play_jingle(sound, self.ctx.config["sounds"])
        item = {"title": title, "message": message, "icon": icon, "secs": secs, "kind": kind, "value": value}
        if kind == "volume":
            # volume updates replace each other instead of queueing up
            self.toasts = [t for t in self.toasts if t["kind"] != "volume"]
            if self.current_toast and self.current_toast["kind"] == "volume":
                self.current_toast = item
                self.toast_timer.start(int(secs * 1000))
                self.update()
                return
        self.toasts.append(item)
        if not self.current_toast and self.mode != "expanded":
            self._next_toast()

    def _next_toast(self):
        if self.mode == "expanded":
            self.current_toast = None
            return
        if not self.toasts:
            self.current_toast = None
            if self.mode == "peek":
                self.mode = "collapsed"
                self._animate_to("collapsed")
            self.update()
            return
        self.current_toast = self.toasts.pop(0)
        self.mode = "peek"
        self._animate_to("peek")
        self.toast_timer.start(int(self.current_toast["secs"] * 1000))
        self.update()

    def _on_volume(self, percent: int, muted: bool):
        if self.mode != "expanded":
            self.toast("Muted" if muted else "Volume", "", "bolt", secs=1.6, kind="volume", value=0 if muted else percent)

    def _on_system(self, s: dict):
        b = s.get("battery")
        if not b:
            return
        prev = self._last_battery
        self._last_battery = b
        if prev is None:
            return
        if b["plugged"] and not prev["plugged"]:
            self.toast("Charging", f"{b['percent']}%", "battery", "pop")
        elif not b["plugged"] and prev["plugged"]:
            self.toast("On battery", f"{b['percent']}%", "battery")
        elif not b["plugged"] and b["percent"] <= 15 < prev["percent"]:
            self.toast("Battery low", f"{b['percent']}% left - plug in soon", "battery", "error", secs=6)

    def _on_announce(self, text: str):
        if text.lower().startswith(("reminder", "timer")) or "timer is up" in text.lower():
            self.toast("KAIRO", text, "tasks", "alarm", secs=12)   # a finished timer should really ring
        else:
            self.toast("KAIRO", text, "jarvis", "pop", secs=7)

    def _on_jarvis_reply(self, _id: str, text: str):
        if self.mode != "expanded" and text:
            self.toast("KAIRO", text, "jarvis", secs=min(4 + len(text) / 25, 12))

    def _on_jarvis_found(self, found: bool):
        if "jarvis" in self.tab_buttons:
            self.tab_buttons["jarvis"].setVisible(found)
        if found:
            self.toast("KAIRO detected", "The KAIRO tab is now in the notch", "jarvis", "done")
        elif getattr(self, "_tab", "") == "jarvis":
            self.show_tab("home")

    # ================================================================== live activities (collapsed)
    def live(self) -> str:
        j = self.ctx.jarvis
        if j.state in ("listening", "thinking", "speaking"):
            return "jarvis"
        if self.ctx.tasks.soonest():
            return "timer"
        if self.ctx.media.state.get("active") and self.ctx.media.state.get("playing"):
            return "media"
        return "idle"

    @property
    def tucked(self) -> bool:
        return (self.autohide and not self.revealed and self.mode == "collapsed" and not self.toasts
                and self.anim.state() != QPropertyAnimation.Running)

    def wake(self):
        if not self.frame_timer.isActive():
            self.frame_timer.start()

    def _frame(self):
        if self.tucked:
            self.frame_timer.stop()   # nothing to draw off-screen; reveal()/toast()/expand() wake it
            return
        self.t += 1
        if self.mode == "collapsed":
            if self.anim.state() != QPropertyAnimation.Running:
                target = self._rect_for("collapsed")
                if target.width() != self.width():
                    self._animate_to("collapsed")
            live = self.live()
            if live == "media" and self.ctx.config["visualizer"]:
                peak = self.ctx.audio.peak()
                for i in range(len(self.bars)):
                    target = min(1.0, peak * (0.55 + 0.9 * random.random()) * 1.6)
                    self.bars[i] += (target - self.bars[i]) * 0.45
                self.update()
            elif self.t % 5 == 0 or live in ("jarvis",):
                self.update()
        elif self.mode == "peek" and self.t % 4 == 0:
            self.update()

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setRenderHint(QPainter.TextAntialiasing)
        w, h = self.width(), self.height()
        if self.island:
            from PySide6.QtGui import QPainterPath

            radius = 30 if self.mode == "expanded" else h / 2 if self.mode == "collapsed" else 28
            path = QPainterPath()
            path.addRoundedRect(QRectF(0.5, 0.5, w - 1, h - 1), radius, radius)
        else:
            radius = 26 if self.mode == "expanded" else (22 if self.mode == "peek" else min(16, h / 2))
            path = theme.notch_path(w, h, radius, self.flare)
        p.fillPath(path, QColor(theme.BG))
        if self.mode != "collapsed" or self.island:
            p.setPen(QPen(QColor(255, 255, 255, 26 if self.island else 22), 1))
            p.drawPath(path)
        if self.mode == "expanded" or (self.anim.state() == QPropertyAnimation.Running and self.expanded.isVisible()):
            p.end()
            return
        if self.mode == "peek" and self.current_toast:
            self._paint_toast(p, w, h)
        elif h <= self.ctx.config["collapsed_height"] + 6:
            self._paint_collapsed(p, w, h)
        p.end()

    def _paint_collapsed(self, p: QPainter, w: int, h: int):
        a = self.ctx.accent
        x0, x1 = self.flare + 14, w - self.flare - 14
        cy = h / 2
        live = self.live()
        media = self.ctx.media.state
        p.setFont(theme.font(9, QFont.DemiBold))
        fm = QFontMetrics(p.font())

        # left: album art, KAIRO orb, timer ring
        if live == "media":
            art = self._art_pixmap(media)
            if art:
                p.drawPixmap(int(x0), int(cy - 10), art)
            else:
                p.drawPixmap(int(x0 + 2), int(cy - 8), theme.icon_pixmap("play", a, 16))
        elif live == "jarvis":
            pulse = 0.5 + 0.5 * math.sin(self.t * 0.3)
            c = QColor(panels.ArcReactor.COLORS.get(self.ctx.jarvis.state, a))
            glow = QColor(c)
            glow.setAlpha(int(60 * pulse))
            p.setPen(Qt.NoPen)
            p.setBrush(glow)
            p.drawEllipse(QPointF(x0 + 9, cy), 10, 10)
            p.setPen(QPen(c, 1.6))
            p.setBrush(Qt.NoBrush)
            p.drawEllipse(QPointF(x0 + 9, cy), 7, 7)
            c.setAlpha(int(150 + 105 * pulse))
            p.setBrush(c)
            p.setPen(Qt.NoPen)
            p.drawEllipse(QPointF(x0 + 9, cy), 3, 3)
        elif live == "timer":
            t = self.ctx.tasks.soonest()
            frac = self.ctx.tasks.remaining(t) / max(t.get("total", 1), 1)
            ring = QRectF(x0 + 2, cy - 7, 14, 14)
            p.setPen(QPen(QColor(255, 255, 255, 40), 2.2))
            p.setBrush(Qt.NoBrush)
            p.drawEllipse(ring)
            p.setPen(QPen(QColor(a), 2.2, Qt.SolidLine, Qt.RoundCap))
            p.drawArc(ring, 90 * 16, int(frac * 360 * 16))

        # right: visualizer / battery / date
        right_w = 0
        if live == "media" and self.ctx.config["visualizer"]:
            bw, gap = 3, 2.5
            right_w = len(self.bars) * (bw + gap)
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(a))
            for i, v in enumerate(self.bars):
                bh = max(3.0, v * (h - 16))
                p.drawRoundedRect(QRectF(x1 - right_w + i * (bw + gap), cy - bh / 2, bw, bh), 1.5, 1.5)
        else:
            b = (self.ctx.system.state or {}).get("battery")
            text = f"{b['percent']}%" if b else dt.datetime.now().strftime("%a %d")
            right_w = fm.horizontalAdvance(text)
            p.setPen(QColor(theme.DIM))
            p.drawText(QRectF(x1 - right_w, 0, right_w, h), Qt.AlignVCenter | Qt.AlignRight, text)
            if b and b["plugged"]:
                p.drawPixmap(int(x1 - right_w - 14), int(cy - 6), theme.icon_pixmap("bolt", "#34D399", 12))
                right_w += 14

        # centre text
        if live == "media":
            text = f"{media['title']}" + (f" — {media['artist']}" if media.get("artist") else "")
        elif live == "jarvis":
            text = {"listening": "Listening…", "thinking": "Thinking…", "speaking": "Speaking…"}[self.ctx.jarvis.state]
        elif live == "timer":
            t = self.ctx.tasks.soonest()
            text = f"{services.fmt_secs(self.ctx.tasks.remaining(t))}  ·  {t['label']}"
        else:
            now = dt.datetime.now()
            text = now.strftime("%I:%M").lstrip("0") + now.strftime(" %p")
        left = x0 + 28
        avail = max(0, x1 - right_w - 10 - left)
        p.setPen(QColor(theme.TEXT))
        p.drawText(QRectF(left, 0, avail, h), Qt.AlignVCenter | Qt.AlignHCenter,
                   fm.elidedText(text, Qt.ElideRight, int(avail)))

    def _art_pixmap(self, media: dict):
        art = media.get("art") or b""
        key = (media.get("title"), len(art))
        if self._art_cache[0] != key:
            img = QImage.fromData(art)
            pm = panels.rounded_pixmap(QPixmap.fromImage(img), 20, 6) if not img.isNull() else None
            self._art_cache = (key, pm)
        return self._art_cache[1]

    def _paint_toast(self, p: QPainter, w: int, h: int):
        t = self.current_toast
        a = self.ctx.accent
        x0 = self.flare + 20
        if h < 50:
            return
        p.setOpacity(max(0.0, min(1.0, (h - 50) / 26)))
        if t["kind"] == "volume":
            name = "mute" if not t["value"] else "volume"
            p.drawPixmap(int(x0), int(h / 2 - 11), theme.icon_pixmap(name, theme.TEXT, 22))
            bx = x0 + 38
            bw = w - bx - self.flare - 70
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(255, 255, 255, 40))
            p.drawRoundedRect(QRectF(bx, h / 2 - 3.5, bw, 7), 3.5, 3.5)
            p.setBrush(QColor(theme.TEXT))
            p.drawRoundedRect(QRectF(bx, h / 2 - 3.5, max(7, bw * t["value"] / 100), 7), 3.5, 3.5)
            p.setFont(theme.font(10, QFont.DemiBold))
            p.setPen(QColor(theme.DIM))
            p.drawText(QRectF(bx + bw + 12, 0, 50, h), Qt.AlignVCenter, f"{t['value']}")
            return
        tile = QRectF(x0, h / 2 - 20, 40, 40)
        p.setPen(Qt.NoPen)
        p.setBrush(theme.with_alpha(a, 45))
        p.drawRoundedRect(tile, 12, 12)
        p.drawPixmap(int(tile.x() + 10), int(tile.y() + 10),
                     theme.icon_pixmap(t["icon"] if t["icon"] in theme.ICONS else "bell", a, 20))
        tx = x0 + 54
        tw = w - tx - self.flare - 18
        p.setFont(theme.font(10, QFont.DemiBold))
        p.setPen(QColor(theme.TEXT))
        fm_t = QFontMetrics(p.font())
        top = h / 2 - (9 if not t["message"] else 19)
        p.drawText(QRectF(tx, top, tw, 18), Qt.AlignLeft | Qt.AlignVCenter,
                   fm_t.elidedText(t["title"], Qt.ElideRight, int(tw)))
        p.setFont(theme.font(9))
        p.setPen(QColor(theme.DIM))
        fm = QFontMetrics(p.font())
        lines = []
        for word in t["message"].split():
            if lines and fm.horizontalAdvance(lines[-1] + " " + word) < tw:
                lines[-1] += " " + word
            else:
                lines.append(word)
        if len(lines) > 2:
            lines = lines[:2]
            lines[1] = fm.elidedText(lines[1] + " …", Qt.ElideRight, int(tw))
        for i, line in enumerate(lines):
            p.drawText(QRectF(tx, top + 19 + i * 16, tw, 16), Qt.AlignLeft | Qt.AlignVCenter, line)

    # ================================================================== misc
    def _watch_top_edge(self):
        """Touch the very top of the screen (centre area) to bring the island down; it tucks away again
        shortly after the mouse leaves. Works over full-screen apps too."""
        if not self.autohide:
            return
        g = self._screen().geometry()
        pos = QCursor.pos()
        half = self.ctx.config["reveal_zone"] / 2
        cx = g.x() + g.width() / 2
        now = time.monotonic()
        in_zone = pos.y() <= g.y() + 1 and abs(pos.x() - cx) <= half
        if self.ctx.config["reveal_from_bottom"]:
            in_zone = in_zone or (pos.y() >= g.y() + g.height() - 2 and abs(pos.x() - cx) <= g.width() * 0.38)
        dock = self.ctx.dock
        on_dock = dock is not None and dock.mouse_x is not None
        if in_zone or self.underMouse() or on_dock or self.mode != "collapsed":
            self._last_in_zone = now
        if in_zone and not self.revealed:
            self.reveal(True)
        elif self.revealed and self.mode == "collapsed" and now - self._last_in_zone > 0.7 and not self.toasts:
            self.reveal(False)

    def reveal(self, on: bool):
        if self.revealed == on:
            return
        self.revealed = on
        if on:
            self._last_in_zone = time.monotonic()
        if on and self._fullscreen_hidden:
            self._fullscreen_hidden = False
            self.show()
        if on:
            self.raise_()
            self.wake()
        if self.mode == "collapsed":
            self._animate_to("collapsed")
        if self.ctx.dock is not None:
            self.ctx.dock.kick()

    def _check_fullscreen(self):
        if self.autohide:
            return  # the island is tucked away anyway, and the top edge can always bring it back
        if not self.ctx.config["hide_in_fullscreen"] or self.mode == "expanded":
            if self._fullscreen_hidden:
                self._fullscreen_hidden = False
                self.show()
            return
        fs = services.foreground_is_fullscreen(int(self.winId()))
        if fs and not self._fullscreen_hidden:
            self._fullscreen_hidden = True
            self.hide()
        elif not fs and self._fullscreen_hidden:
            self._fullscreen_hidden = False
            self.show()

    def _on_config(self, key: str):
        if key == "accent":
            self.app.setStyleSheet(theme.stylesheet(self.ctx.accent))
            if self.stack is not None:
                self._build_expanded()
            self.tray.setIcon(app_icon(self.ctx.accent))
        elif key == "island_autohide":
            self.revealed = not self.autohide
            if self.mode == "collapsed":
                self._animate_to("collapsed")
            if self.ctx.dock is not None:
                self.ctx.dock._place()
        elif key in ("shape", "island_gap"):
            self._place_expanded()
            self.setGeometry(self._rect_for(self.mode if self.mode != "peek" else "collapsed"))
            self.update()
        elif key == "dock_enabled":
            self.set_dock(self.ctx.config["dock_enabled"])
        elif key == "visualizer":
            self.update()

    def set_autostart(self, on: bool):
        if services.is_packaged():
            # an installed (MSIX) app can't use the Run key: Windows manages its startup task in Settings
            services.open_target("ms-settings:startupapps")
            self.toast("Start with Windows", "Turn N0TCH_PIX3L on or off in Startup apps", "settings")
            return
        exe = Path(sys.executable)
        if getattr(sys, "frozen", False):
            cmd = f'"{exe}"'
        else:
            pyw = exe.with_name("pythonw.exe")
            main = Path(__file__).resolve().parent.parent / "n0tch_pix3l.py"
            cmd = f'"{pyw if pyw.exists() else exe}" "{main}"'
        try:
            services.set_autostart(on, cmd)
            self.ctx.config.set("autostart", on)
            self.toast("Start with Windows", "On" if on else "Off", "settings")
        except OSError as exc:
            self.toast("Couldn't change startup", str(exc), "settings")

    def set_dock(self, on: bool):
        from . import dock as dock_mod

        if on and self.ctx.dock is None:
            if self.ctx.config["dock_hide_taskbar"]:
                dock_mod.hide_windows_taskbar()
            self.ctx.dock = dock_mod.Dock(self.ctx)
            self.ctx.dock.show()
        elif not on and self.ctx.dock is not None:
            self.ctx.dock.shutdown()
            self.ctx.dock.close()
            self.ctx.dock.deleteLater()
            self.ctx.dock = None
            dock_mod.restore_windows_taskbar()

    def pick_color(self):
        self._picker = ColorPicker(self.ctx)
        self._picker.show_picker()

    def _build_tray(self):
        self.tray = QSystemTrayIcon(app_icon(self.ctx.accent), self)
        self.tray.setToolTip("N0TCH_PIX3L")
        menu = QMenu()
        menu.addAction("Open notch", lambda: self.expand())
        menu.addAction("Command bar", self.open_with_command_bar)
        menu.addAction("Settings", lambda: self.expand("settings"))
        menu.addSeparator()
        menu.addAction("Quit N0TCH_PIX3L", self.quit_app)
        self.tray.setContextMenu(menu)
        self.tray.activated.connect(lambda r: self.toggle() if r == QSystemTrayIcon.Trigger else None)
        self.tray.show()
        self._tray_menu = menu

    def quit_app(self):
        try:
            self.ctx.phone.stop()
            self.ctx.wallpaper.stop()
            if self.ctx.dock is not None:
                self.ctx.dock.shutdown()
            self.ctx.jarvis.disconnect_bridge()
            services.keep_awake(False)
        finally:
            self.tray.hide()
            self.app.quit()

    # global hotkey
    def register_hotkey(self):
        mods, vk = parse_hotkey(self.ctx.config["hotkey"])
        if not ctypes.windll.user32.RegisterHotKey(int(self.winId()), 1, mods | 0x4000, vk):
            log.warning("Hotkey %s is taken by another app.", self.ctx.config["hotkey"])

    def nativeEvent(self, event_type, message):
        if event_type == b"windows_generic_MSG" or event_type == "windows_generic_MSG":
            msg = wintypes.MSG.from_address(int(message))
            if msg.message == 0x0312 and msg.wParam == 1:  # WM_HOTKEY
                if self._fullscreen_hidden:
                    self._fullscreen_hidden = False
                    self.show()
                if self.mode == "expanded" and self.engaged:
                    self.collapse()
                else:
                    self.open_with_command_bar()
                return True, 0
        return False, 0


class ColorPicker(QWidget):
    """Full-screen eyedropper: shows a frozen screenshot with a magnifier; click to copy the colour's hex."""

    def __init__(self, ctx):
        super().__init__(None, Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool)
        self.ctx = ctx
        screen = QGuiApplication.screenAt(QCursor.pos()) or QGuiApplication.primaryScreen()
        self.setGeometry(screen.geometry())
        self.shot = screen.grabWindow(0)
        self.img = self.shot.toImage()
        self.ratio = self.shot.devicePixelRatio()
        self.setCursor(Qt.CrossCursor)
        self.setMouseTracking(True)
        self.pos_ = QPointF(0, 0)

    def show_picker(self):
        self.showFullScreen()
        self.activateWindow()
        self.setFocus()

    def _color_at(self, pt: QPointF) -> QColor:
        x = int(pt.x() * self.ratio)
        y = int(pt.y() * self.ratio)
        x = max(0, min(x, self.img.width() - 1))
        y = max(0, min(y, self.img.height() - 1))
        return self.img.pixelColor(x, y)

    def mouseMoveEvent(self, e):
        self.pos_ = e.position()
        self.update()

    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton:
            c = self._color_at(e.position())
            hexv = c.name().upper()
            QGuiApplication.clipboard().setText(hexv)
            self.ctx.toast("Color copied", f"{hexv}  ·  rgb({c.red()}, {c.green()}, {c.blue()})", "eye", "pop")
        self.close()

    def keyPressEvent(self, e):
        if e.key() == Qt.Key_Escape:
            self.close()

    def paintEvent(self, e):
        p = QPainter(self)
        p.drawPixmap(self.rect(), self.shot)
        mx, my = self.pos_.x(), self.pos_.y()
        zoom, cells = 12, 11
        size = zoom * cells
        ox = mx + 24 if mx + 24 + size < self.width() else mx - 24 - size
        oy = my + 24 if my + 24 + size + 30 < self.height() else my - 24 - size - 30
        p.setPen(Qt.NoPen)
        for i in range(cells):
            for j in range(cells):
                c = self._color_at(QPointF(mx + (i - cells // 2) / self.ratio, my + (j - cells // 2) / self.ratio))
                p.setBrush(c)
                p.drawRect(QRectF(ox + i * zoom, oy + j * zoom, zoom, zoom))
        p.setBrush(Qt.NoBrush)
        p.setPen(QPen(QColor(self.ctx.accent), 2))
        p.drawRect(QRectF(ox, oy, size, size))
        p.setPen(QPen(QColor("#FFFFFF"), 2))
        p.drawRect(QRectF(ox + (cells // 2) * zoom, oy + (cells // 2) * zoom, zoom, zoom))
        c = self._color_at(self.pos_)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(theme.BG))
        p.drawRect(QRectF(ox, oy + size, size, 28))
        p.setBrush(c)
        p.drawRect(QRectF(ox + 6, oy + size + 6, 16, 16))
        p.setPen(QColor(theme.TEXT))
        p.setFont(theme.font(10, QFont.Bold))
        p.drawText(QRectF(ox + 28, oy + size, size - 30, 28), Qt.AlignVCenter, c.name().upper())
        p.end()


def parse_hotkey(text: str) -> tuple[int, int]:
    mods = 0
    vk = 0x4E
    for part in text.lower().replace(" ", "").split("+"):
        if part in ("ctrl", "control"):
            mods |= 0x2
        elif part == "alt":
            mods |= 0x1
        elif part == "shift":
            mods |= 0x4
        elif part in ("win", "windows"):
            mods |= 0x8
        elif part == "space":
            vk = 0x20
        elif len(part) == 1:
            vk = ord(part.upper())
        elif part.startswith("f") and part[1:].isdigit():
            vk = 0x6F + int(part[1:])
    return mods, vk


def _force_foreground(hwnd: int):
    """Windows only lets the app the user is using take focus; pressing the hotkey counts, so this is allowed."""
    user32 = ctypes.windll.user32
    user32.keybd_event(0x12, 0, 0, 0)       # tap Alt: the documented way to be allowed to take the foreground
    user32.keybd_event(0x12, 0, 2, 0)
    user32.SetForegroundWindow(hwnd)


def app_icon(accent: str) -> QIcon:
    pm = QPixmap(128, 128)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    p.setPen(Qt.NoPen)
    p.setBrush(QColor("#0B0B0F"))
    p.drawRoundedRect(QRectF(4, 4, 120, 120), 28, 28)
    p.setBrush(QColor(accent))
    p.drawRoundedRect(QRectF(34, 30, 60, 22), 11, 11)
    p.setBrush(QColor(255, 255, 255, 60))
    p.drawRoundedRect(QRectF(26, 70, 76, 30), 10, 10)
    p.end()
    return QIcon(pm)


def setup_logging():
    handler = logging.handlers.RotatingFileHandler(store.DATA_DIR / "n0tch.log", maxBytes=1_000_000, backupCount=2,
                                                   encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    root = logging.getLogger()
    root.addHandler(handler)
    root.setLevel(logging.INFO)
    logging.getLogger("screen_brightness_control").setLevel(logging.CRITICAL)  # noisy on desktops
    if sys.stderr:
        root.addHandler(logging.StreamHandler())

    def hook(etype, value, tb):
        log.error("Unhandled error", exc_info=(etype, value, tb))

    sys.excepthook = hook


def claim_single_instance() -> bool:
    global _mutex
    _mutex = ctypes.windll.kernel32.CreateMutexW(None, False, "Local\\N0TCH_PIX3L")
    return ctypes.windll.kernel32.GetLastError() != 183


def trim_memory():
    """Hand pages we aren't using back to Windows (what Task Manager's Memory column shows).
    Anything needed again is paged back in on demand."""
    import gc

    gc.collect()
    try:
        k = ctypes.windll.kernel32
        k.GetCurrentProcess.restype = wintypes.HANDLE
        psapi = ctypes.windll.psapi
        psapi.EmptyWorkingSet.argtypes = [wintypes.HANDLE]
        psapi.EmptyWorkingSet(k.GetCurrentProcess())
    except Exception:
        pass


def main() -> int:
    setup_logging()
    if not claim_single_instance():
        log.info("N0TCH_PIX3L is already running.")
        return 0
    QApplication.setHighDpiScaleFactorRoundingPolicy(Qt.HighDpiScaleFactorRoundingPolicy.PassThrough)
    app = QApplication(sys.argv)
    app.setApplicationName("N0TCH_PIX3L")
    app.setQuitOnLastWindowClosed(False)
    notch = Notch(app)
    app.setWindowIcon(app_icon(notch.ctx.accent))
    from . import dock as dock_mod

    dock_mod.restore_windows_taskbar()   # in case a previous run crashed with the taskbar hidden
    import atexit

    atexit.register(dock_mod.restore_windows_taskbar)
    notch.show()
    notch.register_hotkey()
    if notch.ctx.config["dock_enabled"]:
        notch.set_dock(True)
    from PySide6.QtGui import QPixmapCache

    QPixmapCache.setCacheLimit(4096)
    log.info("N0TCH_PIX3L %s started. KAIRO: %s", VERSION, notch.ctx.jarvis.info)
    QTimer.singleShot(800, lambda: notch.toast("N0TCH_PIX3L online", "Hover the island · Ctrl+Alt+N for the command bar",
                                              "bolt", "done"))
    QTimer.singleShot(12_000, trim_memory)
    return app.exec()
