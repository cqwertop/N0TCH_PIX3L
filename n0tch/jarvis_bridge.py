"""Runs inside JARVIS's own Python (its .venv) and lets N0TCH_PIX3L talk to it.

    <JARVIS>\\.venv\\Scripts\\python.exe jarvis_bridge.py <JARVIS folder>

Protocol: one JSON object per line.
  in : {"cmd": "ask", "id": "...", "text": "...", "speak": true}
       {"cmd": "listen", "id": "...", "speak": true}      push-to-talk: record one command, then answer it
       {"cmd": "stop"}                                    stop speaking
       {"cmd": "quit"}
  out: {"event": "ready", "backend": "..."} | {"event": "thinking", "id"} | {"event": "listening", "id"}
       {"event": "heard", "id", "text"} | {"event": "reply", "id", "text"} | {"event": "error", "id", "text"}
       {"event": "announce", "text"} | {"event": "speaking", "on": bool} | {"event": "fatal", "text"}

JARVIS's own prints and logs go to stderr so they can't corrupt the protocol on stdout.
"""

import json
import os
import queue
import re
import sys
import threading
import traceback
from pathlib import Path

OUT = sys.stdout
sys.stdout = sys.stderr
# Don't let N0TCH_PIX3L's own modules (next to this file) shadow JARVIS's.
_here = Path(__file__).resolve().parent
sys.path[:] = [p for p in sys.path if p and Path(p).resolve() != _here]
_out_lock = threading.Lock()


def emit(**msg):
    with _out_lock:
        OUT.write(json.dumps(msg) + "\n")
        OUT.flush()


def start_timers(tools):
    """Timers/reminders set from the notch must ring even when the assistant's own app isn't running:
    its main.py starts this checker, so the bridge has to as well (it loads saved ones and rings any overdue)."""
    start = getattr(tools, "start_reminder_service", None)
    if start is None:
        return
    try:
        start()
    except Exception as exc:
        print(f"[bridge] reminders: {exc!r}")


def clean(text: str) -> str:
    text = re.sub(r"https?://\S+", "", text or "")
    text = re.sub(r"[*_#`>]+", "", text)
    return re.sub(r"\s+", " ", text).strip()


class Jarvis:
    def __init__(self, folder: Path):
        sys.path.insert(0, str(folder))
        os.chdir(folder)
        self.speaker = None
        self.listener = None
        self.mic_index = None
        self.is_silent = lambda reply: False
        try:
            import brains  # noqa: F401  (JARVIS 2.x)
            self._setup_modern()
        except ImportError as exc:
            if getattr(exc, "name", "") != "brains":
                raise
            self._setup_legacy()

    def _setup_modern(self):
        import brains
        import settings as settings_mod
        import tools

        s = settings_mod.load()
        tools.init(s)
        try:
            import credentials

            credentials.load_into_environment()
        except Exception as exc:
            print(f"[bridge] credentials: {exc!r}")
        try:
            import conversation

            self.is_silent = conversation.is_silent_reply
        except Exception:
            pass
        tools.announce = lambda text: emit(event="announce", text=clean(str(text)))
        start_timers(tools)
        backend = brains.choose_backend(s)
        self.brain = brains.make_brain(s, backend)
        self.backend = getattr(self.brain, "name", backend)
        self._voice_settings = s.get("voice")
        self._mic_name = s.get("microphone_name") or ""

    def _setup_legacy(self):
        import main
        import tools

        tools.announce = lambda text: emit(event="announce", text=clean(str(text)))
        start_timers(tools)
        if os.environ.get("ANTHROPIC_API_KEY"):
            self.brain = main.Brain()
            self.backend = "Claude API"
        else:
            from pro_brain import ProBrain

            self.brain = ProBrain(model=getattr(main, "PRO_MODEL", "sonnet"), system_prompt=main.SYSTEM_PROMPT)
            self.backend = "Claude (your plan)"
        self._voice_settings = None
        self._mic_name = ""

    # voice is optional and created on first use (it needs a microphone / speakers)
    def get_speaker(self):
        if self.speaker is None:
            import voice

            if self._voice_settings is not None and hasattr(voice.Speaker, "from_settings"):
                self.speaker = voice.Speaker.from_settings(self._voice_settings)
            else:
                self.speaker = voice.Speaker()
            if hasattr(self.speaker, "on_state"):
                self.speaker.on_state = lambda on: emit(event="speaking", on=bool(on))
        return self.speaker

    def get_listener(self):
        if self.listener is None:
            import voice

            if self._mic_name and hasattr(voice, "list_microphones"):
                names = voice.list_microphones()
                self.mic_index = next((i for i, n in enumerate(names) if n == self._mic_name), None)
            self.listener = voice.Listener(device_index=self.mic_index)
        return self.listener

    def ask(self, text: str) -> str | None:
        reply = self.brain.ask(text)
        if self.is_silent(reply):
            return None
        return clean(reply) or "Done."

    def speak(self, text: str):
        try:
            self.get_speaker().say(text, wait=False)
        except TypeError:
            threading.Thread(target=self.get_speaker().say, args=(text,), daemon=True).start()
        except Exception as exc:
            print(f"[bridge] speech failed: {exc!r}")

    def stop(self):
        if self.speaker is not None and hasattr(self.speaker, "stop"):
            self.speaker.stop()


def friendly(exc: Exception) -> str:
    text = str(exc)
    if "limit" in text.lower():
        return "I've hit the usage limit on your Claude plan. It resets in a few hours."
    if "auth" in type(exc).__name__.lower() or "api key" in text.lower():
        return "My AI sign-in isn't working. Check KAIRO's settings."
    if "connect" in type(exc).__name__.lower():
        return "I can't reach my servers right now. Check the internet connection."
    return f"Something went wrong: {type(exc).__name__}: {text[:200]}"


def main():
    folder = Path(sys.argv[1]).resolve()
    try:
        jarvis = Jarvis(folder)
    except Exception as exc:
        traceback.print_exc()
        emit(event="fatal", text=f"{type(exc).__name__}: {exc}")
        return 1
    emit(event="ready", backend=jarvis.backend)

    jobs: "queue.Queue[dict]" = queue.Queue()

    def worker():
        while True:
            job = jobs.get()
            jid = job.get("id", "")
            try:
                text = job.get("text", "")
                if job["cmd"] == "listen":
                    emit(event="listening", id=jid)
                    heard = jarvis.get_listener().listen(timeout=8)
                    if not heard:
                        emit(event="heard", id=jid, text="")
                        continue
                    emit(event="heard", id=jid, text=heard)
                    text = heard
                emit(event="thinking", id=jid)
                reply = jarvis.ask(text)
                emit(event="reply", id=jid, text=reply or "")
                if reply and job.get("speak"):
                    jarvis.speak(reply)
            except Exception as exc:
                traceback.print_exc()
                emit(event="error", id=jid, text=friendly(exc))

    threading.Thread(target=worker, daemon=True).start()

    for line in sys.stdin:
        try:
            msg = json.loads(line)
        except ValueError:
            continue
        cmd = msg.get("cmd")
        if cmd in ("ask", "listen"):
            jobs.put(msg)
        elif cmd == "stop":
            jarvis.stop()
        elif cmd == "quit":
            break
    if hasattr(jarvis.brain, "close"):
        try:
            jarvis.brain.close()
        except Exception:
            pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
