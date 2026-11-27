@echo off
rem Starts N0TCH_PIX3L with no console window.
cd /d "%~dp0"
if not exist ".venv\Scripts\pythonw.exe" call setup.bat
start "" ".venv\Scripts\pythonw.exe" n0tch_pix3l.py
