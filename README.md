# Pikachu Exclusive Localhost Desk Dashboard

A zero-placeholder, zero-CDN, liquid-glass localhost web app / PWA designed to run on a **Windows PC or laptop** and display in landscape fullscreen on a **phone or tablet** desk mount.

Use your phone in idle to keep your setup aesthetic!

![Pikachu Desk Dashboard preview](Example.jpeg)

## Features

- **Mandatory Fullscreen Gate**: Dashboard stays hidden until fullscreen is active; locks landscape orientation where supported and activates **Screen Wake Lock API** (with a hidden muted looping canvas/video fallback for plain LAN HTTP).
- **Infinite 3-Screen Landscape Carousel**: Seamless looping `[3', 1, 2, 3, 1']` with forgiving touch thresholds, debounced taps (`180ms`), edge chevron buttons, and padded 3-dot pagination tuned for small touchscreens.
- **Screen 1 — Always-On Clock + Weather + Battery**: Classic frosted analog clock (white hollow-bar ticks + Cheek Red second hand), sharp offline SVG 7-segment digital clock (`HH:MM` + bottom-right `SS`), live local weather from Open-Meteo (cached 20 min server-side), and phone battery badge.
- **Screen 2 — Live PC Stats (Customizable)**: Auto-detects CPU, GPU(s), RAM, Disk(s), and Network adapter(s). Pick which cards to display (`cpu`, `gpu`, `ram`, `ssd`, `net`) and which temperature source/device to monitor — disabled cards cleanly reflow!
- **Screen 3 — Spotify Controller (Web Browser or Native App)**: Live album art (with audio-reactive aura visualizer) or spinning Pikachu vinyl SVG, seekable progress bar with live position interpolation, **5 oversized buttons** (`Prev`, `−10s`, `Play/Pause`, `+10s`, `Next`), master volume slider, and a one-tap launcher for either **Spotify Native App** or **Spotify Web** on your chosen browser (`Zen`, `Firefox`, `Edge`, `Chrome`, `Brave`, default, or custom).

## Quick Setup (Recommended — All-in-One)

1. Double-click **`setup.bat`**!
   It automatically handles everything:
   - **Auto-installs Python 3.12** (via `winget`, or silent `python.org` installer fallback) if Python 3.10+ is missing.
   - **Auto-installs missing Python libraries** from `requirements.txt`.
   - **Searches and selects your city** live using Open-Meteo geocoding (with offline manual fallback).
   - **Auto-detects your PC hardware** (CPU, NVIDIA/AMD GPUs, temp sensors, RAM, disks, network adapters) and lets you pick which cards & sensors appear on Screen 2.
   - **Lets you choose Spotify mode**: **Web Browser** (`Zen`, `Firefox`, `Edge`, `Chrome`, `Brave`, Default, or Custom `.exe`) or **Native Spotify Desktop App**.
   - Saves everything locally to **`.env`** (never shared).

2. **Optional custom wallpaper**:
   Replace `static/wallpaper.jpg` (and/or `static/wallpaper.mp4`) anytime to swap wallpapers. If removed, a warm amber-to-charcoal gradient fallback is shown automatically.

3. **Run the server**:
   Double-click **`start_dashboard.bat`**, or run:
   ```powershell
   python -m uvicorn server:app --host 0.0.0.0 --port 5000
   ```

## Connecting Your Phone / Tablet

### Option A — Same Wi-Fi (LAN)
1. Allow inbound TCP port `5000` (or your chosen port) in **Windows Defender Firewall** (run once in Administrator PowerShell):
   ```powershell
   New-NetFirewallRule -DisplayName "Pikachu Desk Dashboard" -Direction Inbound -Action Allow -Protocol TCP -LocalPort 5000 -Profile Private
   ```
2. Open the LAN URL printed by `start_dashboard.bat` (e.g. `http://192.168.1.x:5000`) in Chrome on your phone.
3. Optional: Tap Chrome menu **→ Add to Home screen** for a clean PWA launcher icon.

### Option B — USB Cable (`adb reverse`, Best for Always-On Wake Lock)
Because `http://localhost:5000` counts as a **secure context** in Chrome, native Screen Wake Lock works without HTTPS:
```powershell
adb reverse tcp:5000 tcp:5000
```
Then open `http://localhost:5000` on your phone!

## Optional: Exact CPU Temperature (`°C`)

Windows does not expose exact CPU package temperatures via `psutil`. For exact live CPU temperatures:
1. Install and run **[LibreHardwareMonitor](https://github.com/LibreHardwareMonitor/LibreHardwareMonitor)** (as Administrator).
2. Enable **Options → Remote Web Server → Run** (default port `8085` — matches `LHM_HTTP_URL` in `.env`).
3. Alternatively, simply running LibreHardwareMonitor or OpenHardwareMonitor enables automatic WMI fallback (`root\LibreHardwareMonitor` / `root\OpenHardwareMonitor`).

On AMD APU systems, the dashboard can also read the integrated GPU temperature directly via `atiadlxx.dll` without Administrator privileges.

## Configuration (`.env` / Environment Variables)

See [`.env.example`](.env.example) for every supported variable (`STATS_CARDS`, `CPU_TEMP_SOURCE`, `GPU_INDEX`, `DISK_DEVICE`, `NET_INTERFACE`, `SPOTIFY_MODE`, `BROWSER_TYPE`, `BROWSER_EXE_PATH`, `WEATHER_*`, etc.).

## API Endpoints

- `GET /` — Dashboard PWA (`static/index.html`)
- `GET /manifest.json` — Landscape fullscreen PWA manifest
- `GET /api/config` — Public display labels, selected components, and Spotify/browser mode
- `GET /api/stats` — Live CPU, GPU, RAM, SSD R/W, Wi-Fi/Network Down/Up JSON
- `GET /api/weather` — Cached Open-Meteo weather JSON for configured location
- `GET /api/media` — Active Windows SMTC media session & master volume status
- `GET /api/media/artwork` — Cached album artwork image bytes
- `POST /api/media/control` — `{ "action": "prev" | "seek_back" | "play_pause" | "seek_forward" | "next" | "seek_to", "position_sec": optional }`
- `POST /api/media/launch` — Launches Spotify Native App or configured browser + music URL
- `GET /api/volume` / `POST /api/volume` — Read or update Windows master volume & mute
- `WS /ws/audio` — Live stereo audio peak feed for the Screen 3 visualizer

## Sharing This Project Cleanly

Before zipping or pushing the folder, **exclude**:
- `.env` (contains your local location, paths, and preferences)
- `.weather_cache.json` (cached weather for your location)
- `__pycache__/`
