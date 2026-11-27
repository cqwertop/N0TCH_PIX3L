@echo off
rem One-time setup: creates .venv and installs what N0TCH_PIX3L needs.
cd /d "%~dp0"
py -3.12 -m venv .venv || python -m venv .venv
".venv\Scripts\python.exe" -m pip install --upgrade pip
".venv\Scripts\python.exe" -m pip install -r requirements.txt
echo.
echo Setup done. Run start.bat to launch N0TCH_PIX3L.
