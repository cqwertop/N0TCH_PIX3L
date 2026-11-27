"""Colours, fonts, the stylesheet and the vector icon set (24x24 line icons, drawn as SVG)."""

from functools import lru_cache

from PySide6.QtCore import QByteArray, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QIcon, QPainter, QPainterPath, QPixmap
from PySide6.QtSvg import QSvgRenderer

ACCENTS = {
    "Ocean": "#4F8BFF",
    "Mint": "#34D399",
    "Violet": "#8B5CF6",
    "Rose": "#F43F5E",
    "Amber": "#F59E0B",
    "Cyan": "#22D3EE",
    "Graphite": "#E5E7EB",
}
DEFAULT_ACCENT = "#4F8BFF"

BG = "#000000"          # the notch is true black, like a hardware notch
PANEL = "#111114"
PANEL_HI = "#1A1A1F"
BORDER = "#25252C"
TEXT = "#F2F2F5"
DIM = "#8E8E99"
FAMILY = "Segoe UI Variable Text"
FAMILY_DISPLAY = "Segoe UI Variable Display"
FONT_CSS = f"'{FAMILY}'"   # one family only: a fallback list makes Qt load data for every installed font (~25 MB)


def font(size: float = 10, weight: QFont.Weight = QFont.Normal, display: bool = False) -> QFont:
    f = QFont(FAMILY_DISPLAY if display else FAMILY)
    f.setPointSizeF(size)
    f.setWeight(weight)
    f.setStyleStrategy(QFont.PreferAntialias)
    return f


# Line icons: "path data" or ("fill", "path data") for solid icons.
ICONS = {
    "home": "M3 10.5 12 3l9 7.5V20a1 1 0 0 1-1 1h-5v-6h-6v6H4a1 1 0 0 1-1-1z",
    "clip": "M9 3h6v3H9z M8 4.5H6.5A1.5 1.5 0 0 0 5 6v13.5A1.5 1.5 0 0 0 6.5 21h11a1.5 1.5 0 0 0 1.5-1.5V6a1.5 1.5 0 0 0-1.5-1.5H16 M9 11h6 M9 15h4",
    "shelf": "M3 7.5A1.5 1.5 0 0 1 4.5 6h4l2 2h9A1.5 1.5 0 0 1 21 9.5v8a1.5 1.5 0 0 1-1.5 1.5h-15A1.5 1.5 0 0 1 3 17.5z",
    "tasks": "M12 3a9 9 0 1 0 9 9 M8.5 11.5l3 3L21 5",
    "notes": "M4 20h4L19 9l-4-4L4 16z M14 6l4 4",
    "launch": "M10.5 4a6.5 6.5 0 1 1 0 13a6.5 6.5 0 1 1 0-13z M20 20l-4.8-4.8",
    "system": "M3 12h4l3-8 4 16 3-8h4",
    "pet": "M12 20s-7.5-4.6-7.5-10.2A4.2 4.2 0 0 1 12 7.2a4.2 4.2 0 0 1 7.5 2.6C19.5 15.4 12 20 12 20z",
    "game": "M7 7h10a5 5 0 0 1 5 5v1.5a3.5 3.5 0 0 1-6.2 2.2L14.5 14h-5l-1.3 1.7A3.5 3.5 0 0 1 2 13.5V12a5 5 0 0 1 5-5z M7.5 10v4 M5.5 12h4 M15.5 11h.01 M18 13h.01",
    "jarvis": "M12 3a9 9 0 1 1 0 18a9 9 0 1 1 0-18z M12 8a4 4 0 1 1 0 8a4 4 0 1 1 0-8z M12 3v2 M12 19v2 M3 12h2 M19 12h2",
    "settings": "M4 7h9 M17 7h3 M4 17h3 M11 17h9 M15 5v4 M9 15v4",
    "desktop": "M4 4.5h16A1.5 1.5 0 0 1 21.5 6v10a1.5 1.5 0 0 1-1.5 1.5H4A1.5 1.5 0 0 1 2.5 16V6A1.5 1.5 0 0 1 4 4.5z M2.5 13.5l5-4.5 4.5 4 3-2.5 6.5 5 M9 21h6 M12 17.5V21",
    "play": ("fill", "M7.5 4.6c0-.8.9-1.3 1.6-.9l10.3 6.6c.6.4.6 1.3 0 1.7L9.1 18.6c-.7.4-1.6-.1-1.6-.9z"),
    "pause": ("fill", "M6.5 4h3a1 1 0 0 1 1 1v14a1 1 0 0 1-1 1h-3a1 1 0 0 1-1-1V5a1 1 0 0 1 1-1z M14.5 4h3a1 1 0 0 1 1 1v14a1 1 0 0 1-1 1h-3a1 1 0 0 1-1-1V5a1 1 0 0 1 1-1z"),
    "next": ("fill", "M4.5 6.2c0-.8.9-1.3 1.5-.8l8 5.8c.6.4.6 1.2 0 1.6l-8 5.8c-.6.5-1.5 0-1.5-.8z M16.5 5h2a1 1 0 0 1 1 1v12a1 1 0 0 1-1 1h-2a1 1 0 0 1-1-1V6a1 1 0 0 1 1-1z"),
    "prev": ("fill", "M19.5 6.2c0-.8-.9-1.3-1.5-.8l-8 5.8c-.6.4-.6 1.2 0 1.6l8 5.8c.6.5 1.5 0 1.5-.8z M7.5 5h-2a1 1 0 0 0-1 1v12a1 1 0 0 0 1 1h2a1 1 0 0 0 1-1V6a1 1 0 0 0-1-1z"),
    "pin": "M12 16.5V21 M8.5 3h7l-1 5.5 3 4H6.5l3-4z",
    "mic": "M12 3a3 3 0 0 1 3 3v6a3 3 0 0 1-6 0V6a3 3 0 0 1 3-3z M5.5 11a6.5 6.5 0 0 0 13 0 M12 17.5V21",
    "send": "M4 12 20 4l-6 16-3-7z M11 13l9-9",
    "phone": "M8 2.5h8A1.5 1.5 0 0 1 17.5 4v16a1.5 1.5 0 0 1-1.5 1.5H8A1.5 1.5 0 0 1 6.5 20V4A1.5 1.5 0 0 1 8 2.5z M11 18h2",
    "x": "M6 6l12 12 M18 6 6 18",
    "plus": "M12 5v14 M5 12h14",
    "bolt": "M13 2 4 14h7l-1 8 9-12h-7z",
    "sun": "M12 8a4 4 0 1 1 0 8a4 4 0 1 1 0-8z M12 2v2 M12 20v2 M4.9 4.9l1.4 1.4 M17.7 17.7l1.4 1.4 M2 12h2 M20 12h2 M4.9 19.1l1.4-1.4 M17.7 6.3l1.4-1.4",
    "moon": "M20 14.5A8 8 0 1 1 9.5 4a6.5 6.5 0 0 0 10.5 10.5z",
    "cloud": "M7 18.5h10a4 4 0 0 0 .5-7.97A6 6 0 0 0 6 10a4.25 4.25 0 0 0 1 8.5z",
    "rain": "M7 15h10a4 4 0 0 0 .5-7.97A6 6 0 0 0 6 6.5 4.25 4.25 0 0 0 7 15z M8.5 18l-1 2.5 M12.5 18l-1 2.5 M16.5 18l-1 2.5",
    "snow": "M7 15h10a4 4 0 0 0 .5-7.97A6 6 0 0 0 6 6.5 4.25 4.25 0 0 0 7 15z M8 19h.01 M12 20.5h.01 M16 19h.01",
    "storm": "M7 15h10a4 4 0 0 0 .5-7.97A6 6 0 0 0 6 6.5 4.25 4.25 0 0 0 7 15z M12.5 15.5l-2 3.5h3l-1.5 3",
    "fog": "M4 9h16 M4 13h16 M6 17h12",
    "battery": "M3 8.5A1.5 1.5 0 0 1 4.5 7h12A1.5 1.5 0 0 1 18 8.5v7a1.5 1.5 0 0 1-1.5 1.5h-12A1.5 1.5 0 0 1 3 15.5z M21 11v2",
    "trash": "M4 7h16 M9.5 7V4.5h5V7 M6 7l1 13h10l1-13",
    "eye": "M12 5.5c5 0 9 6.5 9 6.5s-4 6.5-9 6.5S3 12 3 12s4-6.5 9-6.5z M12 9.5a2.5 2.5 0 1 1 0 5a2.5 2.5 0 1 1 0-5z",
    "dropper": "M14.5 4.5l5 5 M17 7l-9.5 9.5L4 20l3.5-3.5 M12 7l5 5 M16 3.5a2.1 2.1 0 0 1 3 0l1.5 1.5a2.1 2.1 0 0 1 0 3",
    "volume": "M4 9.5h3.5L12 5.5v13l-4.5-4H4z M15.5 9a4.5 4.5 0 0 1 0 6 M18.5 6.5a8 8 0 0 1 0 11",
    "mute": "M4 9.5h3.5L12 5.5v13l-4.5-4H4z M16 9.5l5 5 M21 9.5l-5 5",
    "windows": ("fill", "M3.5 4.5h7.5v7.2H3.5z M13 4.5h7.5v7.2H13z M3.5 12.8h7.5V20H3.5z M13 12.8h7.5V20H13z"),
    "lock": "M6.5 10.5h11a1 1 0 0 1 1 1v8a1 1 0 0 1-1 1h-11a1 1 0 0 1-1-1v-8a1 1 0 0 1 1-1z M8.5 10.5V7.5a3.5 3.5 0 0 1 7 0v3",
    "screenshot": "M4 8.5V5a1 1 0 0 1 1-1h3.5 M15.5 4H19a1 1 0 0 1 1 1v3.5 M20 15.5V19a1 1 0 0 1-1 1h-3.5 M8.5 20H5a1 1 0 0 1-1-1v-3.5",
    "wifi": "M2.5 9a14 14 0 0 1 19 0 M5.5 12.5a9.5 9.5 0 0 1 13 0 M8.8 15.8a5 5 0 0 1 6.4 0 M12 19.5h.01",
    "bluetooth": "M7 7.5l10 9-5 4.5V3l5 4.5-10 9",
    "coffee": "M4 9h13v5a5 5 0 0 1-5 5H9a5 5 0 0 1-5-5z M17 11h1.5a2.5 2.5 0 0 1 0 5H17 M8.5 3v3 M12.5 3v3",
    "power": "M12 3v8 M6.3 6.8a8 8 0 1 0 11.4 0",
    "layers": "M12 3 3 8l9 5 9-5z M3 13l9 5 9-5",
    "film": "M4.5 4h15A1.5 1.5 0 0 1 21 5.5v13a1.5 1.5 0 0 1-1.5 1.5h-15A1.5 1.5 0 0 1 3 18.5v-13A1.5 1.5 0 0 1 4.5 4z M7 4v16 M17 4v16 M3 9h4 M3 15h4 M17 9h4 M17 15h4",
    "upload": "M12 15V4 M7.5 8.5 12 4l4.5 4.5 M4 15v3.5A1.5 1.5 0 0 0 5.5 20h13a1.5 1.5 0 0 0 1.5-1.5V15",
    "dock": "M4 4.5h16A1.5 1.5 0 0 1 21.5 6v12a1.5 1.5 0 0 1-1.5 1.5H4A1.5 1.5 0 0 1 2.5 18V6A1.5 1.5 0 0 1 4 4.5z M6.5 16h11",
    "desktop_show": "M3 5h18v11H3z M8 20h8",
    "bell": "M6 16V11a6 6 0 0 1 12 0v5l1.5 2h-15z M10 20.5a2 2 0 0 0 4 0",
    "copy": "M9 9h10.5A1.5 1.5 0 0 1 21 10.5V20a1 1 0 0 1-1 1H10.5A1.5 1.5 0 0 1 9 19.5z M15 9V4.5A1.5 1.5 0 0 0 13.5 3H4.5A1.5 1.5 0 0 0 3 4.5v9A1.5 1.5 0 0 0 4.5 15H9",
}


@lru_cache(maxsize=512)
def _svg(name: str, color: str, stroke: float) -> bytes:
    spec = ICONS[name]
    if isinstance(spec, tuple):
        body = f'<path d="{spec[1]}" fill="{color}"/>'
    else:
        body = (f'<path d="{spec}" fill="none" stroke="{color}" stroke-width="{stroke}" '
                f'stroke-linecap="round" stroke-linejoin="round"/>')
    return f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24">{body}</svg>'.encode()


def icon_pixmap(name: str, color: str, size: int = 18, stroke: float = 1.8, dpr: float = 2.0) -> QPixmap:
    if name not in ICONS:
        name = "bolt"
    pm = QPixmap(int(size * dpr), int(size * dpr))
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    QSvgRenderer(QByteArray(_svg(name, color, stroke))).render(p, QRectF(0, 0, size * dpr, size * dpr))
    p.end()
    pm.setDevicePixelRatio(dpr)
    return pm


def icon(name: str, color: str, size: int = 18) -> QIcon:
    return QIcon(icon_pixmap(name, color, size))


def notch_path(w: float, h: float, bottom_radius: float, flare: float = 9) -> QPainterPath:
    """The notch outline: flush with the top of the screen, with soft outward flares at the top corners
    (like a MacBook's) and rounded bottom corners."""
    r = min(bottom_radius, h / 2, (w - 2 * flare) / 2)
    p = QPainterPath()
    p.moveTo(0, 0)
    p.cubicTo(flare * 0.6, 0, flare, flare * 0.4, flare, flare)
    p.lineTo(flare, h - r)
    p.cubicTo(flare, h - r * 0.45, flare + r * 0.45, h, flare + r, h)
    p.lineTo(w - flare - r, h)
    p.cubicTo(w - flare - r * 0.45, h, w - flare, h - r * 0.45, w - flare, h - r)
    p.lineTo(w - flare, flare)
    p.cubicTo(w - flare, flare * 0.4, w - flare * 0.6, 0, w, 0)
    p.closeSubpath()
    return p


def with_alpha(color: str, alpha: int) -> QColor:
    c = QColor(color)
    c.setAlpha(alpha)
    return c


def _resolve_families():
    """Use Segoe UI Variable where Windows has it (Windows 11), plain Segoe UI otherwise."""
    global FAMILY, FAMILY_DISPLAY, FONT_CSS
    from PySide6.QtGui import QFontDatabase

    if not QFontDatabase.hasFamily(FAMILY):
        FAMILY = FAMILY_DISPLAY = "Segoe UI"
        FONT_CSS = "'Segoe UI'"


def stylesheet(accent: str) -> str:
    _resolve_families()
    a = QColor(accent)
    rgb = f"{a.red()},{a.green()},{a.blue()}"
    return f"""
    * {{ font-family: {FONT_CSS}; font-size: 13px; color: {TEXT}; }}
    QWidget#expanded {{ background: transparent; }}
    QLabel {{ background: transparent; }}
    QLabel[dim="true"] {{ color: {DIM}; font-size: 12px; }}
    QLabel[h1="true"] {{ font-size: 15px; font-weight: 600; }}
    QLabel[big="true"] {{ font-family: '{FAMILY_DISPLAY}'; font-size: 30px; font-weight: 600; }}
    QLabel[accent="true"] {{ color: {accent}; font-size: 11px; font-weight: 600; letter-spacing: 1px; }}
    QFrame[card="true"] {{ background: {PANEL}; border: 1px solid rgba(255,255,255,13); border-radius: 16px; }}
    QPushButton, QToolButton {{
        background: rgba(255,255,255,15); border: 1px solid rgba(255,255,255,12); border-radius: 10px;
        padding: 6px 12px;
    }}
    QPushButton:hover, QToolButton:hover {{ background: rgba(255,255,255,26); }}
    QPushButton:pressed, QToolButton:pressed {{ background: rgba({rgb},90); }}
    QPushButton:checked, QToolButton:checked {{ background: rgba({rgb},70); border-color: rgba({rgb},140); }}
    QPushButton[primary="true"] {{ background: {accent}; color: #000; border: none; font-weight: 600; }}
    QPushButton[primary="true"]:hover {{ background: rgba({rgb},220); }}
    QPushButton[flat="true"], QToolButton[flat="true"] {{ background: transparent; border: none; padding: 5px; border-radius: 9px; }}
    QPushButton[flat="true"]:hover, QToolButton[flat="true"]:hover {{ background: rgba(255,255,255,20); }}
    QToolButton[tab="true"] {{ background: transparent; border: none; border-radius: 10px; padding: 7px; }}
    QToolButton[tab="true"]:hover {{ background: rgba(255,255,255,18); }}
    QToolButton[tab="true"]:checked {{ background: rgba(255,255,255,30); }}
    QLineEdit, QPlainTextEdit, QTextEdit, QSpinBox, QComboBox, QTimeEdit {{
        background: rgba(255,255,255,10); border: 1px solid rgba(255,255,255,14); border-radius: 10px;
        padding: 6px 10px; selection-background-color: {accent}; selection-color: #000;
    }}
    QLineEdit:focus, QPlainTextEdit:focus, QTextEdit:focus, QSpinBox:focus, QComboBox:focus, QTimeEdit:focus {{
        border-color: rgba({rgb},200);
    }}
    QComboBox::drop-down {{ border: none; width: 18px; }}
    QComboBox QAbstractItemView {{ background: {PANEL_HI}; border: 1px solid {BORDER}; border-radius: 8px;
        selection-background-color: rgba({rgb},90); }}
    QListWidget {{ background: transparent; border: none; outline: none; }}
    QListWidget::item {{ background: rgba(255,255,255,8); border: 1px solid transparent; border-radius: 10px;
        padding: 7px; margin: 2px 0; }}
    QListWidget::item:hover {{ background: rgba(255,255,255,16); }}
    QListWidget::item:selected {{ background: rgba({rgb},55); border-color: rgba({rgb},120); color: {TEXT}; }}
    QCheckBox {{ spacing: 10px; background: transparent; }}
    QCheckBox::indicator {{ width: 30px; height: 16px; border-radius: 8px; background: rgba(255,255,255,30);
        image: none; }}
    QCheckBox::indicator:checked {{ background: {accent}; }}
    QSlider::groove:horizontal {{ height: 4px; background: rgba(255,255,255,30); border-radius: 2px; }}
    QSlider::sub-page:horizontal {{ background: {accent}; border-radius: 2px; }}
    QSlider::handle:horizontal {{ width: 14px; height: 14px; margin: -5px 0; background: #FFFFFF; border-radius: 7px; }}
    QProgressBar {{ background: rgba(255,255,255,25); border: none; border-radius: 2px; height: 4px; }}
    QProgressBar::chunk {{ background: {accent}; border-radius: 2px; }}
    QScrollArea {{ background: transparent; border: none; }}
    QScrollBar:vertical {{ background: transparent; width: 6px; margin: 2px; }}
    QScrollBar::handle:vertical {{ background: rgba(255,255,255,40); border-radius: 3px; min-height: 24px; }}
    QScrollBar::handle:vertical:hover {{ background: rgba(255,255,255,80); }}
    QScrollBar::add-line, QScrollBar::sub-line {{ height: 0; width: 0; }}
    QScrollBar:horizontal {{ height: 0; }}
    QToolTip {{ background: {PANEL_HI}; color: {TEXT}; border: 1px solid {BORDER}; border-radius: 6px; padding: 5px 8px; }}
    QMenu {{ background: {PANEL_HI}; border: 1px solid {BORDER}; border-radius: 10px; padding: 6px; }}
    QMenu::item {{ padding: 7px 22px; border-radius: 6px; }}
    QMenu::item:selected {{ background: rgba({rgb},80); }}
    QMenu::separator {{ height: 1px; background: {BORDER}; margin: 4px 8px; }}
    """
