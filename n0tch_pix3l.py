"""N0TCH_PIX3L - a macOS-style Dynamic Island and dock for Windows, with an optional KAIRO add-on.

Run:  .venv\Scripts\pythonw.exe n0tch_pix3l.py     (no console window)
      .venv\Scripts\python.exe  n0tch_pix3l.py     (with a console, for debugging)
"""

import sys

from n0tch.app import main

if __name__ == "__main__":
    sys.exit(main())
