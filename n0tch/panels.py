"""The tabs inside the expanded notch."""

import calendar
import datetime as dt
import html
import os
import subprocess
import time
from pathlib import Path

from PySide6.QtCore import QFileInfo, QMimeData, QPointF, QRectF, QSize, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import (QColor, QFont, QGuiApplication, QIcon, QImage, QPainter, QPainterPath, QPen, QPixmap,
                           QTextCursor)
from PySide6.QtWidgets import (QAbstractItemView, QCheckBox, QComboBox, QFileDialog, QFileIconProvider, QFrame,
                               QGridLayout, QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem,
                               QPlainTextEdit, QProgressBar, QPushButton, QScrollArea, QSizePolicy, QSlider, QSpinBox, QStackedWidget,
                               QTextBrowser, QTimeEdit, QToolButton, QVBoxLayout, QWidget)

from . import services, store, theme


# =========================================================================== little helpers

def label(text: str = "", **props) -> QLabel:
    lab = QLabel(text)
    for k, v in props.items():
        lab.setProperty(k, v)
    return lab


def card() -> QFrame:
    f = QFrame()
    f.setProperty("card", True)
    return f


def icon_button(name: str, accent: str, tip: str = "", text: str = "", size: int = 16, flat: bool = False):
    b = QToolButton()
    b.setIcon(theme.icon(name, accent, size))
    b.setIconSize(QSize(size, size))
    if text:
        b.setText(text)
        b.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
    if tip:
        b.setToolTip(tip)
    if flat:
        b.setProperty("flat", True)
    b.setCursor(Qt.PointingHandCursor)
    return b


def button(text: str, slot=None, tip: str = "", checkable: bool = False) -> QPushButton:
    b = QPushButton(text)
    b.setCursor(Qt.PointingHandCursor)
    if tip:
        b.setToolTip(tip)
    b.setCheckable(checkable)
    if slot:
        b.clicked.connect(slot)
    return b


def tile(text: str, ico: QIcon, slot=None, tip: str = "", checkable: bool = False) -> QToolButton:
    """A Control Center-style tile: icon above a small label."""
    b = QToolButton()
    b.setText(text)
    b.setIcon(ico)
    b.setIconSize(QSize(22, 22))
    b.setToolButtonStyle(Qt.ToolButtonTextUnderIcon)
    b.setCheckable(checkable)
    b.setMinimumHeight(62)
    b.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
    b.setCursor(Qt.PointingHandCursor)
    b.setStyleSheet("QToolButton { font-size: 11px; border-radius: 14px; padding: 8px 4px 6px 4px; }")
    if tip:
        b.setToolTip(tip)
    if slot:
        b.clicked.connect(slot)
    return b


def vbox(*widgets, margins=(0, 0, 0, 0), spacing=6):
    lay = QVBoxLayout()
    lay.setContentsMargins(*margins)
    lay.setSpacing(spacing)
    for w in widgets:
        if w is None:
            lay.addStretch(1)
        elif isinstance(w, int):
            lay.addSpacing(w)
        elif isinstance(w, (QHBoxLayout, QVBoxLayout, QGridLayout)):
            lay.addLayout(w)
        else:
            lay.addWidget(w)
    return lay


def hbox(*widgets, margins=(0, 0, 0, 0), spacing=6):
    lay = QHBoxLayout()
    lay.setContentsMargins(*margins)
    lay.setSpacing(spacing)
    for w in widgets:
        if w is None:
            lay.addStretch(1)
        elif isinstance(w, int):
            lay.addSpacing(w)
        elif isinstance(w, (QHBoxLayout, QVBoxLayout, QGridLayout)):
            lay.addLayout(w)
        else:
            lay.addWidget(w)
    return lay


def framed(layout, widget=None) -> QFrame:
    f = widget or card()
    layout.setContentsMargins(12, 10, 12, 10)
    f.setLayout(layout)
    return f


def rounded_pixmap(pm: QPixmap, size: int, radius: int = 8) -> QPixmap:
    out = QPixmap(size, size)
    out.fill(Qt.transparent)
    p = QPainter(out)
    p.setRenderHint(QPainter.Antialiasing)
    path = QPainterPath()
    path.addRoundedRect(0, 0, size, size, radius, radius)
    p.setClipPath(path)
    p.drawPixmap(0, 0, pm.scaled(size, size, Qt.KeepAspectRatioByExpanding, Qt.SmoothTransformation))
    p.end()
    return out


class Sparkline(QWidget):
    def __init__(self, accent: str, maximum: float = 100, points: int = 60):
        super().__init__()
        self.accent = accent
        self.maximum = maximum
        self.values: list[float] = []
        self.points = points
        self.setMinimumHeight(34)

    def push(self, v: float):
        self.values = (self.values + [v])[-self.points:]
        self.update()

    def paintEvent(self, e):
        if len(self.values) < 2:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        w, h = self.width(), self.height()
        mx = max(self.maximum, max(self.values) or 1)
        step = w / (self.points - 1)
        x0 = w - step * (len(self.values) - 1)
        path = QPainterPath(QPointF(x0, h))
        for i, v in enumerate(self.values):
            path.lineTo(x0 + i * step, h - (v / mx) * (h - 3) - 1)
        path.lineTo(w, h)
        path.closeSubpath()
        p.fillPath(path, theme.with_alpha(self.accent, 45))
        p.setPen(QPen(QColor(self.accent), 1.6))
        p.setBrush(Qt.NoBrush)
        # redraw just the line (without the closing edges)
        pts = [QPointF(x0 + i * step, h - (v / mx) * (h - 3) - 1) for i, v in enumerate(self.values)]
        for a, b in zip(pts, pts[1:]):
            p.drawLine(a, b)
        p.end()


class IconLabel(QLabel):
    """A label showing a vector icon."""

    def __init__(self, name: str, color: str, size: int = 24):
        super().__init__()
        self.color = color
        self.size_ = size
        self.set_icon(name)

    def set_icon(self, name: str):
        self.setPixmap(theme.icon_pixmap(name, self.color, self.size_))


# =========================================================================== HOME

class MiniCalendar(QWidget):
    def __init__(self, accent: str):
        super().__init__()
        self.accent = accent
        self.setMinimumSize(190, 130)

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        today = dt.date.today()
        cal = calendar.Calendar(firstweekday=6)
        weeks = cal.monthdayscalendar(today.year, today.month)
        cols, rows = 7, len(weeks) + 1
        cw, ch = self.width() / cols, self.height() / rows
        p.setFont(theme.font(8, QFont.Bold))
        for i, d in enumerate("SMTWTFS"):
            p.setPen(QColor(theme.DIM))
            p.drawText(QRectF(i * cw, 0, cw, ch), Qt.AlignCenter, d)
        p.setFont(theme.font(9))
        for r, week in enumerate(weeks, start=1):
            for c, day in enumerate(week):
                if not day:
                    continue
                rect = QRectF(c * cw, r * ch, cw, ch)
                if day == today.day:
                    p.setPen(Qt.NoPen)
                    p.setBrush(QColor(self.accent))
                    p.drawRoundedRect(rect.adjusted(3, 1, -3, -1), 4, 4)
                    p.setPen(QColor(theme.BG))
                else:
                    p.setPen(QColor(theme.TEXT if day > today.day else theme.DIM))
                p.drawText(rect, Qt.AlignCenter, str(day))
        p.end()


class HomePanel(QWidget):
    def __init__(self, ctx):
        super().__init__()
        self.ctx = ctx
        a = ctx.accent
        self._art_key = None

        # media card
        self.art = QLabel()
        self.art.setFixedSize(92, 92)
        self.title = label("Nothing playing", h1=True)
        self.title.setWordWrap(True)
        self.artist = label("", dim=True)
        self.app = label("", accent=True)
        self.progress = QProgressBar()
        self.progress.setTextVisible(False)
        self.progress.setFixedHeight(6)
        self.pos = label("", dim=True)
        self.prev = icon_button("prev", a, "Previous", flat=True)
        self.play = icon_button("play", a, "Play / pause", size=20, flat=True)
        self.next = icon_button("next", a, "Next", flat=True)
        self.prev.clicked.connect(lambda: ctx.media.command("prev"))
        self.play.clicked.connect(lambda: ctx.media.command("play_pause"))
        self.next.clicked.connect(lambda: ctx.media.command("next"))
        self.vol = QSlider(Qt.Horizontal)
        self.vol.setRange(0, 100)
        self.vol.valueChanged.connect(lambda v: ctx.audio.set_volume(v))
        self.vol_label = label("VOL", dim=True)
        media = framed(vbox(
            hbox(self.art, vbox(self.app, self.title, self.artist, None, spacing=2), spacing=12),
            hbox(self.progress, self.pos),
            hbox(self.prev, self.play, self.next, 12, self.vol_label, self.vol),
            spacing=8))

        # clock + weather
        self.clock = label("", big=True)
        self.date = label("", dim=True)
        self.w_icon = IconLabel("cloud", a, 32)
        self.w_temp = label("--", big=True)
        self.w_desc = label("", dim=True)
        self.w_desc.setWordWrap(True)
        self.w_days = QHBoxLayout()
        self.w_days.setSpacing(4)
        weather = framed(vbox(
            self.clock, self.date, 6,
            hbox(self.w_icon, self.w_temp, None),
            self.w_desc,
            self.w_days, None, spacing=2))

        # calendar + quick stats
        self.cal = MiniCalendar(a)
        self.stat = label("", dim=True)
        self.next_timer = label("", accent=True)
        self.bright = QSlider(Qt.Horizontal)
        self.bright.setRange(0, 100)
        self.bright.sliderReleased.connect(lambda: ctx.bright.set(self.bright.value()))
        self.bright_row = QWidget()
        self.bright_row.setLayout(hbox(label("BRT", dim=True), self.bright))
        self.bright_row.hide()
        ctx.bright.level.connect(self._on_brightness)
        ctx.bright.refresh()
        right = framed(vbox(label(dt.date.today().strftime("%B %Y").upper(), accent=True), self.cal,
                            self.next_timer, self.stat, self.bright_row, spacing=4))

        lay = hbox(media, weather, right, spacing=10)
        lay.setStretch(0, 5)
        lay.setStretch(1, 3)
        lay.setStretch(2, 3)
        self.setLayout(lay)

        ctx.media.updated.connect(self.on_media)
        ctx.weather.updated.connect(self.on_weather)
        ctx.system.updated.connect(self.on_system)
        self._tick = QTimer(self, interval=1000, timeout=self._clock)
        self._tick.start()
        self._clock()
        self.on_media(ctx.media.state)
        if ctx.weather.state:
            self.on_weather(ctx.weather.state)
        v = ctx.audio.get()
        if v:
            self.vol.blockSignals(True)
            self.vol.setValue(v[0])
            self.vol.blockSignals(False)
        ctx.audio.volume_changed.connect(self._on_volume)

    def _on_volume(self, percent, muted):
        if not self.vol.isSliderDown():
            self.vol.blockSignals(True)
            self.vol.setValue(percent)
            self.vol.blockSignals(False)
        self.vol_label.setText("MUTE" if muted else "VOL")

    def _on_brightness(self, level: int):
        if level >= 0:
            self.bright.setValue(level)
            self.bright_row.show()

    def _clock(self):
        now = dt.datetime.now()
        self.clock.setText(now.strftime("%I:%M").lstrip("0") + now.strftime(" %p").lower())
        self.date.setText(now.strftime("%A, %B %d").replace(" 0", " "))
        t = self.ctx.tasks.soonest()
        self.next_timer.setText(f"⏱ {t['label']}  {services.fmt_secs(self.ctx.tasks.remaining(t))}" if t else "")

    def on_media(self, m: dict):
        a = self.ctx.accent
        if not m.get("active"):
            self.title.setText("Nothing playing")
            self.artist.setText("Play something in Spotify, YouTube...")
            self.app.setText("")
            self.progress.setValue(0)
            self.pos.setText("")
            self.art.setPixmap(theme.icon_pixmap("play", theme.DIM, 92))
            self._art_key = None
            return
        self.title.setText(m["title"][:80])
        self.artist.setText(m["artist"][:60])
        self.app.setText(m["app"].upper())
        self.play.setIcon(theme.icon("pause" if m["playing"] else "play", a, 20))
        if m["duration"]:
            self.progress.setRange(0, int(m["duration"]))
            self.progress.setValue(int(m["position"]))
            self.pos.setText(f"{services.fmt_secs(m['position'])}/{services.fmt_secs(m['duration'])}")
        else:
            self.progress.setRange(0, 1)
            self.progress.setValue(0)
            self.pos.setText("")
        key = (m["title"], len(m.get("art") or b""))
        if key != self._art_key:
            self._art_key = key
            img = QImage.fromData(m.get("art") or b"")
            if img.isNull():
                self.art.setPixmap(theme.icon_pixmap("play", a, 92))
            else:
                self.art.setPixmap(rounded_pixmap(QPixmap.fromImage(img), 92, 10))

    def on_weather(self, w: dict):
        while self.w_days.count():
            item = self.w_days.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        if "error" in w:
            self.w_temp.setText("--")
            self.w_desc.setText(w["error"])
            return
        self.w_icon.set_icon(w["icon"])
        self.w_temp.setText(f"{w['temp']}{w['unit']}")
        self.w_desc.setText(f"{w['label']} · {w['city']}\nFeels {w['feels']}° · {w['wind']} {w['wind_unit']}")
        for d in w["days"][1:4]:
            box = QWidget()
            box.setLayout(vbox(label(d["day"], dim=True), IconLabel(d["icon"], self.ctx.accent, 16),
                               label(f"{d['hi']}°/{d['lo']}°"), spacing=1))
            self.w_days.addWidget(box)

    def on_system(self, s: dict):
        parts = [f"CPU {s['cpu']:.0f}%", f"RAM {s['ram']:.0f}%"]
        if s.get("battery"):
            b = s["battery"]
            parts.append(f"BAT {b['percent']}%{'⚡' if b['plugged'] else ''}")
        self.stat.setText("  ".join(parts))


# =========================================================================== CLIPBOARD

class ClipPanel(QWidget):
    KIND_ICON = {"text": "notes", "link": "send", "code": "launch", "color": "eye", "email": "send",
                 "image": "eye", "files": "shelf"}

    def __init__(self, ctx):
        super().__init__()
        self.ctx = ctx
        self.search = QLineEdit(placeholderText="Search clipboard history...  (click an item to copy it)")
        self.search.textChanged.connect(self.refresh)
        self.list = QListWidget()
        self.list.setIconSize(QSize(36, 36))
        self.list.itemClicked.connect(self._copy)
        self.list.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.pin = button("Pin", self._pin, "Pinned items stay at the top and are never cleared")
        self.delete = button("Delete", self._delete)
        self.clear = button("Clear unpinned", ctx.clip.clear)
        self.count = label("", dim=True)
        self.setLayout(vbox(hbox(self.search, self.pin, self.delete, self.clear), self.list, self.count))
        ctx.clip.changed.connect(self.refresh)
        self.refresh()

    def refresh(self):
        q = self.search.text().lower()
        self.list.clear()
        shown = 0
        for item in self.ctx.clip.items:
            if q and q not in item.get("text", "").lower():
                continue
            text = item["text"].strip().replace("\n", " ⏎ ")
            when = time.strftime("%H:%M", time.localtime(item["time"]))
            li = QListWidgetItem(("📌 " if item.get("pinned") else "") + f"{text[:140]}")
            li.setToolTip(item["text"][:1500])
            li.setData(Qt.UserRole, item["id"])
            li.setData(Qt.UserRole + 1, when)
            if item["kind"] == "image":
                li.setIcon(QIcon(QPixmap.fromImage(item["image"]).scaled(36, 36, Qt.KeepAspectRatio,
                                                                          Qt.SmoothTransformation)))
            elif item["kind"] == "color":
                pm = QPixmap(36, 36)
                pm.fill(QColor(item["text"].strip()))
                li.setIcon(QIcon(pm))
            else:
                li.setIcon(theme.icon(self.KIND_ICON.get(item["kind"], "notes"), self.ctx.accent, 36))
            self.list.addItem(li)
            shown += 1
        self.count.setText(f"{shown} item(s) · {sum(1 for i in self.ctx.clip.items if i.get('pinned'))} pinned · "
                           "copy anything in any app and it shows up here")

    def _find(self, li):
        if li is None:
            return None
        iid = li.data(Qt.UserRole)
        return next((i for i in self.ctx.clip.items if i["id"] == iid), None)

    def _copy(self, li):
        item = self._find(li)
        if item:
            self.ctx.clip.copy(item)
            self.ctx.toast("Copied", item["text"][:80], "clip")

    def _pin(self):
        item = self._find(self.list.currentItem())
        if item:
            self.ctx.clip.toggle_pin(item)

    def _delete(self):
        item = self._find(self.list.currentItem())
        if item:
            self.ctx.clip.remove(item)


# =========================================================================== SHELF

class ShelfList(QListWidget):
    """Files can be dragged out of the shelf into any app."""

    def mimeData(self, items):
        md = QMimeData()
        md.setUrls([QUrl.fromLocalFile(i.data(Qt.UserRole)) for i in items])
        return md


class QrWidget(QWidget):
    def __init__(self, accent: str):
        super().__init__()
        self.matrix = None
        self.accent = accent
        self.setFixedSize(150, 150)

    def set_data(self, text: str | None):
        if text is None:
            self.matrix = None
        else:
            import qrcode

            qr = qrcode.QRCode(border=2, error_correction=qrcode.constants.ERROR_CORRECT_M)
            qr.add_data(text)
            qr.make(fit=True)
            self.matrix = qr.get_matrix()
        self.update()

    def paintEvent(self, e):
        if not self.matrix:
            return
        p = QPainter(self)
        n = len(self.matrix)
        cell = self.width() / n
        p.fillRect(self.rect(), QColor("#FFFFFF"))
        p.setPen(Qt.NoPen)
        p.setBrush(QColor("#05050A"))
        for y, row in enumerate(self.matrix):
            for x, on in enumerate(row):
                if on:
                    p.drawRect(QRectF(x * cell, y * cell, cell + 0.4, cell + 0.4))
        p.end()


class ShelfPanel(QWidget):
    def __init__(self, ctx):
        super().__init__()
        self.ctx = ctx
        self.icons = QFileIconProvider()
        self.list = ShelfList()
        self.list.setViewMode(QListWidget.IconMode)
        self.list.setIconSize(QSize(40, 40))
        self.list.setGridSize(QSize(104, 84))
        self.list.setWordWrap(True)
        self.list.setResizeMode(QListWidget.Adjust)
        self.list.setMovement(QListWidget.Static)
        self.list.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.list.setDragEnabled(True)
        self.list.setDragDropMode(QAbstractItemView.DragOnly)
        self.list.setDefaultDropAction(Qt.CopyAction)
        self.list.itemDoubleClicked.connect(lambda li: os.startfile(li.data(Qt.UserRole)))
        self.hint = label("Drop files on the notch to park them here. Drag them back out into any app, "
                          "or send them to your phone.", dim=True)
        self.hint.setWordWrap(True)

        self.qr = QrWidget(ctx.accent)
        self.qr_text = label("", dim=True)
        self.qr_text.setWordWrap(True)
        self.qr_text.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.qr_stop = button("Stop sharing", self._stop_share)
        self.qr_box = framed(vbox(label("SEND TO PHONE", accent=True), self.qr, self.qr_text, self.qr_stop, None))
        self.qr_box.setFixedWidth(200)
        self.qr_box.hide()

        actions = hbox(
            button("Open", lambda: [os.startfile(p) for p in self._selected()]),
            button("Show in folder", self._reveal),
            button("Copy paths", lambda: QGuiApplication.clipboard().setText("\n".join(self._selected()))),
            button("Send to phone", self._share, "Phone and PC must be on the same Wi-Fi"),
            button("Remove", self._remove),
            button("Clear", self._clear),
            None)
        self.setLayout(hbox(vbox(self.hint, self.list, actions), self.qr_box, spacing=10))
        self.files: list[str] = [f for f in store.load("shelf", []) if Path(f).exists()]
        self.refresh()

    def add(self, paths: list[str]):
        for p in paths:
            if p not in self.files:
                self.files.append(p)
        store.save("shelf", self.files)
        self.refresh()

    def refresh(self):
        self.list.clear()
        for f in self.files:
            path = Path(f)
            li = QListWidgetItem(self.icons.icon(QFileInfo(f)),
                                 path.name if len(path.name) < 28 else path.name[:25] + "...")
            li.setToolTip(f)
            li.setData(Qt.UserRole, f)
            self.list.addItem(li)
        self.hint.setVisible(True)

    def _selected(self) -> list[str]:
        sel = [i.data(Qt.UserRole) for i in self.list.selectedItems()]
        return sel or list(self.files)

    def _reveal(self):
        for p in self._selected()[:5]:
            subprocess.Popen(["explorer", "/select,", os.path.normpath(p)])

    def _remove(self):
        sel = set(i.data(Qt.UserRole) for i in self.list.selectedItems())
        self.files = [f for f in self.files if f not in sel]
        store.save("shelf", self.files)
        self.refresh()

    def _clear(self):
        self.files = []
        store.save("shelf", self.files)
        self.refresh()

    def _share(self):
        try:
            url = self.ctx.phone.share(self._selected())
        except Exception as exc:
            self.ctx.toast("Can't send", str(exc), "phone")
            return
        self.qr.set_data(url)
        self.qr_text.setText(f"Scan with your phone's camera.\nSame Wi-Fi needed. Link works for 15 min.\n{url}")
        self.qr_box.show()
        self.ctx.notch.pinned_until_leave = True

    def _stop_share(self):
        self.ctx.phone.stop()
        self.qr.set_data(None)
        self.qr_box.hide()


# =========================================================================== TASKS (timers, reminders, pomodoro, to-dos)

class TasksPanel(QWidget):
    def __init__(self, ctx):
        super().__init__()
        self.ctx = ctx
        t = ctx.tasks

        # timers
        quick = hbox(*[button(f"{m}m", (lambda m=m: t.add_timer(m * 60, f"{m} min timer"))) for m in (1, 5, 10, 15, 30)])
        self.t_input = QLineEdit(placeholderText="e.g. 90s, 12m, 1h30m, 2:30")
        self.t_label = QLineEdit(placeholderText="label (optional)")
        self.t_input.returnPressed.connect(self._add_timer)
        self.t_label.returnPressed.connect(self._add_timer)
        self.r_text = QLineEdit(placeholderText="Remind me to...")
        self.r_time = QTimeEdit()
        self.r_time.setDisplayFormat("h:mm AP")
        self.r_time.setTime((dt.datetime.now() + dt.timedelta(minutes=30)).time())
        self.r_text.returnPressed.connect(self._add_reminder)
        self.timer_list = QListWidget()
        self.timer_list.itemDoubleClicked.connect(lambda li: t.toggle_pause(li.data(Qt.UserRole)))
        self.t_input.setFixedWidth(150)
        self.r_time.setFixedWidth(120)
        timers = framed(vbox(
            label("TIMERS & REMINDERS", accent=True), quick,
            hbox(self.t_input, self.t_label, button("Start", self._add_timer)),
            self.r_text,
            hbox(label("at", dim=True), self.r_time, button("Remind me", self._add_reminder), None),
            self.timer_list,
            hbox(button("Pause / resume", lambda: self._on_timer(t.toggle_pause)),
                 button("Cancel", lambda: self._on_timer(t.cancel)), None)))

        # pomodoro
        self.pomo_state = label("", h1=True)
        self.pomo_stats = label("", dim=True)
        self.pomo_stats.setWordWrap(True)
        self.pomo_btn = button("Start focus", self._toggle_pomo)
        self.focus_len = QSpinBox(minimum=5, maximum=120, value=25, suffix=" min")
        pomo = framed(vbox(label("POMODORO", accent=True), self.pomo_state, self.pomo_stats,
                           hbox(label("Focus", dim=True), self.focus_len), self.pomo_btn, None))
        pomo.setFixedWidth(200)

        # to-dos
        self.todo_in = QLineEdit(placeholderText="Add a to-do and press Enter")
        self.todo_in.returnPressed.connect(self._add_todo)
        self.todos = QListWidget()
        self.todos.itemChanged.connect(self._todo_changed)
        todos = framed(vbox(label("TO-DO", accent=True), self.todo_in, self.todos,
                            hbox(button("Delete", self._del_todo), button("Clear done", t.clear_done), None)))

        lay = hbox(timers, pomo, todos, spacing=10)
        lay.setStretch(0, 5)
        lay.setStretch(2, 4)
        self.setLayout(lay)
        t.changed.connect(self.refresh)
        self._tick = QTimer(self, interval=1000, timeout=self._refresh_timers)
        self._tick.start()
        self.refresh()

    def _add_timer(self):
        secs = services.parse_duration(self.t_input.text())
        if not secs:
            self.ctx.toast("Timer", "Try something like 90s, 12m or 1h30m", "tasks")
            return
        self.ctx.tasks.add_timer(secs, self.t_label.text().strip() or f"{services.fmt_secs(secs)} timer")
        self.t_input.clear()
        self.t_label.clear()

    def _add_reminder(self):
        text = self.r_text.text().strip()
        if not text:
            return
        when = dt.datetime.combine(dt.date.today(), self.r_time.time().toPython())
        if when <= dt.datetime.now():
            when += dt.timedelta(days=1)
        self.ctx.tasks.add_reminder_at(when, text)
        self.r_text.clear()
        self.ctx.toast("Reminder set", f"{text} · {when:%a %I:%M %p}", "tasks")

    def _on_timer(self, fn):
        li = self.timer_list.currentItem()
        if li:
            fn(li.data(Qt.UserRole))

    def _toggle_pomo(self):
        if self.ctx.tasks.pomodoro:
            self.ctx.tasks.stop_pomodoro()
        else:
            self.ctx.tasks.start_pomodoro(focus=self.focus_len.value())

    def _add_todo(self):
        text = self.todo_in.text().strip()
        if text:
            self.ctx.tasks.add_todo(text)
            self.todo_in.clear()

    def _del_todo(self):
        li = self.todos.currentItem()
        if li:
            self.ctx.tasks.remove_todo(li.data(Qt.UserRole))

    def _todo_changed(self, li):
        tid = li.data(Qt.UserRole)
        todo = next((x for x in self.ctx.tasks.todos if x["id"] == tid), None)
        if todo and todo["done"] != (li.checkState() == Qt.Checked):
            self.ctx.tasks.toggle_todo(tid)

    def refresh(self):
        self._refresh_timers()
        self.todos.blockSignals(True)
        self.todos.clear()
        for td in self.ctx.tasks.todos:
            li = QListWidgetItem(td["text"])
            li.setFlags(li.flags() | Qt.ItemIsUserCheckable)
            li.setCheckState(Qt.Checked if td["done"] else Qt.Unchecked)
            li.setData(Qt.UserRole, td["id"])
            if td["done"]:
                f = li.font()
                f.setStrikeOut(True)
                li.setFont(f)
                li.setForeground(QColor(theme.DIM))
            self.todos.addItem(li)
        self.todos.blockSignals(False)
        t = self.ctx.tasks
        p = t.pomodoro
        self.pomo_btn.setText("Stop" if p else "Start focus")
        self.pomo_state.setText(f"{'FOCUS' if p['phase'] == 'focus' else 'BREAK'} · round {p['round']}" if p else "Idle")
        self.pomo_stats.setText(f"{t.stats.get('pomodoros', 0)} focus blocks done all-time")

    def _refresh_timers(self):
        t = self.ctx.tasks
        cur = self.timer_list.currentItem()
        cur_id = cur.data(Qt.UserRole) if cur else None
        self.timer_list.clear()
        for x in sorted(t.timers, key=lambda x: x["end"]):
            left = t.remaining(x)
            if x["kind"] == "reminder" and left > 3600:
                when = dt.datetime.fromtimestamp(x["end"]).strftime("%a %I:%M %p")
                text = f"🔔 {x['label']}  ·  {when}"
            else:
                icon = {"reminder": "🔔", "pomodoro": "🍅"}.get(x["kind"], "⏱")
                text = f"{icon} {services.fmt_secs(left)}  ·  {x['label']}" + ("  (paused)" if x["id"] in t.paused else "")
            li = QListWidgetItem(text)
            li.setData(Qt.UserRole, x["id"])
            self.timer_list.addItem(li)
            if x["id"] == cur_id:
                self.timer_list.setCurrentItem(li)


# =========================================================================== NOTES

class NotesPanel(QWidget):
    def __init__(self, ctx):
        super().__init__()
        self.ctx = ctx
        data = store.load("notes", {"pages": [""], "current": 0})
        self.pages: list[str] = data.get("pages") or [""]
        self.current = min(data.get("current", 0), len(self.pages) - 1)
        self.edit = QPlainTextEdit()
        self.edit.setPlaceholderText("Scratchpad. Everything saves automatically.")
        self.edit.setPlainText(self.pages[self.current])
        self.edit.textChanged.connect(self._changed)
        self.page = QComboBox()
        self._fill_pages()
        self.page.currentIndexChanged.connect(self._switch)
        self.info = label("", dim=True)
        self._save_timer = QTimer(self, singleShot=True, interval=600, timeout=self._save)
        self.setLayout(vbox(
            hbox(label("NOTES", accent=True), self.page, button("New page", self._new), button("Delete page", self._delete),
                 None, button("Copy", lambda: QGuiApplication.clipboard().setText(self.edit.toPlainText())),
                 button("Export .txt", self._export)),
            self.edit, self.info))
        self._update_info()

    def _title(self, i):
        first = (self.pages[i].strip().splitlines() or [""])[0][:24]
        return f"{i + 1}. {first or 'Untitled'}"

    def _fill_pages(self):
        self.page.blockSignals(True)
        self.page.clear()
        self.page.addItems([self._title(i) for i in range(len(self.pages))])
        self.page.setCurrentIndex(self.current)
        self.page.blockSignals(False)

    def _switch(self, i):
        self.pages[self.current] = self.edit.toPlainText()
        self.current = i
        self.edit.blockSignals(True)
        self.edit.setPlainText(self.pages[i])
        self.edit.blockSignals(False)
        self._save()

    def _new(self):
        self.pages[self.current] = self.edit.toPlainText()
        self.pages.append("")
        self.current = len(self.pages) - 1
        self._fill_pages()
        self.edit.setPlainText("")
        self.edit.setFocus()

    def _delete(self):
        if len(self.pages) == 1:
            self.edit.setPlainText("")
            return
        del self.pages[self.current]
        self.current = max(0, self.current - 1)
        self._fill_pages()
        self.edit.blockSignals(True)
        self.edit.setPlainText(self.pages[self.current])
        self.edit.blockSignals(False)
        self._save()

    def _changed(self):
        self.pages[self.current] = self.edit.toPlainText()
        self._save_timer.start()
        self._update_info()

    def _update_info(self):
        text = self.edit.toPlainText()
        self.info.setText(f"{len(text.split())} words · {len(text)} chars · saved in {store.DATA_DIR}")

    def _save(self):
        store.save("notes", {"pages": self.pages, "current": self.current})
        self.page.setItemText(self.current, self._title(self.current))

    def _export(self):
        path, _ = QFileDialog.getSaveFileName(self, "Export note", str(Path.home() / "Documents" / "note.txt"),
                                              "Text (*.txt)")
        if path:
            Path(path).write_text(self.edit.toPlainText(), encoding="utf-8")
            self.ctx.toast("Exported", path, "notes")


# =========================================================================== LAUNCH (command bar, apps, quick actions)

class LaunchPanel(QWidget):
    HELP = ("Type an app name · = 12*7 to calculate · ? to search the web · t 10m tea  for a timer · "
            "j <question> to ask KAIRO · a link to open it")

    def __init__(self, ctx):
        super().__init__()
        self.ctx = ctx
        self.bar = QLineEdit(placeholderText="Search apps, calculate, search the web, ask KAIRO...")
        self.bar.setMinimumHeight(34)
        self.bar.textChanged.connect(self._update)
        self.bar.returnPressed.connect(self._run)
        self.preview = label(self.HELP, dim=True)
        self.preview.setWordWrap(True)
        self.results = QListWidget()
        self.results.setMaximumHeight(150)
        self.results.itemActivated.connect(lambda li: self._launch(li.text()))
        self.results.itemClicked.connect(lambda li: self._launch(li.text()))
        self.results.hide()

        grid = QGridLayout()
        grid.setSpacing(8)
        provider = QFileIconProvider()
        for i, name in enumerate(ctx.config["pinned_apps"][:8]):
            target = ctx.apps.apps.get(name, "")
            if target.lower().endswith(".exe") and not os.path.isabs(target):
                import shutil
                target = shutil.which(target) or target
            ico = provider.icon(QFileInfo(target)) if target and not target.startswith(("ms-", "shell:")) else \
                theme.icon("settings" if "setting" in name.lower() else "launch", theme.TEXT, 22)
            grid.addWidget(tile(name, ico, (lambda n=name: self._launch(n))), i // 3, i % 3)
        apps = framed(vbox(label("PINNED", accent=True), grid, None))

        def ic(name):
            return theme.icon(name, theme.TEXT, 22)

        self.awake = tile("Keep awake", ic("coffee"), self._awake, "Stop the PC from sleeping or dimming", checkable=True)
        actions = [
            ("Lock", "lock", services.lock_pc, "Lock the PC"),
            ("Screenshot", "screenshot", lambda: self._after_collapse(lambda: os.startfile("ms-screenclip:")),
             "Snip part of the screen"),
            ("Color picker", "dropper", lambda: self._after_collapse(ctx.notch.pick_color), "Pick any color on screen"),
            ("Appearance", "moon", self._dark, "Toggle Windows light/dark mode"),
            ("Mute", "mute", ctx.audio.toggle_mute, "Mute / unmute sound"),
            ("Wi-Fi", "wifi", lambda: os.startfile("ms-settings:network-wifi"), ""),
            ("Bluetooth", "bluetooth", lambda: os.startfile("ms-settings:bluetooth"), ""),
        ]
        agrid = QGridLayout()
        agrid.setSpacing(8)
        self.sleep_btn = tile("Sleep", ic("power"), self._sleep, "Click twice to put the PC to sleep")
        widgets = [tile(text, ic(icon_name), fn, tip) for text, icon_name, fn, tip in actions] + [self.awake,
                                                                                                    self.sleep_btn]
        for i, w in enumerate(widgets):
            agrid.addWidget(w, i // 3, i % 3)
        quick = framed(vbox(label("QUICK ACTIONS", accent=True), agrid, None))

        self.setLayout(vbox(self.bar, self.preview, self.results, hbox(apps, quick, spacing=10), spacing=8))
        self._sleep_armed = False

    def focus_bar(self):
        self.bar.setFocus()
        self.bar.selectAll()

    def _mode(self, text: str):
        t = text.strip()
        if not t:
            return "help", ""
        if t.startswith("="):
            return "calc", t[1:]
        if t.startswith("?"):
            return "web", t[1:].strip()
        if t.lower().startswith(("j ", "jarvis ")):
            return "jarvis", t.split(" ", 1)[1]
        if t.lower().startswith(("t ", "timer ")):
            return "timer", t.split(" ", 1)[1]
        if (t.startswith(("http://", "https://", "www.")) or (("." in t) and " " not in t and
                                                               t.split(".")[-1].isalpha() and len(t.split(".")[-1]) <= 6
                                                               and not Path(t).suffix.lower() in (".exe", ".lnk"))):
            return "url", t
        if any(c.isdigit() for c in t) and all(c in "0123456789.+-*/()%^ ,e" or c.isalpha() for c in t):
            try:
                services.calculate(t)
                return "calc", t
            except Exception:
                pass
        return "app", t

    def _update(self, text: str):
        mode, arg = self._mode(text)
        self.results.hide()
        if mode == "help":
            self.preview.setText(self.HELP)
        elif mode == "calc":
            try:
                self.preview.setText(f"= {services.calculate(arg)}    (Enter copies it)")
            except Exception:
                self.preview.setText("= ...")
        elif mode == "web":
            self.preview.setText(f"Search the web for “{arg}”")
        elif mode == "jarvis":
            self.preview.setText(f"Ask KAIRO: “{arg}”" if self.ctx.jarvis.can_chat else
                                 "KAIRO isn't set up yet - see the KAIRO section in Settings.")
        elif mode == "timer":
            parts = arg.split(" ", 1)
            secs = services.parse_duration(parts[0])
            self.preview.setText(f"Start a {services.fmt_secs(secs)} timer" + (f": {parts[1]}" if len(parts) > 1 else "")
                                 if secs else "t <time> <label>, like  t 10m tea")
        elif mode == "url":
            self.preview.setText(f"Open {arg}")
        else:
            hits = self.ctx.apps.search(arg)
            self.preview.setText("Enter launches the top match · no match? Enter searches the web" if hits else
                                 f"No app called “{arg}” - Enter searches the web")
            self.results.clear()
            self.results.addItems(hits)
            if hits:
                self.results.setCurrentRow(0)
                self.results.show()

    def keyPressEvent(self, e):
        if self.results.isVisible() and e.key() in (Qt.Key_Down, Qt.Key_Up):
            row = self.results.currentRow() + (1 if e.key() == Qt.Key_Down else -1)
            self.results.setCurrentRow(max(0, min(row, self.results.count() - 1)))
            return
        super().keyPressEvent(e)

    def _run(self):
        mode, arg = self._mode(self.bar.text())
        ctx = self.ctx
        if mode == "calc":
            try:
                result = str(services.calculate(arg))
                QGuiApplication.clipboard().setText(result)
                ctx.toast("Copied", result, "clip")
            except Exception:
                return
        elif mode == "web":
            services.web_search(arg)
        elif mode == "jarvis":
            ctx.notch.ask_jarvis(arg)
            self.bar.clear()
            return
        elif mode == "timer":
            parts = arg.split(" ", 1)
            secs = services.parse_duration(parts[0])
            if not secs:
                return
            ctx.tasks.add_timer(secs, parts[1] if len(parts) > 1 else f"{services.fmt_secs(secs)} timer")
            ctx.toast("Timer started", services.fmt_secs(secs), "tasks")
        elif mode == "url":
            services.open_target(arg if "://" in arg else "https://" + arg)
        elif mode == "app":
            li = self.results.currentItem()
            if li and self.results.isVisible():
                self._launch(li.text())
                return
            services.web_search(arg)
        else:
            return
        self.bar.clear()
        ctx.notch.collapse()

    def _launch(self, name: str):
        try:
            self.ctx.apps.launch(name)
            self.bar.clear()
            self.ctx.notch.collapse()
        except OSError as exc:
            self.ctx.toast("Couldn't open", f"{name}: {exc.strerror or exc}", "launch")

    def _after_collapse(self, fn):
        self.ctx.notch.collapse()
        QTimer.singleShot(450, fn)

    def _awake(self, on: bool):
        services.keep_awake(on)
        self.ctx.toast("Keep awake " + ("ON" if on else "OFF"),
                       "Your PC won't sleep while this is on" if on else "Normal sleep settings restored", "bolt")

    def _dark(self):
        dark = services.toggle_dark_mode()
        self.ctx.toast("Windows theme", "Dark mode" if dark else "Light mode", "moon" if dark else "sun")

    def _sleep(self):
        if self._sleep_armed:
            self._sleep_armed = False
            self.sleep_btn.setText("Sleep")
            services.sleep_pc()
            return
        self._sleep_armed = True
        self.sleep_btn.setText("Sure? Click again")
        QTimer.singleShot(3000, lambda: (setattr(self, "_sleep_armed", False), self.sleep_btn.setText("Sleep")))


# =========================================================================== SYSTEM

class SystemPanel(QWidget):
    def __init__(self, ctx):
        super().__init__()
        self.ctx = ctx
        a = ctx.accent
        self.cpu, self.ram, self.net = Sparkline(a), Sparkline(a), Sparkline(a, maximum=1)
        self.cpu_l, self.ram_l, self.net_l = label("", h1=True), label("", h1=True), label("", h1=True)
        self.disk_l, self.bat_l, self.up_l = label(""), label(""), label("", dim=True)
        self.disk_bar = QProgressBar()
        self.disk_bar.setTextVisible(False)
        self.procs = label("", dim=True)
        self.procs.setTextFormat(Qt.PlainText)
        col1 = framed(vbox(label("CPU", accent=True), self.cpu_l, self.cpu, label("MEMORY", accent=True), self.ram_l,
                           self.ram, spacing=3))
        col2 = framed(vbox(label("NETWORK", accent=True), self.net_l, self.net, label("DISK", accent=True), self.disk_l,
                           self.disk_bar, spacing=3))
        col3 = framed(vbox(label("POWER", accent=True), self.bat_l, self.up_l, 8, label("TOP APPS (CPU)", accent=True),
                           self.procs, None, spacing=3))
        self.setLayout(hbox(col1, col2, col3, spacing=10))
        ctx.system.updated.connect(self.on_system)

    def on_system(self, s: dict):
        h = services.human_bytes
        self.cpu.push(s["cpu"])
        self.ram.push(s["ram"])
        self.net.push(s["down"])
        self.cpu_l.setText(f"{s['cpu']:.0f}%  · {s['per_cpu_count']} threads")
        self.ram_l.setText(f"{s['ram']:.0f}%  · {h(s['ram_used'])} / {h(s['ram_total'])}")
        self.net_l.setText(f"↓ {h(s['down'])}/s   ↑ {h(s['up'])}/s")
        self.disk_l.setText(f"C: {s['disk']:.0f}% used · {h(s['disk_free'])} free")
        self.disk_bar.setValue(int(s["disk"]))
        b = s.get("battery")
        if b:
            left = f" · {services.fmt_secs(b['secs'])} left" if b["secs"] and not b["plugged"] else ""
            self.bat_l.setText(f"Battery {b['percent']}% {'(charging)' if b['plugged'] else ''}{left}")
        else:
            self.bat_l.setText("Plugged in (no battery)")
        up = int(s["uptime"])
        self.up_l.setText(f"Up {up // 86400}d {up % 86400 // 3600}h {up % 3600 // 60}m")
        self.procs.setText("\n".join(f"{cpu:5.1f}%  {h(mem):>9}  {name[:22]}" for cpu, name, mem in s["procs"]))


# =========================================================================== KAIRO

class ArcReactor(QWidget):
    """An animated arc reactor that shows what KAIRO is doing."""

    COLORS = {"offline": theme.DIM, "starting": "#FFB547", "ready": "#4FD1FF", "listening": "#7CFFB2",
              "thinking": "#A98BFF", "speaking": "#4FD1FF", "error": "#FF5A4F"}

    def __init__(self):
        super().__init__()
        self.state = "offline"
        self.t = 0
        self.setFixedSize(64, 64)
        self._timer = QTimer(self, interval=40, timeout=self._step)

    def showEvent(self, e):
        self._timer.start()

    def hideEvent(self, e):
        self._timer.stop()

    def _step(self):
        self.t += 1
        self.update()

    def paintEvent(self, e):
        import math

        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        c = QColor(self.COLORS.get(self.state, theme.DIM))
        cx, cy = self.width() / 2, self.height() / 2
        speed = {"thinking": 0.25, "listening": 0.12, "speaking": 0.18}.get(self.state, 0.04)
        pulse = 0.5 + 0.5 * math.sin(self.t * speed * 2)
        glow = QColor(c)
        glow.setAlpha(int(40 + 60 * pulse) if self.state != "offline" else 25)
        p.setPen(Qt.NoPen)
        p.setBrush(glow)
        p.drawEllipse(QPointF(cx, cy), 30, 30)
        p.setPen(QPen(c, 3))
        p.setBrush(Qt.NoBrush)
        p.drawEllipse(QPointF(cx, cy), 22, 22)
        # rotating segments
        p.setPen(QPen(c, 4, Qt.SolidLine, Qt.FlatCap))
        start = int(self.t * speed * 360 * 16 / 6.28) % (360 * 16)
        for i in range(3):
            p.drawArc(QRectF(cx - 16, cy - 16, 32, 32), start + i * 120 * 16, 70 * 16)
        p.setPen(Qt.NoPen)
        core = QColor(c)
        core.setAlpha(int(150 + 105 * pulse) if self.state != "offline" else 90)
        p.setBrush(core)
        p.drawEllipse(QPointF(cx, cy), 8, 8)
        p.end()


class JarvisPanel(QWidget):
    def __init__(self, ctx):
        super().__init__()
        self.ctx = ctx
        j = ctx.jarvis
        self.reactor = ArcReactor()
        self.status = label("", h1=True)
        self.detail = label("", dim=True)
        self.detail.setWordWrap(True)
        self.standalone = label("", dim=True)
        self.connect_btn = button("Connect", self._toggle_connect)
        self.mic = icon_button("mic", ctx.accent, "Push to talk: say one thing to KAIRO", "Talk")
        self.mic.clicked.connect(self._talk)
        self.stop = button("Stop talking", j.stop_speaking)
        self.speak = QCheckBox("Speak replies")
        self.speak.setChecked(ctx.config["jarvis_speak_replies"])
        self.speak.toggled.connect(lambda v: ctx.config.set("jarvis_speak_replies", v))
        self.open_app = button("Open KAIRO app", j.open_jarvis, "Starts KAIRO with its own panel and wake word")
        self.setup_btn = button("Set up KAIRO", self._setup, "Creates KAIRO's Python environment (one time)")

        self.chat = QTextBrowser()
        self.chat.setOpenExternalLinks(True)
        self.input = QLineEdit(placeholderText="Ask KAIRO anything... (Enter to send)")
        self.input.returnPressed.connect(self._send)
        send = icon_button("send", ctx.accent, "Send")
        send.clicked.connect(self._send)

        left = framed(vbox(hbox(self.reactor, vbox(label("KAIRO", accent=True), self.status, spacing=2), None),
                           self.detail, self.standalone, self.connect_btn, self.setup_btn,
                           hbox(self.mic, self.stop), self.speak, self.open_app, None, spacing=6))
        left.setFixedWidth(250)
        right = vbox(self.chat, hbox(self.input, send))
        self.setLayout(hbox(left, right, spacing=10))

        self.history: list[tuple[str, str]] = store.load("jarvis_chat", [])[-40:]
        self._render()
        j.state_changed.connect(self._on_state)
        j.reply.connect(self._on_reply)
        j.heard.connect(self._on_heard)
        j.standalone_changed.connect(self._on_standalone)
        self._on_state(j.state, j.detail)
        self._on_standalone(j.standalone)

    def _on_state(self, state: str, detail: str):
        j = self.ctx.jarvis
        self.reactor.state = state
        names = {"offline": "Offline", "starting": "Starting...", "ready": "Online", "listening": "Listening",
                 "thinking": "Thinking", "speaking": "Speaking", "error": "Problem"}
        self.status.setText(names.get(state, state))
        if not j.found:
            self.detail.setText("KAIRO isn't installed.")
        elif not j.can_chat:
            if j.info["kind"] == "app":
                self.detail.setText("Installed KAIRO app found. Chat from the notch needs the KAIRO source folder; "
                                    "you can still open the app and see its status here.")
            else:
                self.detail.setText(f"Found KAIRO at {j.path}, but it isn't set up yet (no .venv). "
                                    "Click Set up KAIRO once.")
        else:
            self.detail.setText(detail or f"Found at {j.path}. Connect, or just type a message.")
        self.setup_btn.setVisible(j.found and not j.can_chat and j.info["kind"] == "source")
        self.connect_btn.setVisible(j.can_chat)
        self.connect_btn.setText("Disconnect" if state not in ("offline", "error") else "Connect")
        for w in (self.mic, self.stop, self.speak, self.input):
            w.setEnabled(j.can_chat)

    def _on_standalone(self, status: dict):
        if status:
            self.standalone.setText(f"KAIRO app is running · {status.get('state', '?')} · {status.get('backend', '')}")
        else:
            self.standalone.setText("")

    def _toggle_connect(self):
        j = self.ctx.jarvis
        if j.state in ("offline", "error"):
            j.connect_bridge()
        else:
            j.disconnect_bridge()

    def _setup(self):
        cmd = self.ctx.jarvis.setup_command()
        if cmd:
            subprocess.Popen(cmd, creationflags=subprocess.CREATE_NEW_CONSOLE)
            self.detail.setText("Setting up KAIRO in the console window. This tab updates when it's done "
                                "(up to a minute after).")

    def _talk(self):
        self.ctx.jarvis.listen()

    def _send(self):
        text = self.input.text().strip()
        if not text:
            return
        self.input.clear()
        self.ask(text)

    def ask(self, text: str):
        self._add("you", text)
        self.ctx.jarvis.ask(text)

    def _on_heard(self, _id: str, text: str):
        if text:
            self._add("you", "🎙 " + text)

    def _on_reply(self, _id: str, text: str):
        if text:
            self._add("jarvis", text)

    def _add(self, who: str, text: str):
        self.history.append((who, text))
        self.history = self.history[-80:]
        store.save("jarvis_chat", self.history)
        self._render()

    def _render(self):
        a = self.ctx.accent
        rows = []
        for who, text in self.history:
            t = html.escape(text).replace("\n", "<br>")
            if who == "you":
                rows.append(f"<p align=right style='margin:6px 0'><span style='color:{theme.DIM}'>YOU</span><br>{t}</p>")
            else:
                rows.append(f"<p style='margin:6px 0'><span style='color:{a}'>KAIRO</span><br>{t}</p>")
        if not rows:
            rows.append(f"<p style='color:{theme.DIM}'>Say hello. Try “what's the weather?”, “set a reminder in 10 "
                        "minutes to stretch”, or “open Spotify”. Everything KAIRO can do works here.</p>")
        self.chat.setHtml("".join(rows))
        self.chat.moveCursor(QTextCursor.End)


# =========================================================================== DESKTOP (live wallpaper + dock)

class DesktopPanel(QWidget):
    def __init__(self, ctx):
        super().__init__()
        self.ctx = ctx
        c = ctx.config
        wp = ctx.wallpaper

        # ---- live wallpaper
        self.lib = QListWidget()
        self.lib.setViewMode(QListWidget.IconMode)
        self.lib.setIconSize(QSize(160, 90))
        self.lib.setGridSize(QSize(176, 124))
        self.lib.setResizeMode(QListWidget.Adjust)
        self.lib.setMovement(QListWidget.Static)
        self.lib.setWordWrap(True)
        self.lib.itemDoubleClicked.connect(lambda li: wp.set_wallpaper(li.data(Qt.UserRole)))
        self.lib.setAcceptDrops(False)
        imp = button("Import video", self._import)
        imp.setProperty("primary", True)
        self.play_btn = button("Set as wallpaper", self._set)
        self.pause_btn = button("Pause", wp.toggle_pause)
        self.stop_btn = button("Turn off", wp.disable)
        rm = button("Remove", self._remove)
        self.fit = QComboBox()
        self.fit.addItems(["Fill", "Fit", "Stretch"])
        self.fit.setCurrentText(c["wallpaper_fit"].title())
        self.fit.currentTextChanged.connect(lambda t: c.set("wallpaper_fit", t.lower()))
        self.speed = QComboBox()
        self.speed.addItems(["0.5x", "0.75x", "1x", "1.25x", "1.5x", "2x"])
        self.speed.setCurrentText(f"{c['wallpaper_speed']:g}x")
        self.speed.currentTextChanged.connect(lambda t: c.set("wallpaper_speed", float(t[:-1])))
        self.vol = QSlider(Qt.Horizontal)
        self.vol.setRange(0, 100)
        self.vol.setValue(c["wallpaper_volume"])
        self.vol.sliderReleased.connect(lambda: c.set("wallpaper_volume", self.vol.value()))
        self.state = label("", dim=True)

        def check(text, key, tip=""):
            cb = QCheckBox(text)
            cb.setChecked(bool(c[key]))
            cb.setToolTip(tip)
            cb.toggled.connect(lambda v: c.set(key, v))
            return cb

        options = vbox(
            hbox(label("Fit", dim=True), self.fit, label("Speed", dim=True), self.speed),
            check("Mute wallpaper sound", "wallpaper_muted"),
            hbox(label("Volume", dim=True), self.vol),
            check("Pause during full-screen apps and games", "wallpaper_pause_fullscreen"),
            check("Pause on battery", "wallpaper_pause_battery"),
            check("Play on every monitor", "wallpaper_all_screens"),
            None, spacing=8)
        opts = QWidget()
        opts.setLayout(options)
        opts.setFixedWidth(260)
        wall = framed(vbox(
            hbox(label("LIVE WALLPAPER", accent=True), None, self.state),
            hbox(self.lib, opts, spacing=12),
            hbox(imp, self.play_btn, self.pause_btn, self.stop_btn, rm, None),
            spacing=8))

        # ---- dock
        size = QSlider(Qt.Horizontal)
        size.setRange(32, 72)
        size.setValue(c["dock_icon_size"])
        size.sliderReleased.connect(lambda: c.set("dock_icon_size", size.value()))
        mag = QSlider(Qt.Horizontal)
        mag.setRange(100, 220)
        mag.setValue(int(c["dock_magnify"] * 100))
        mag.sliderReleased.connect(lambda: c.set("dock_magnify", mag.value() / 100))
        dock = framed(vbox(
            label("DOCK", accent=True),
            check("Use the dock", "dock_enabled"),
            check("Show the dock only with the island", "dock_follow_island",
                  "The dock slides up when you bring the island down from the top edge"),
            check("Hide the Windows taskbar", "dock_hide_taskbar",
                  "Restored automatically when N0TCH_PIX3L quits. Right-click the clock for tray icons."),
            check("Auto-hide the dock", "dock_autohide", "Slides away; push the mouse to the bottom edge to show it"),
            check("Keep windows above the dock", "dock_reserve_space", "Maximized windows stop above the dock"),
            hbox(label("Size", dim=True), size),
            hbox(label("Magnify", dim=True), mag),
            label("Right-click an app to keep it in the dock. Right-click the clock for tray icons.", dim=True),
            None, spacing=8))
        dock.setFixedWidth(290)
        dock.findChildren(QLabel)[-1].setWordWrap(True)

        self.setLayout(hbox(wall, dock, spacing=10))
        wp.changed.connect(self.refresh)
        c.changed.connect(self._on_config)
        self.refresh()

    def _on_config(self, key: str):
        if key in ("wallpaper_library", "wallpaper_path", "wallpaper_enabled"):
            self.refresh()

    def refresh(self, *_):
        wp = self.ctx.wallpaper
        cur = self.ctx.config["wallpaper_path"]
        sel = self.lib.currentItem().data(Qt.UserRole) if self.lib.currentItem() else cur
        self.lib.clear()
        for path in wp.library:
            thumb = wp.thumb_path(path)
            ico = QIcon(str(thumb)) if thumb.exists() else theme.icon("film", theme.DIM, 48)
            name = Path(path).stem
            li = QListWidgetItem(ico, ("● " if path == cur and wp.running else "") + (name[:22] + "…" if len(name) > 23 else name))
            li.setToolTip(path)
            li.setData(Qt.UserRole, path)
            self.lib.addItem(li)
            if path == sel:
                self.lib.setCurrentItem(li)
        if not wp.library:
            self.state.setText("Import an .mp4 to get started")
        elif not wp.running:
            self.state.setText("Off")
        elif wp.paused_by:
            self.state.setText({"user": "Paused", "fullscreen": "Paused (full-screen app)",
                                "battery": "Paused (on battery)"}[wp.paused_by])
        else:
            self.state.setText("Playing")
        self.pause_btn.setText("Resume" if wp.paused_by else "Pause")
        self.pause_btn.setEnabled(wp.running)
        self.stop_btn.setEnabled(wp.running)

    def _import(self):
        from .wallpaper import VIDEO_FILTER

        paths, _ = QFileDialog.getOpenFileNames(self, "Import live wallpapers", str(Path.home() / "Videos"),
                                                VIDEO_FILTER)
        if paths:
            n = self.ctx.wallpaper.import_files(paths)
            self.ctx.toast("Live wallpaper", f"Imported {n} video(s). Double-click one to set it.", "desktop")
            if n and not self.ctx.wallpaper.running:
                self.ctx.wallpaper.set_wallpaper(paths[0])

    def _set(self):
        li = self.lib.currentItem()
        if li:
            self.ctx.wallpaper.set_wallpaper(li.data(Qt.UserRole))

    def _remove(self):
        li = self.lib.currentItem()
        if li:
            self.ctx.wallpaper.remove(li.data(Qt.UserRole))


# =========================================================================== SETTINGS

class SettingsPanel(QWidget):
    def __init__(self, ctx):
        super().__init__()
        self.ctx = ctx
        c = ctx.config

        swatches = QHBoxLayout()
        swatches.setSpacing(6)
        for name, color in theme.ACCENTS.items():
            b = QToolButton()
            b.setToolTip(name)
            b.setFixedSize(26, 26)
            b.setCursor(Qt.PointingHandCursor)
            border = "#FFFFFF" if color.lower() == c["accent"].lower() else theme.BORDER
            b.setStyleSheet(f"background:{color}; border:2px solid {border}; border-radius:6px;")
            b.clicked.connect(lambda _=False, col=color: c.set("accent", col))
            swatches.addWidget(b)
        swatches.addStretch(1)

        def check(text, key, tip=""):
            cb = QCheckBox(text)
            cb.setChecked(bool(c[key]))
            cb.setToolTip(tip)
            cb.toggled.connect(lambda v: c.set(key, v))
            return cb

        self.city = QLineEdit(c["weather_city"], placeholderText="City for weather (e.g. Boston)")
        self.city.editingFinished.connect(lambda: c.set("weather_city", self.city.text().strip()))

        shape = QComboBox()
        shape.addItems(["Island (floating)", "Notch (attached to the top)"])
        shape.setCurrentIndex(0 if c["shape"] == "island" else 1)
        shape.currentIndexChanged.connect(lambda i: c.set("shape", "island" if i == 0 else "notch"))
        look = framed(vbox(
            label("LOOK & FEEL", accent=True), swatches,
            hbox(label("Shape", dim=True), shape),
            check("Hide the island until the mouse touches the top edge", "island_autohide"),
            check("The bottom edge brings it up too", "reveal_from_bottom"),
            check("Visualizer in the notch", "visualizer"),
            check("Hide during full-screen apps", "hide_in_fullscreen", "Games, videos, presentations"),
            check("Sounds", "sounds", "Soft chimes for timers and alerts"),
            None, spacing=6))

        autostart = QCheckBox("Start with Windows")
        autostart.setChecked(c["autostart"])
        autostart.toggled.connect(ctx.notch.set_autostart)
        general = framed(vbox(
            label("GENERAL", accent=True),
            hbox(label("City", dim=True), self.city),
            check("Use °F and mph", "fahrenheit"),
            autostart,
            self._wrap(label(f"Hotkey: {c['hotkey'].upper()} opens the command bar. Esc closes. "
                             "Ctrl+1..9 switch tabs.", dim=True)),
            hbox(button("Open data folder", lambda: os.startfile(store.DATA_DIR)),
                 button("Quit", ctx.notch.quit_app)),
            None, spacing=6))

        j = ctx.jarvis
        self.jpath = QLineEdit(c["jarvis_path"], placeholderText="Auto-detect (Downloads, Documents, Desktop...)")
        self.jpath.editingFinished.connect(lambda: c.set("jarvis_path", self.jpath.text().strip()))
        browse = button("Browse", self._browse)
        self.jstatus = label("", dim=True)
        self.jstatus.setWordWrap(True)
        jarvis = framed(vbox(
            label("KAIRO ADD-ON", accent=True), self.jstatus,
            hbox(self.jpath, browse),
            check("Auto-connect at startup", "jarvis_auto_connect"),
            None, spacing=6))
        j.found_changed.connect(self._jarvis_status)
        self._jarvis_status()

        self.setLayout(hbox(look, general, jarvis, spacing=10))

    @staticmethod
    def _wrap(lab):
        lab.setWordWrap(True)
        return lab

    def _jarvis_status(self, *_):
        j = self.ctx.jarvis
        if not j.found:
            self.jstatus.setText("Not installed. Install KAIRO (or point to its folder) and a KAIRO tab appears.")
        elif j.info["kind"] == "app":
            self.jstatus.setText(f"Installed app found: {j.path}")
        else:
            self.jstatus.setText(f"Found: {j.path}" + ("" if j.can_chat else " (needs setup - see the KAIRO tab)"))

    def _browse(self):
        d = QFileDialog.getExistingDirectory(self, "Choose the KAIRO folder", str(Path.home()))
        if d:
            self.jpath.setText(d)
            self.ctx.config.set("jarvis_path", d)
