"""Finds KAIRO on this PC and talks to it.

KAIRO is optional: if it isn't installed, N0TCH_PIX3L simply doesn't show the KAIRO tab. It checks again
every minute, so the tab appears by itself once KAIRO is installed.

Two kinds of install are supported:
  source  a KAIRO folder with main.py + tools.py (+ brains.py or pro_brain.py) and its .venv.
          N0TCH_PIX3L starts jarvis_bridge.py with JARVIS's own Python, so you can chat and push-to-talk
          from the notch.
  app     the installed JARVIS.exe. N0TCH_PIX3L shows its live status and can open it.
"""

import json
import logging
import os
import subprocess
import time
import uuid
from pathlib import Path

import psutil
from PySide6.QtCore import QObject, QProcess, QTimer, Signal

BRIDGE = Path(__file__).resolve().parent / "jarvis_bridge.py"
log = logging.getLogger("n0tch.kairo")


def _looks_like_jarvis(d: Path) -> bool:
    return (d / "main.py").is_file() and (d / "tools.py").is_file() and (
        (d / "brains.py").is_file() or (d / "pro_brain.py").is_file())


def find_jarvis(configured: str = "") -> dict | None:
    configured = configured or os.environ.get("N0TCH_KAIRO_PATH", "") or os.environ.get("N0TCH_JARVIS_PATH", "")
    if configured:
        d = Path(configured)
        if _looks_like_jarvis(d):
            return {"kind": "source", "path": d}
        if (d / "JARVIS.exe").is_file() or (d / "KAIRO.exe").is_file():
            return {"kind": "app", "path": d}
    home = Path.home()
    candidates: list[Path] = []
    for base in (home / "Downloads", home / "Desktop", home / "Documents", home, home / "Projects",
                 home / "source" / "repos", home / "OneDrive" / "Desktop", home / "OneDrive" / "Documents"):
        try:
            candidates += [p for p in base.glob("[Jj][Aa][Rr][Vv][Ii][Ss]*") if p.is_dir()]
            candidates += [p for p in base.glob("[Kk][Aa][Ii][Rr][Oo]*") if p.is_dir()]
        except OSError:
            continue
    sources = [c for c in candidates if _looks_like_jarvis(c)]
    if sources:
        # Prefer the newest KAIRO (2.x has brains.py), then the one with a ready .venv.
        sources.sort(key=lambda d: ((d / "brains.py").exists(), (d / ".venv").exists(), d.stat().st_mtime), reverse=True)
        return {"kind": "source", "path": sources[0]}
    local = Path(os.environ.get("LOCALAPPDATA", home / "AppData" / "Local"))
    pf = Path(os.environ.get("ProgramFiles", "C:/Program Files"))
    for exe in (local / "Programs" / "KAIRO" / "KAIRO.exe", pf / "KAIRO" / "KAIRO.exe",
                local / "Programs" / "JARVIS" / "JARVIS.exe", pf / "JARVIS" / "JARVIS.exe"):
        if exe.is_file():
            return {"kind": "app", "path": exe.parent}
    return None


class JarvisLink(QObject):
    found_changed = Signal(bool)
    state_changed = Signal(str, str)       # state (offline/starting/ready/listening/thinking/speaking/error), detail
    reply = Signal(str, str)               # id, text
    heard = Signal(str, str)               # id, text
    announce = Signal(str)
    standalone_changed = Signal(dict)      # status.json of a separately running KAIRO

    def __init__(self, config):
        super().__init__()
        self.config = config
        self.info: dict | None = None
        self.proc: QProcess | None = None
        self.state = "offline"
        self.detail = ""
        self.backend = ""
        self._buf = b""
        self.standalone: dict = {}
        self._detect()
        self._timer = QTimer(self, interval=60_000, timeout=self._detect)
        self._timer.start()
        self._status_timer = QTimer(self, interval=5_000, timeout=self._read_standalone)
        self._status_timer.start()
        config.changed.connect(lambda k: self._detect() if k == "jarvis_path" else None)
        if self.info and config["jarvis_auto_connect"]:
            QTimer.singleShot(3000, self.connect_bridge)

    # ------------------------------------------------------------------ discovery
    @property
    def found(self) -> bool:
        return self.info is not None

    @property
    def path(self) -> Path | None:
        return self.info["path"] if self.info else None

    @property
    def python(self) -> Path | None:
        if not self.info or self.info["kind"] != "source":
            return None
        py = self.info["path"] / ".venv" / "Scripts" / "python.exe"
        return py if py.is_file() else None

    @property
    def can_chat(self) -> bool:
        return self.python is not None

    def _detect(self):
        was = self.found
        old_path = self.path
        self.info = find_jarvis(self.config["jarvis_path"])
        if self.found != was or self.path != old_path:
            if old_path and self.path != old_path:
                self.disconnect_bridge()
            self.found_changed.emit(self.found)

    def _status_file(self) -> Path | None:
        if not self.info:
            return None
        if self.info["kind"] == "source":
            return self.info["path"] / "data" / "status.json"
        local = Path(os.environ.get("LOCALAPPDATA", ""))
        new = local / "KAIRO" / "data" / "status.json"   # KAIRO moved its data here from the old JARVIS folder
        return new if new.exists() or not (local / "JARVIS").exists() else local / "JARVIS" / "data" / "status.json"

    def _check_pending_timers(self):
        """Timers set through the notch live in the assistant's reminders.json and are rung by the bridge.
        If any are waiting, make sure the bridge is running, even when auto-connect is off."""
        if self.proc is not None or not self.can_chat or self.standalone:
            return
        f = self.info["path"] / "data" / "reminders.json"
        try:
            st = f.stat()
        except OSError:
            return
        key = (st.st_mtime, st.st_size)
        if key != getattr(self, "_rem_key", None):
            self._rem_key = key
            try:
                self._rem_pending = bool(json.loads(f.read_text("utf-8") or "[]"))
            except (ValueError, OSError):
                self._rem_pending = False
        if self._rem_pending:
            log.info("KAIRO has pending timers: starting the bridge so they can ring")
            self.connect_bridge()

    def _read_standalone(self):
        self._check_pending_timers()
        f = self._status_file()
        status = {}
        if f and f.is_file():
            try:
                data = json.loads(f.read_text("utf-8"))
                if psutil.pid_exists(int(data.get("pid", -1))) and time.time() - f.stat().st_mtime < 180:
                    status = data
            except (ValueError, OSError):
                pass
        if status != self.standalone:
            self.standalone = status
            self.standalone_changed.emit(status)

    # ------------------------------------------------------------------ bridge process
    def connect_bridge(self):
        if self.proc is not None or not self.can_chat:
            return
        self._set_state("starting", "Waking KAIRO up...")
        self.proc = QProcess(self)
        self.proc.setWorkingDirectory(str(self.path))
        env = self.proc.processEnvironment()
        if env.isEmpty():
            from PySide6.QtCore import QProcessEnvironment

            env = QProcessEnvironment.systemEnvironment()
        env.insert("PYTHONIOENCODING", "utf-8")
        env.insert("PYTHONUNBUFFERED", "1")
        self.proc.setProcessEnvironment(env)
        self.proc.readyReadStandardOutput.connect(self._read)
        self.proc.readyReadStandardError.connect(self._drain_stderr)
        self.proc.finished.connect(self._finished)
        self.proc.errorOccurred.connect(lambda err: self._set_state("error", f"Couldn't start KAIRO ({err.name})"))
        self.proc.start(str(self.python), [str(BRIDGE), str(self.path)])

    def disconnect_bridge(self):
        if self.proc is None:
            return
        proc, self.proc = self.proc, None
        try:
            proc.finished.disconnect(self._finished)
        except (RuntimeError, TypeError):
            pass
        try:
            proc.write(b'{"cmd": "quit"}\n')
            proc.closeWriteChannel()
            if not proc.waitForFinished(3000):
                proc.kill()
        except RuntimeError:
            pass
        self._set_state("offline", "")

    def _drain_stderr(self):
        if not self.proc:
            return
        data = bytes(self.proc.readAllStandardError()).decode("utf-8", "replace")
        self.stderr_tail = (getattr(self, "stderr_tail", "") + data)[-4000:]

    def _finished(self, code, _status):
        tail = getattr(self, "stderr_tail", "").strip().splitlines()
        self.proc = None
        if self.state not in ("offline", "error"):
            self._set_state("error", f"KAIRO stopped (code {code}). " + (tail[-1] if tail else ""))

    def _read(self):
        if not self.proc:
            return
        self._buf += bytes(self.proc.readAllStandardOutput())
        while b"\n" in self._buf:
            line, self._buf = self._buf.split(b"\n", 1)
            try:
                msg = json.loads(line.decode("utf-8", "replace"))
            except ValueError:
                continue
            self._handle(msg)

    def _handle(self, msg: dict):
        ev = msg.get("event")
        if ev == "ready":
            self.backend = msg.get("backend", "")
            self._set_state("ready", f"Online · {self.backend}")
        elif ev == "fatal":
            self._set_state("error", msg.get("text", "KAIRO couldn't start"))
        elif ev == "listening":
            self._set_state("listening", "Listening...")
        elif ev == "heard":
            self.heard.emit(msg.get("id", ""), msg.get("text", ""))
            if not msg.get("text"):
                self._set_state("ready", "Didn't catch that")
        elif ev == "thinking":
            self._set_state("thinking", "Thinking...")
        elif ev == "reply":
            self.reply.emit(msg.get("id", ""), msg.get("text", ""))
            self._set_state("ready", f"Online · {self.backend}")
        elif ev == "error":
            self.reply.emit(msg.get("id", ""), "⚠ " + msg.get("text", "error"))
            self._set_state("ready", f"Online · {self.backend}")
        elif ev == "announce":
            self.announce.emit(msg.get("text", ""))
        elif ev == "speaking":
            if msg.get("on"):
                self._set_state("speaking", "Speaking...")
            elif self.state == "speaking":
                self._set_state("ready", f"Online · {self.backend}")

    def _send(self, msg: dict) -> str:
        msg.setdefault("id", uuid.uuid4().hex[:8])
        if self.proc is None:
            self.connect_bridge()
        if self.proc is not None:
            self.proc.write((json.dumps(msg) + "\n").encode("utf-8"))
        return msg["id"]

    def ask(self, text: str) -> str:
        return self._send({"cmd": "ask", "text": text, "speak": self.config["jarvis_speak_replies"]})

    def listen(self) -> str:
        return self._send({"cmd": "listen", "speak": self.config["jarvis_speak_replies"]})

    def stop_speaking(self):
        if self.proc is not None:
            self._send({"cmd": "stop"})

    def _set_state(self, state: str, detail: str):
        self.state, self.detail = state, detail
        self.state_changed.emit(state, detail)

    # ------------------------------------------------------------------ the standalone KAIRO app
    def open_jarvis(self):
        """Start KAIRO (or, if it's already running, it shows its own panel)."""
        if not self.info:
            return
        d = self.info["path"]
        if self.info["kind"] == "app":
            os.startfile(str(d / "KAIRO.exe" if (d / "KAIRO.exe").is_file() else d / "JARVIS.exe"))
        elif (d / "start_jarvis.bat").is_file():
            subprocess.Popen(["cmd", "/c", "start", "", str(d / "start_jarvis.bat")], cwd=str(d),
                             creationflags=subprocess.CREATE_NO_WINDOW)
        elif self.python:
            subprocess.Popen([str(self.python), "main.py"], cwd=str(d))

    def setup_command(self) -> list[str] | None:
        """For a KAIRO folder without its .venv: the command that creates it (shown in a console window)."""
        if not self.info or self.info["kind"] != "source":
            return None
        d = self.info["path"]
        req = "requirements.txt" if (d / "requirements.txt").is_file() else None
        steps = "py -3.12 -m venv .venv && .venv\\Scripts\\python.exe -m pip install --upgrade pip"
        if req:
            steps += f" && .venv\\Scripts\\python.exe -m pip install -r {req}"
        else:
            steps += (" && .venv\\Scripts\\python.exe -m pip install anthropic claude-agent-sdk SpeechRecognition"
                      " PyAudio pycaw comtypes psutil pillow")
        return ["cmd", "/k", f"cd /d \"{d}\" && echo Setting up KAIRO... && {steps} && echo. && echo Done. "
                             "You can close this window."]
