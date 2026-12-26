"""Configuration for the Pikachu Exclusive Localhost Desk Dashboard.

Settings are loaded from a local `.env` file (created by `setup.bat`) and may
also be overridden via standard environment variables.
"""

from __future__ import annotations

import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
ENV_FILE = BASE_DIR / ".env"
STATIC_DIR = BASE_DIR / "static"
WALLPAPER_PATH = STATIC_DIR / "wallpaper.jpg"
WEATHER_CACHE_FILE = BASE_DIR / ".weather_cache.json"

BROWSER_DISPLAY_NAMES = {
    "zen": "Zen Browser",
    "firefox": "Firefox",
    "edge": "Microsoft Edge",
    "chrome": "Google Chrome",
    "brave": "Brave",
    "default": "Default Browser",
    "custom": "Custom Browser",
}


def _load_dotenv(path: Path) -> None:
    """Minimal zero-dependency .env loader (does not overwrite existing env vars)."""
    if not path.is_file():
        return
    try:
        for raw_line in path.read_text(encoding="utf-8-sig").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, val = line.split("=", 1)
            key = key.strip()
            if not key:
                continue
            val = val.strip()
            if len(val) >= 2 and val[0] == val[-1] and val[0] in ('"', "'"):
                quote = val[0]
                val = val[1:-1]
                if quote == '"':
                    val = val.replace('\\"', '"').replace("\\\\", "\\")
            os.environ.setdefault(key, val)
    except OSError:
        pass


def _opt_float(name: str) -> float | None:
    raw = os.getenv(name, "").strip()
    if not raw:
        return None
    try:
        return float(raw)
    except ValueError:
        return None


def _opt_int(name: str, default: int) -> int:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError:
        return default


def _parse_csv_lower(name: str, default: str) -> list[str]:
    raw = os.getenv(name, default).strip()
    if not raw:
        raw = default
    items = [part.strip().lower() for part in raw.split(",") if part.strip()]
    return items


_load_dotenv(ENV_FILE)

# Server binding
HOST = os.getenv("DASHBOARD_HOST", "0.0.0.0").strip() or "0.0.0.0"
PORT = _opt_int("DASHBOARD_PORT", 5000)

# Device & display labels (no personal defaults — configure via setup.bat)
DEVICE_NAME = os.getenv("DEVICE_NAME", "MY PC").strip() or "MY PC"
PHONE_NAME = os.getenv("PHONE_NAME", "Phone").strip() or "Phone"
CPU_LABEL = os.getenv("CPU_LABEL", "").strip()
GPU_LABEL = os.getenv("GPU_LABEL", "").strip()
MEMORY_LABEL = os.getenv("MEMORY_LABEL", "RAM").strip() or "RAM"
STORAGE_LABEL = os.getenv("STORAGE_LABEL", "SSD").strip() or "SSD"
NET_LABEL = os.getenv("NET_LABEL", "").strip()

# Screen 2 component & sensor selection
VALID_STATS_CARDS = ("cpu", "gpu", "ram", "ssd", "net")
_raw_cards = _parse_csv_lower("STATS_CARDS", "cpu,gpu,ram,ssd,net")
STATS_CARDS = [c for c in _raw_cards if c in VALID_STATS_CARDS] or list(VALID_STATS_CARDS)
CPU_TEMP_SOURCE = os.getenv("CPU_TEMP_SOURCE", "auto").strip().lower() or "auto"
GPU_INDEX = _opt_int("GPU_INDEX", 0)
DISK_DEVICE = os.getenv("DISK_DEVICE", "all").strip() or "all"
NET_INTERFACE = os.getenv("NET_INTERFACE", "auto").strip() or "auto"

# Weather (Open-Meteo — free, zero API key)
WEATHER_DISPLAY_NAME = os.getenv("WEATHER_LOCATION_NAME", "").strip()
WEATHER_REGION_NAME = os.getenv("WEATHER_REGION_NAME", "").strip()
WEATHER_COUNTRY_CODE = os.getenv("WEATHER_COUNTRY_CODE", "").strip().upper()
WEATHER_GEOCODE_QUERY = os.getenv("WEATHER_GEOCODE_QUERY", WEATHER_DISPLAY_NAME).strip()
WEATHER_GEOCODE_FALLBACK_QUERY = os.getenv("WEATHER_GEOCODE_FALLBACK_QUERY", "").strip()
WEATHER_FALLBACK_LAT = _opt_float("WEATHER_LAT")
WEATHER_FALLBACK_LON = _opt_float("WEATHER_LON")
WEATHER_TIMEZONE = os.getenv("WEATHER_TIMEZONE", "auto").strip() or "auto"
WEATHER_CACHE_TTL_SEC = _opt_int("WEATHER_CACHE_TTL_SEC", 20 * 60)  # 20 minutes

# Hardware monitoring
LHM_HTTP_URL = (
    os.getenv("LHM_HTTP_URL", "http://localhost:8085/data.json").strip()
    or "http://localhost:8085/data.json"
)
LHM_TIMEOUT_SEC = float(os.getenv("LHM_TIMEOUT_SEC", "0.9"))
STATS_SAMPLE_INTERVAL_SEC = float(os.getenv("STATS_SAMPLE_INTERVAL_SEC", "1.0"))
GPU_POLL_MIN_INTERVAL_SEC = float(os.getenv("GPU_POLL_MIN_INTERVAL_SEC", "1.0"))
CPU_TEMP_MIN_INTERVAL_SEC = float(os.getenv("CPU_TEMP_MIN_INTERVAL_SEC", "1.5"))

# Media & Browser / Native Spotify App launcher
SPOTIFY_MODE = os.getenv("SPOTIFY_MODE", "web").strip().lower()
if SPOTIFY_MODE not in ("web", "app"):
    SPOTIFY_MODE = "web"
SPOTIFY_APP_PATH = os.getenv("SPOTIFY_APP_PATH", "").strip()
SPOTIFY_WEB_URL = (
    os.getenv("SPOTIFY_WEB_URL", "https://open.spotify.com").strip()
    or "https://open.spotify.com"
)
BROWSER_TYPE = os.getenv("BROWSER_TYPE", "zen").strip().lower() or "zen"
if BROWSER_TYPE not in BROWSER_DISPLAY_NAMES:
    BROWSER_TYPE = "custom"
BROWSER_NAME = (
    os.getenv("BROWSER_NAME", "").strip()
    or BROWSER_DISPLAY_NAMES.get(BROWSER_TYPE, "Browser")
)
BROWSER_EXE_PATH = (
    os.getenv("BROWSER_EXE_PATH", "").strip()
    or os.getenv("ZEN_EXE_PATH", "").strip()
)
# Backward-compatible alias
ZEN_EXE_PATH = BROWSER_EXE_PATH

SEEK_STEP_SECONDS = 10
TICKS_PER_SECOND = 10_000_000  # Windows SMTC 100-nanosecond ticks

# Preferred network interface keywords (case-insensitive)
WIFI_INTERFACE_KEYWORDS = ("wi-fi", "wifi", "wireless", "wlan", "802.11")
