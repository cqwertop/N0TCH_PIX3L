# N0TCH_PIX3L

A pixel-art notch for the top of a Windows screen, similar to the MacBook notch and Dynamic Island, with an optional KAIRO add-on.

## Install

**Installer (no Python needed):** download `N0TCH_PIX3L_1.0.0.0_x64.msixbundle` and `N0TCH_PIX3L.cer` from the [latest release](../../releases/latest). The package is signed with a self-signed certificate, so Windows has to trust that certificate once:

1. Open PowerShell **as administrator** in the folder you downloaded to and run:
   `Import-Certificate -FilePath .\N0TCH_PIX3L.cer -CertStoreLocation Cert:\LocalMachine\TrustedPeople`
2. Double-click the `.msixbundle` and click **Install**.

To start it with Windows, turn on N0TCH_PIX3L in **Settings → Apps → Startup**.

**From source:** double-click `start.bat`. The first time, it runs `setup.bat` to install what it needs.

**Build the installer yourself:** `powershell -ExecutionPolicy Bypass -File packaging\build_msix.ps1`. The files land in `dist\`.

## How to use it

| Do this | What happens |
|---|---|
| Hover over the notch | It opens. Move the mouse away and it closes. |
| Click inside it | It stays open until you click somewhere else. |
| **Ctrl+Alt+N** | Opens the command bar from anywhere. |
| Esc | Closes it. |
| Ctrl+1 … Ctrl+9 | Switches tabs. |
| Drag files onto the notch | They go onto the file shelf. |
| Pin button (top right) | Keeps it open. |
| Tray icon | Open, Settings, Quit. |

## Live activities (when the notch is closed)

- **Now playing:** album art, title and a visualizer that follows the real audio level. Works with Spotify, YouTube in any browser, and any app that shows up in the Windows media controls.
- **Timers:** a live countdown.
- **KAIRO:** whether it is listening, thinking or speaking.
- **Idle:** your pixel pet, the clock and the battery level.
- **Pop-down alerts:** timer done, reminders, volume changes, charger plugged in or out, low battery, and messages from KAIRO.

## Tabs

| Tab | What's in it |
|---|---|
| Home | Media player with album art, seek bar and volume. Weather with a 3-day forecast. Clock, a month calendar, CPU, RAM and battery, and a brightness slider on laptops. |
| Clipboard | History of text, links, colors, code, images and files. Search, pin, click to copy again. |
| Shelf | Park files, then drag them back out into any app. **Send to phone** shows a QR code your phone can scan to download them over the same Wi-Fi. The link is private and expires after 15 minutes. |
| Tasks | Quick timers (`90s`, `12m`, `1h30m`), reminders at a set time, a Pomodoro cycle (25/5, with a long break after every 4th block) and a to-do list. Timers keep running while the app is closed. |
| Notes | Multi-page scratchpad that saves automatically, plus export to .txt. |
| Launcher | Command bar: type an app name, `= 2^10` to calculate, `? query` to search the web, `t 10m tea` for a timer, `j <question>` to ask KAIRO, or paste a link. Pinned apps, plus quick actions: lock, sleep, screenshot, color picker, dark mode, mute, keep awake, Wi-Fi and Bluetooth. |
| System | Live CPU, memory and network graphs, disk, battery, uptime and the busiest apps. |
| Pet | **Bit**, a pixel pet that gets hungry and bored, sleeps at night and levels up. Click it to pet it. |
| Arcade | Snake, with a saved high score. Good scores make Bit happy. |
| KAIRO | Shows only when KAIRO is installed (see below). |
| Settings | 7 accent colors, city for the weather, °F or °C, start with Windows, hide in full-screen apps, sounds, pet name, KAIRO folder. |

## The KAIRO add-on

N0TCH_PIX3L looks for KAIRO in Downloads, Documents, Desktop and your home folder, or in the folder you set in Settings. It checks again every minute. When it finds KAIRO, a **KAIRO tab** appears:

- You can chat with KAIRO by typing, or press **Talk** for push-to-talk. Replies can be spoken. KAIRO uses its own brain, tools, memory and settings.
- KAIRO's reminders and announcements, and its replies while the notch is closed, appear as pop-down alerts.
- The notch shows what KAIRO is doing (listening, thinking or speaking) as an animated arc reactor.
- It also shows whether the separate KAIRO app is running, and has a button to open it.

How it works: `n0tch/jarvis_bridge.py` runs inside KAIRO's own `.venv`, so N0TCH_PIX3L never needs KAIRO's packages. If a KAIRO folder has no `.venv` yet, the tab offers a one-click **Set up KAIRO** button.

## Your data

Your data lives in `%APPDATA%\N0TCH_PIX3L`: settings, clipboard history, notes, timers, the shelf, the pet, high scores and a log. Nothing is sent anywhere except weather requests to Open-Meteo, using the city you enter.
