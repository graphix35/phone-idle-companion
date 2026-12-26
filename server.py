"""Pikachu Exclusive Localhost Desk Dashboard — FastAPI Backend.

Runs on Windows and serves a zero-CDN, liquid-glass 3-screen landscape PWA
dashboard to a phone or tablet over LAN or USB ADB reverse.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import ctypes
import hashlib
import io
import json
import logging
import os
import platform
import re
import shutil
import subprocess
import sys
import threading
import time
import webbrowser
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Literal, Optional
from zoneinfo import ZoneInfo

import httpx
import psutil
from fastapi import FastAPI, HTTPException, Response, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

import config

# ---------------------------------------------------------------------------
# Logging
# ---------------------------------------------------------------------------

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    datefmt="%H:%M:%S",
)
logger = logging.getLogger("pikachu_dashboard")

# ---------------------------------------------------------------------------
# Windows Optional Imports (winrt / winsdk / pywin32 COM+WMI)
# ---------------------------------------------------------------------------

IS_WINDOWS = sys.platform == "win32"
CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
DETACHED_PROCESS = getattr(subprocess, "DETACHED_PROCESS", 0)
CREATE_NEW_PROCESS_GROUP = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)

SMTC_BACKEND: Optional[str] = None
SessionManager = None
PlaybackStatus = None
DataReader = None

if IS_WINDOWS:
    try:
        from winrt.windows.media.control import (
            GlobalSystemMediaTransportControlsSessionManager as SessionManager,
            GlobalSystemMediaTransportControlsSessionPlaybackStatus as PlaybackStatus,
        )
        from winrt.windows.storage.streams import DataReader

        SMTC_BACKEND = "winrt"
    except ImportError:
        try:
            from winsdk.windows.media.control import (  # type: ignore
                GlobalSystemMediaTransportControlsSessionManager as SessionManager,
                GlobalSystemMediaTransportControlsSessionPlaybackStatus as PlaybackStatus,
            )
            from winsdk.windows.storage.streams import DataReader  # type: ignore

            SMTC_BACKEND = "winsdk"
        except ImportError:
            SMTC_BACKEND = None

try:
    import pythoncom  # type: ignore
    import win32com.client  # type: ignore

    HAS_PYWIN32_WMI = IS_WINDOWS
except ImportError:
    pythoncom = None
    win32com = None
    HAS_PYWIN32_WMI = False

try:
    import winreg
except ImportError:
    winreg = None  # type: ignore


# ---------------------------------------------------------------------------
# Helper Functions
# ---------------------------------------------------------------------------


def _get_timezone() -> timezone | ZoneInfo:
    tz_name = config.WEATHER_TIMEZONE
    if tz_name and tz_name.lower() != "auto":
        try:
            return ZoneInfo(tz_name)
        except Exception:
            pass
    local_tz = datetime.now().astimezone().tzinfo
    if local_tz is not None:
        return local_tz  # type: ignore[return-value]
    return timezone.utc


LOCAL_TZ = _get_timezone()


def _detect_cpu_label() -> str:
    """Return a concise auto-detected CPU display name (or 'CPU')."""
    if config.CPU_LABEL:
        return config.CPU_LABEL
    raw = ""
    if IS_WINDOWS and winreg is not None:
        try:
            with winreg.OpenKey(
                winreg.HKEY_LOCAL_MACHINE,
                r"HARDWARE\DESCRIPTION\System\CentralProcessor\0",
            ) as k:
                raw, _ = winreg.QueryValueEx(k, "ProcessorNameString")
        except OSError:
            pass
    if not raw:
        raw = platform.processor() or ""
    cleaned = str(raw)
    cleaned = re.sub(r"\((R|TM|r|tm)\)", "", cleaned)
    cleaned = re.sub(r"\bwith\s+.*$", "", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"@\s*[\d.]+\s*GHz.*$", "", cleaned, flags=re.IGNORECASE)
    for noise in (
        "AMD ",
        "Intel ",
        "Core ",
        "Processor",
        "CPU",
        "12th Gen ",
        "13th Gen ",
        "14th Gen ",
        "11th Gen ",
        "10th Gen ",
    ):
        cleaned = re.sub(re.escape(noise), "", cleaned, flags=re.IGNORECASE)
    cleaned = " ".join(cleaned.split()).strip()
    if len(cleaned) > 22:
        cleaned = cleaned[:22].rstrip()
    return cleaned or "CPU"


CPU_DISPLAY_LABEL = _detect_cpu_label()


def _detect_image_mime(data: bytes, hint: str = "") -> str:
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    if data.startswith(b"GIF8"):
        return "image/gif"
    if hint and hint.startswith("image/"):
        return hint
    return "image/jpeg"


def _timespan_to_ticks(val: Any) -> int:
    if val is None:
        return 0
    if isinstance(val, timedelta):
        return int(round(val.total_seconds() * config.TICKS_PER_SECOND))
    try:
        return int(val)
    except (TypeError, ValueError):
        return 0


def _live_position_ticks(timeline: Any, is_playing: bool) -> tuple[int, int, int, int]:
    """Return (live_pos_ticks, end_ticks, min_seek_ticks, max_seek_ticks)."""
    pos_ticks = max(0, _timespan_to_ticks(getattr(timeline, "position", None)))
    end_ticks = max(0, _timespan_to_ticks(getattr(timeline, "end_time", None)))
    min_seek_ticks = max(0, _timespan_to_ticks(getattr(timeline, "min_seek_time", None)))
    max_seek_raw = _timespan_to_ticks(getattr(timeline, "max_seek_time", None))
    max_seek_ticks = max_seek_raw if max_seek_raw > 0 else end_ticks

    if is_playing:
        lut = getattr(timeline, "last_updated_time", None)
        if isinstance(lut, datetime) and lut.year >= 2000:
            now = datetime.now(timezone.utc) if lut.tzinfo is not None else datetime.utcnow()
            elapsed = (now - lut).total_seconds()
            if 0.0 < elapsed < 86400.0:
                pos_ticks += int(elapsed * config.TICKS_PER_SECOND)

    if end_ticks > 0:
        pos_ticks = min(pos_ticks, end_ticks)
    return pos_ticks, end_ticks, min_seek_ticks, max_seek_ticks


def _wmo_condition(code: Optional[int]) -> str:
    if code is None:
        return "Unknown"
    mapping = {
        0: "Clear Sky",
        1: "Mainly Clear",
        2: "Partly Cloudy",
        3: "Overcast",
        45: "Foggy",
        48: "Rime Fog",
        51: "Light Drizzle",
        53: "Drizzle",
        55: "Dense Drizzle",
        56: "Freezing Drizzle",
        57: "Freezing Drizzle",
        61: "Light Rain",
        63: "Rain",
        65: "Heavy Rain",
        66: "Freezing Rain",
        67: "Freezing Rain",
        71: "Light Snow",
        73: "Snow",
        75: "Heavy Snow",
        77: "Snow Grains",
        80: "Light Showers",
        81: "Rain Showers",
        82: "Heavy Showers",
        85: "Snow Showers",
        86: "Snow Showers",
        95: "Thunderstorm",
        96: "Thunderstorm Hail",
        99: "Severe Storm",
    }
    return mapping.get(int(code), "Cloudy")


def _parse_temp_value(raw: Any) -> Optional[float]:
    if raw is None:
        return None
    if isinstance(raw, (int, float)):
        val = float(raw)
        return val if 5.0 < val < 120.0 else None
    text = str(raw).replace("°C", "").replace("C", "").replace(",", ".").strip()
    try:
        val = float(text)
        return val if 5.0 < val < 120.0 else None
    except ValueError:
        return None


def _short_gpu_name(full_name: str) -> str:
    cleaned = full_name.strip()
    for token in ("NVIDIA GeForce ", "Laptop GPU", "6GB", "8GB", "4GB", "12GB", "16GB", "24GB"):
        cleaned = cleaned.replace(token, "")
    cleaned = " ".join(cleaned.split())
    return cleaned or config.GPU_LABEL or "GPU"


# ---------------------------------------------------------------------------
# AMD ADL2 Reader (Reads GPU[0] AMD Radeon iGPU Temperature Directly)
# ---------------------------------------------------------------------------


class _AMDADLAdapterInfo(ctypes.Structure):
    _fields_ = [
        ("iSize", ctypes.c_int),
        ("iAdapterIndex", ctypes.c_int),
        ("strUDID", ctypes.c_char * 256),
        ("iBusNumber", ctypes.c_int),
        ("iDeviceNumber", ctypes.c_int),
        ("iFunctionNumber", ctypes.c_int),
        ("iVendorID", ctypes.c_int),
        ("strAdapterName", ctypes.c_char * 256),
        ("strDisplayName", ctypes.c_char * 256),
        ("iPresent", ctypes.c_int),
        ("iExist", ctypes.c_int),
        ("strDriverPath", ctypes.c_char * 256),
        ("strDriverPathExt", ctypes.c_char * 256),
        ("strPNPString", ctypes.c_char * 256),
        ("iOSDisplayIndex", ctypes.c_int),
    ]


class _ADLSingleSensorData(ctypes.Structure):
    _fields_ = [("supported", ctypes.c_int), ("value", ctypes.c_int)]


class _ADLPMLogDataOutput(ctypes.Structure):
    _fields_ = [("size", ctypes.c_int), ("sensors", _ADLSingleSensorData * 256)]


class _AMDADLReader:
    """Zero-admin reader for AMD Radeon(TM) Graphics GPU[0] iGPU temp via atiadlxx.dll."""

    PMLOG_TEMPERATURE_GFX = 28  # GPU[0] AMD iGPU temperature
    PMLOG_TEMPERATURE_CPU = 32  # Fallback APU CPU temperature

    def __init__(self) -> None:
        self._adl: Any = None
        self._ctx: ctypes.c_void_p = ctypes.c_void_p()
        self._alloc_cb: Any = None
        self._adapter_index: Optional[int] = None
        self._open()

    def _open(self) -> None:
        if not IS_WINDOWS:
            return
        dll_path = Path(r"C:\Windows\System32\atiadlxx.dll")
        if not dll_path.is_file():
            return
        try:
            adl = ctypes.CDLL(str(dll_path))
            libc = ctypes.CDLL("msvcrt")
            libc.malloc.restype = ctypes.c_void_p
            libc.malloc.argtypes = [ctypes.c_size_t]
            alloc_type = ctypes.CFUNCTYPE(ctypes.c_void_p, ctypes.c_int)

            @alloc_type
            def _alloc(size: int) -> Any:
                return libc.malloc(size)

            ctx = ctypes.c_void_p()
            adl.ADL2_Main_Control_Create.argtypes = [
                alloc_type,
                ctypes.c_int,
                ctypes.POINTER(ctypes.c_void_p),
            ]
            adl.ADL2_Main_Control_Create.restype = ctypes.c_int
            if adl.ADL2_Main_Control_Create(_alloc, 1, ctypes.byref(ctx)) != 0:
                return

            num = ctypes.c_int(0)
            adl.ADL2_Adapter_NumberOfAdapters_Get.argtypes = [
                ctypes.c_void_p,
                ctypes.POINTER(ctypes.c_int),
            ]
            adl.ADL2_Adapter_NumberOfAdapters_Get.restype = ctypes.c_int
            adl.ADL2_Adapter_NumberOfAdapters_Get(ctx, ctypes.byref(num))
            if num.value <= 0:
                adl.ADL2_Main_Control_Destroy(ctx)
                return

            infos = (_AMDADLAdapterInfo * num.value)()
            adl.ADL2_Adapter_AdapterInfo_Get.argtypes = [
                ctypes.c_void_p,
                ctypes.POINTER(_AMDADLAdapterInfo),
                ctypes.c_int,
            ]
            adl.ADL2_Adapter_AdapterInfo_Get.restype = ctypes.c_int
            if adl.ADL2_Adapter_AdapterInfo_Get(ctx, infos, ctypes.sizeof(infos)) != 0:
                adl.ADL2_Main_Control_Destroy(ctx)
                return

            chosen: Optional[int] = None
            for i in range(num.value):
                info = infos[i]
                name = info.strAdapterName.decode(errors="ignore").lower()
                if info.iVendorID == 0x3EA or "amd" in name or "radeon" in name:
                    chosen = int(info.iAdapterIndex)
                    break

            if chosen is None or not hasattr(adl, "ADL2_New_QueryPMLogData_Get"):
                adl.ADL2_Main_Control_Destroy(ctx)
                return

            adl.ADL2_New_QueryPMLogData_Get.argtypes = [
                ctypes.c_void_p,
                ctypes.c_int,
                ctypes.POINTER(_ADLPMLogDataOutput),
            ]
            adl.ADL2_New_QueryPMLogData_Get.restype = ctypes.c_int

            self._adl = adl
            self._ctx = ctx
            self._alloc_cb = _alloc
            self._adapter_index = chosen
            logger.info("AMD ADL2 initialized for GPU[0] iGPU temp (adapter=%d)", chosen)
        except Exception as exc:
            logger.debug("AMD ADL2 init failed: %s", exc)
            self._adl = None

    def read_igpu_temp(self) -> Optional[float]:
        if self._adl is None or self._adapter_index is None:
            return None
        try:
            pm = _ADLPMLogDataOutput()
            pm.size = ctypes.sizeof(_ADLPMLogDataOutput)
            rc = self._adl.ADL2_New_QueryPMLogData_Get(
                self._ctx, self._adapter_index, ctypes.byref(pm)
            )
            if rc != 0:
                return None
            # Prefer sensor 28 (ADL_PMLOG_TEMPERATURE_GFX = GPU[0] AMD iGPU temp)
            for sid in (self.PMLOG_TEMPERATURE_GFX, self.PMLOG_TEMPERATURE_CPU):
                s = pm.sensors[sid]
                if s.supported and 10 <= s.value <= 115:
                    return round(float(s.value), 1)
        except Exception as exc:
            logger.debug("AMD ADL2 read failed: %s", exc)
        return None

    def close(self) -> None:
        if self._adl is not None and self._ctx:
            try:
                self._adl.ADL2_Main_Control_Destroy(self._ctx)
            except Exception:
                pass
        self._adl = None
        self._ctx = ctypes.c_void_p()


# ---------------------------------------------------------------------------
# Hardware Stats Sampler (Background Thread with Exact Monotonic Deltas)
# ---------------------------------------------------------------------------


class SystemStatsSampler:
    """Thread-safe hardware monitor for Windows desktops and laptops."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None

        self._last_mono = time.monotonic()
        self._last_disk = self._safe_disk_counters()
        self._last_net = self._safe_net_counters()
        self._last_gpu_poll = 0.0
        self._last_cpu_temp_poll = 0.0
        self._lhm_next_retry = 0.0
        self._nvidia_smi_path = shutil.which("nvidia-smi")

        # Prime psutil CPU usage measurement
        psutil.cpu_percent(interval=None)

        vm = psutil.virtual_memory()
        self._snapshot: dict[str, Any] = {
            "cpu": {
                "name": CPU_DISPLAY_LABEL,
                "temp_c": None,
                "temp_source": "none",
                "load_pct": 0.0,
            },
            "gpu": {
                "name": config.GPU_LABEL or "GPU",
                "temp_c": None,
                "load_pct": None,
                "vram_used_mb": 0,
                "vram_total_mb": 0,
            },
            "ram": {
                "used_gb": round((vm.total - vm.available) / (1024**3), 1),
                "total_gb": round(vm.total / (1024**3), 1),
                "percent": round(vm.percent, 1),
            },
            "ssd": {"read_mb_s": 0.0, "write_mb_s": 0.0},
            "net": {"interface": "Wi-Fi", "down_bps": 0, "up_bps": 0},
            "timestamp": int(time.time()),
        }

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(
            target=self._run_loop, name="stats-sampler", daemon=True
        )
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        if self._thread:
            self._thread.join(timeout=2.0)

    def get_snapshot(self) -> dict[str, Any]:
        with self._lock:
            return {
                "cpu": dict(self._snapshot["cpu"]),
                "gpu": dict(self._snapshot["gpu"]),
                "ram": dict(self._snapshot["ram"]),
                "ssd": dict(self._snapshot["ssd"]),
                "net": dict(self._snapshot["net"]),
                "timestamp": int(self._snapshot["timestamp"]),
            }

    @staticmethod
    def _safe_disk_counters() -> Any:
        try:
            disk_sel = config.DISK_DEVICE
            if disk_sel and disk_sel.lower() != "all":
                per = psutil.disk_io_counters(perdisk=True) or {}
                if disk_sel in per:
                    return per[disk_sel]
            return psutil.disk_io_counters()
        except Exception:
            return None

    @staticmethod
    def _safe_net_counters() -> dict[str, Any]:
        try:
            return psutil.net_io_counters(pernic=True) or {}
        except Exception:
            return {}

    def _run_loop(self) -> None:
        if HAS_PYWIN32_WMI and pythoncom is not None:
            try:
                pythoncom.CoInitialize()
            except Exception:
                pass

        # Reusable HTTP client for local LibreHardwareMonitor JSON endpoint
        lhm_client = httpx.Client(timeout=config.LHM_TIMEOUT_SEC, trust_env=False)
        self._adl_reader = _AMDADLReader()
        try:
            # First quick sample so initial page load already has temps
            self._sample_once(lhm_client, force_sensors=True)
            while not self._stop_event.wait(config.STATS_SAMPLE_INTERVAL_SEC):
                try:
                    self._sample_once(lhm_client)
                except Exception as exc:
                    logger.debug("Stats sample error: %s", exc)
        finally:
            self._adl_reader.close()
            lhm_client.close()
            if HAS_PYWIN32_WMI and pythoncom is not None:
                try:
                    pythoncom.CoUninitialize()
                except Exception:
                    pass

    def _pick_net_interface(
        self,
        curr_net: dict[str, Any],
        prev_net: dict[str, Any],
        stats: dict[str, Any],
    ) -> tuple[str, int, int]:
        # Honor explicit adapter selected in setup.bat
        preferred_iface = config.NET_INTERFACE
        if preferred_iface and preferred_iface.lower() != "auto":
            if preferred_iface in curr_net:
                io_now = curr_net[preferred_iface]
                io_prev = prev_net.get(preferred_iface)
                if io_prev is None:
                    return (preferred_iface, 0, 0)
                return (
                    preferred_iface,
                    max(0, int(io_now.bytes_recv - io_prev.bytes_recv)),
                    max(0, int(io_now.bytes_sent - io_prev.bytes_sent)),
                )

        candidates: list[tuple[str, bool, int, int]] = []
        for name, io in curr_net.items():
            lower = name.lower()
            if "loopback" in lower or lower.startswith("lo"):
                continue
            st = stats.get(name)
            is_up = bool(st.isup) if st is not None else True
            is_wifi = any(kw in lower for kw in config.WIFI_INTERFACE_KEYWORDS)
            prev_io = prev_net.get(name)
            if prev_io is not None:
                dr = max(0, io.bytes_recv - prev_io.bytes_recv)
                ds = max(0, io.bytes_sent - prev_io.bytes_sent)
            else:
                dr = ds = 0
            total_bytes = int(io.bytes_recv + io.bytes_sent)
            if is_up or dr > 0 or ds > 0:
                candidates.append((name, is_wifi, dr + ds, total_bytes))

        if not candidates:
            return ("Wi-Fi", 0, 0)

        # Prefer active Wi-Fi interfaces, then highest current delta, then cumulative traffic
        wifi_active = [c for c in candidates if c[1]]
        pool = wifi_active if wifi_active else candidates
        pool.sort(key=lambda item: (item[2], item[3]), reverse=True)
        chosen_name = pool[0][0]
        io_now = curr_net[chosen_name]
        io_prev = prev_net.get(chosen_name)
        if io_prev is None:
            return (chosen_name, 0, 0)
        return (
            chosen_name,
            max(0, int(io_now.bytes_recv - io_prev.bytes_recv)),
            max(0, int(io_now.bytes_sent - io_prev.bytes_sent)),
        )

    def _read_lhm_http(self, client: httpx.Client, now_mono: float) -> Optional[float]:
        if now_mono < self._lhm_next_retry:
            return None
        try:
            resp = client.get(config.LHM_HTTP_URL)
            if resp.status_code != 200:
                self._lhm_next_retry = now_mono + 10.0
                return None
            tree = resp.json()
        except Exception:
            # Back off LHM HTTP checks briefly when LHM is closed
            self._lhm_next_retry = now_mono + 10.0
            return None

        best_priority = 999
        best_temp: Optional[float] = None

        def walk(node: dict[str, Any], in_cpu: bool = False) -> None:
            nonlocal best_priority, best_temp
            text = str(node.get("Text", ""))
            text_l = text.lower()
            img = str(node.get("ImageURL", "")).lower()
            node_is_cpu = in_cpu or (
                "cpu" in img
                or "ryzen" in text_l
                or "intel core" in text_l
                or "amd ryzen" in text_l
            )
            node_type = str(node.get("Type", "")).lower()
            is_temp_sensor = (
                node_type == "temperature"
                or "°c" in str(node.get("Value", "")).lower()
            )
            if node_is_cpu and is_temp_sensor and not node.get("Children"):
                val = _parse_temp_value(node.get("Value"))
                if val is not None:
                    # Rank exact Ryzen/package sensors first
                    if "tctl/tdie" in text_l:
                        prio = 1
                    elif "cpu package" in text_l or "package" in text_l:
                        prio = 2
                    elif "core average" in text_l or "cpu (tctl" in text_l:
                        prio = 3
                    elif "tdie" in text_l or "tctl" in text_l:
                        prio = 4
                    elif "ccd" in text_l:
                        prio = 5
                    elif "core" in text_l or "cpu" in text_l:
                        prio = 6
                    else:
                        prio = 7
                    if prio < best_priority:
                        best_priority = prio
                        best_temp = round(val, 1)

            for child in node.get("Children") or ():
                if isinstance(child, dict):
                    walk(child, in_cpu=node_is_cpu)

        if isinstance(tree, dict):
            walk(tree, False)
        return best_temp

    def _read_lhm_wmi(self) -> Optional[tuple[float, str]]:
        if not HAS_PYWIN32_WMI or win32com is None:
            return None
        for namespace, src in (
            (r"root\LibreHardwareMonitor", "lhm_wmi"),
            (r"root\OpenHardwareMonitor", "ohm_wmi"),
        ):
            try:
                locator = win32com.client.Dispatch("WbemScripting.SWbemLocator")
                svc = locator.ConnectServer(".", namespace)
                sensors = svc.ExecQuery(
                    "SELECT Name, SensorType, Value, Parent FROM Sensor WHERE SensorType='Temperature'"
                )
                best_prio = 999
                best_val: Optional[float] = None
                for s in sensors:
                    parent = str(getattr(s, "Parent", "")).lower()
                    name = str(getattr(s, "Name", "")).lower()
                    if "cpu" not in parent and "cpu" not in name and "tctl" not in name:
                        continue
                    val = _parse_temp_value(getattr(s, "Value", None))
                    if val is None:
                        continue
                    if "tctl/tdie" in name:
                        prio = 1
                    elif "package" in name:
                        prio = 2
                    elif "core average" in name:
                        prio = 3
                    elif "tdie" in name or "tctl" in name:
                        prio = 4
                    elif "core" in name:
                        prio = 5
                    else:
                        prio = 6
                    if prio < best_prio:
                        best_prio = prio
                        best_val = round(val, 1)
                if best_val is not None:
                    return (best_val, src)
            except Exception:
                continue
        return None

    def _read_acpi_wmi(self) -> Optional[float]:
        if not HAS_PYWIN32_WMI or win32com is None:
            return None
        try:
            locator = win32com.client.Dispatch("WbemScripting.SWbemLocator")
            svc = locator.ConnectServer(".", r"root\WMI")
            zones = svc.ExecQuery("SELECT CurrentTemperature FROM MSAcpi_ThermalZoneTemperature")
            readings: list[float] = []
            for z in zones:
                raw = getattr(z, "CurrentTemperature", None)
                if raw is None:
                    continue
                c = (float(raw) / 10.0) - 273.15
                # Filter clearly invalid/stuck sentinel values
                if 15.0 <= c <= 112.0 and round(c, 1) not in (27.8, 27.9):
                    readings.append(c)
            if readings:
                return round(max(readings), 1)
        except Exception:
            return None
        return None

    def _read_cpu_temp(self, client: httpx.Client, now_mono: float) -> tuple[Optional[float], str]:
        src = config.CPU_TEMP_SOURCE
        if src == "none":
            return (None, "none")

        adl_reader = getattr(self, "_adl_reader", None)

        if src == "amd_igpu":
            if adl_reader is not None:
                igpu_temp = adl_reader.read_igpu_temp()
                if igpu_temp is not None:
                    return (igpu_temp, "amd_igpu")
            return (None, "none")

        if src == "lhm":
            temp = self._read_lhm_http(client, now_mono)
            return (temp, "lhm") if temp is not None else (None, "none")

        if src == "lhm_wmi":
            wmi_res = self._read_lhm_wmi()
            return wmi_res if wmi_res is not None else (None, "none")

        if src == "acpi":
            acpi_temp = self._read_acpi_wmi()
            return (acpi_temp, "acpi") if acpi_temp is not None else (None, "none")

        # Default "auto": AMD ADL2 -> LHM HTTP -> LHM/OHM WMI -> ACPI
        if adl_reader is not None:
            igpu_temp = adl_reader.read_igpu_temp()
            if igpu_temp is not None:
                return (igpu_temp, "amd_igpu")

        temp = self._read_lhm_http(client, now_mono)
        if temp is not None:
            return (temp, "lhm")

        wmi_res = self._read_lhm_wmi()
        if wmi_res is not None:
            return wmi_res

        acpi_temp = self._read_acpi_wmi()
        if acpi_temp is not None:
            return (acpi_temp, "acpi")

        return (None, "none")

    def _read_gpu(self) -> Optional[dict[str, Any]]:
        if config.GPU_INDEX == -1:
            # Explicit AMD iGPU mode via ADL2
            adl_reader = getattr(self, "_adl_reader", None)
            temp_c = adl_reader.read_igpu_temp() if adl_reader is not None else None
            return {
                "name": config.GPU_LABEL or "AMD iGPU",
                "temp_c": round(temp_c, 1) if temp_c is not None else None,
                "load_pct": None,
                "vram_used_mb": 0,
                "vram_total_mb": 0,
            }

        if not self._nvidia_smi_path:
            return None
        try:
            cmd = [
                self._nvidia_smi_path,
                "--query-gpu=name,temperature.gpu,utilization.gpu,memory.used,memory.total",
                "--format=csv,noheader,nounits",
            ]
            if config.GPU_INDEX >= 0:
                cmd.append(f"--id={config.GPU_INDEX}")
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=2.0,
                creationflags=CREATE_NO_WINDOW,
                check=False,
            )
            if proc.returncode != 0 or not proc.stdout.strip():
                return None
            line = proc.stdout.strip().splitlines()[0]
            parts = [p.strip() for p in line.split(",")]
            if len(parts) < 5:
                return None
            name = config.GPU_LABEL or _short_gpu_name(parts[0])
            temp_c = _parse_temp_value(parts[1])
            load_pct = float(parts[2]) if parts[2] not in ("", "[N/A]", "N/A") else 0.0
            vram_used = int(float(parts[3])) if parts[3] not in ("", "[N/A]", "N/A") else 0
            vram_total = int(float(parts[4])) if parts[4] not in ("", "[N/A]", "N/A") else 0
            return {
                "name": name,
                "temp_c": round(temp_c, 1) if temp_c is not None else None,
                "load_pct": round(load_pct, 1),
                "vram_used_mb": vram_used,
                "vram_total_mb": vram_total,
            }
        except Exception as exc:
            logger.debug("nvidia-smi read failed: %s", exc)
            return None

    def _sample_once(self, lhm_client: httpx.Client, force_sensors: bool = False) -> None:
        now_mono = time.monotonic()
        elapsed = now_mono - self._last_mono
        if elapsed <= 0.05:
            return

        # CPU load & RAM
        cpu_load = round(psutil.cpu_percent(interval=None), 1)
        vm = psutil.virtual_memory()
        ram_data = {
            "used_gb": round((vm.total - vm.available) / (1024**3), 1),
            "total_gb": round(vm.total / (1024**3), 1),
            "percent": round(vm.percent, 1),
        }

        # SSD read/write MB/s
        curr_disk = self._safe_disk_counters()
        read_mb_s = 0.0
        write_mb_s = 0.0
        if curr_disk is not None and self._last_disk is not None:
            dr = max(0, curr_disk.read_bytes - self._last_disk.read_bytes)
            dw = max(0, curr_disk.write_bytes - self._last_disk.write_bytes)
            read_mb_s = round((dr / elapsed) / (1024 * 1024), 2)
            write_mb_s = round((dw / elapsed) / (1024 * 1024), 2)
        self._last_disk = curr_disk

        # Network down/up bits per second (bps)
        curr_net = self._safe_net_counters()
        try:
            net_stats = psutil.net_if_stats()
        except Exception:
            net_stats = {}
        iface_name, d_recv, d_sent = self._pick_net_interface(
            curr_net, self._last_net, net_stats
        )
        self._last_net = curr_net
        down_bps = int((d_recv * 8) / elapsed)
        up_bps = int((d_sent * 8) / elapsed)

        self._last_mono = now_mono

        # Throttled sensor polling for minimal CPU overhead
        new_cpu_temp: Optional[tuple[Optional[float], str]] = None
        if force_sensors or (now_mono - self._last_cpu_temp_poll >= config.CPU_TEMP_MIN_INTERVAL_SEC):
            new_cpu_temp = self._read_cpu_temp(lhm_client, now_mono)
            self._last_cpu_temp_poll = now_mono

        new_gpu: Optional[dict[str, Any]] = None
        if force_sensors or (now_mono - self._last_gpu_poll >= config.GPU_POLL_MIN_INTERVAL_SEC):
            new_gpu = self._read_gpu()
            self._last_gpu_poll = now_mono

        with self._lock:
            self._snapshot["cpu"]["load_pct"] = cpu_load
            if new_cpu_temp is not None:
                self._snapshot["cpu"]["temp_c"] = new_cpu_temp[0]
                self._snapshot["cpu"]["temp_source"] = new_cpu_temp[1]
            if new_gpu is not None:
                self._snapshot["gpu"] = new_gpu
            self._snapshot["ram"] = ram_data
            self._snapshot["ssd"] = {"read_mb_s": read_mb_s, "write_mb_s": write_mb_s}
            self._snapshot["net"] = {
                "interface": iface_name,
                "down_bps": down_bps,
                "up_bps": up_bps,
            }
            self._snapshot["timestamp"] = int(time.time())


# ---------------------------------------------------------------------------
# Open-Meteo Weather Service (20-Minute Server Cache + Disk Persistence)
# ---------------------------------------------------------------------------


class WeatherService:
    def __init__(self) -> None:
        self._lock = asyncio.Lock()
        self._lat: Optional[float] = config.WEATHER_FALLBACK_LAT
        self._lon: Optional[float] = config.WEATHER_FALLBACK_LON
        self._geocoded = self._lat is not None and self._lon is not None
        self._cache: Optional[dict[str, Any]] = None
        self._cache_mono = 0.0
        self._load_disk_cache()

    @staticmethod
    def _is_configured() -> bool:
        return bool(
            config.WEATHER_GEOCODE_QUERY
            or config.WEATHER_GEOCODE_FALLBACK_QUERY
            or (config.WEATHER_FALLBACK_LAT is not None and config.WEATHER_FALLBACK_LON is not None)
        )

    def _display_location(self) -> str:
        return config.WEATHER_DISPLAY_NAME or config.WEATHER_GEOCODE_QUERY or "Local Weather"

    def _load_disk_cache(self) -> None:
        if not self._is_configured():
            return
        try:
            if config.WEATHER_CACHE_FILE.exists():
                data = json.loads(config.WEATHER_CACHE_FILE.read_text(encoding="utf-8"))
                if (
                    isinstance(data, dict)
                    and "temp_c" in data
                    and data.get("location") == self._display_location()
                ):
                    data["cached"] = True
                    self._cache = data
                    self._cache_mono = 0.0  # Force refresh when online
        except Exception:
            pass

    def _save_disk_cache(self, payload: dict[str, Any]) -> None:
        try:
            config.WEATHER_CACHE_FILE.write_text(
                json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
            )
        except Exception:
            pass

    async def _resolve_coords(self, client: httpx.AsyncClient) -> bool:
        if self._geocoded:
            return self._lat is not None and self._lon is not None

        queries = [q for q in (config.WEATHER_GEOCODE_QUERY, config.WEATHER_GEOCODE_FALLBACK_QUERY) if q]
        want_country = config.WEATHER_COUNTRY_CODE.upper()
        want_region = config.WEATHER_REGION_NAME.lower()

        for query in queries:
            try:
                params: dict[str, Any] = {
                    "name": query,
                    "count": 10,
                    "language": "en",
                    "format": "json",
                }
                if want_country and len(want_country) == 2:
                    params["countryCode"] = want_country
                resp = await client.get(
                    "https://geocoding-api.open-meteo.com/v1/search",
                    params=params,
                )
                if resp.status_code != 200:
                    continue
                results = resp.json().get("results") or []
                if not results:
                    continue
                best = None
                if want_country or want_region:
                    for item in results:
                        admin1 = str(item.get("admin1", "")).lower()
                        country = str(item.get("country_code", "")).upper()
                        country_ok = not want_country or country == want_country
                        region_ok = not want_region or want_region in admin1
                        if country_ok and region_ok:
                            best = item
                            break
                if best is None and want_country:
                    for item in results:
                        if str(item.get("country_code", "")).upper() == want_country:
                            best = item
                            break
                if best is None:
                    best = results[0]

                self._lat = float(best["latitude"])
                self._lon = float(best["longitude"])
                self._geocoded = True
                logger.info(
                    "Resolved %s coordinates: %.4f, %.4f (%s)",
                    self._display_location(),
                    self._lat,
                    self._lon,
                    best.get("name"),
                )
                return True
            except Exception as exc:
                logger.debug("Geocoding attempt '%s' failed: %s", query, exc)

        if config.WEATHER_FALLBACK_LAT is not None and config.WEATHER_FALLBACK_LON is not None:
            self._lat = config.WEATHER_FALLBACK_LAT
            self._lon = config.WEATHER_FALLBACK_LON
            self._geocoded = True
            logger.info(
                "Using configured fallback coordinates for %s: %.4f, %.4f",
                self._display_location(),
                self._lat,
                self._lon,
            )
            return True

        return False

    async def get_weather(self) -> dict[str, Any]:
        async with self._lock:
            display_loc = self._display_location()
            if not self._is_configured():
                return {
                    "location": "Location not set",
                    "region": "",
                    "temp_c": None,
                    "feels_like_c": None,
                    "humidity_pct": None,
                    "weather_code": None,
                    "condition": "Run setup.bat to configure",
                    "is_day": True,
                    "cached": False,
                    "stale": False,
                    "configured": False,
                    "updated_at": datetime.now(LOCAL_TZ).isoformat(timespec="seconds"),
                }

            now_mono = time.monotonic()
            if (
                self._cache is not None
                and self._cache_mono > 0.0
                and (now_mono - self._cache_mono) < config.WEATHER_CACHE_TTL_SEC
            ):
                result = dict(self._cache)
                result["cached"] = True
                return result

            try:
                async with httpx.AsyncClient(timeout=8.0) as client:
                    resolved = await self._resolve_coords(client)
                    if not resolved or self._lat is None or self._lon is None:
                        raise RuntimeError(f"Could not resolve coordinates for '{display_loc}'")
                    resp = await client.get(
                        "https://api.open-meteo.com/v1/forecast",
                        params={
                            "latitude": round(self._lat, 4),
                            "longitude": round(self._lon, 4),
                            "current": (
                                "temperature_2m,relative_humidity_2m,"
                                "apparent_temperature,is_day,weather_code"
                            ),
                            "timezone": config.WEATHER_TIMEZONE,
                        },
                    )
                    resp.raise_for_status()
                    data = resp.json()
                    curr = data.get("current") or {}
                    code = int(curr.get("weather_code", 0))
                    payload = {
                        "location": display_loc,
                        "region": config.WEATHER_REGION_NAME,
                        "temp_c": round(float(curr.get("temperature_2m", 0.0)), 1),
                        "feels_like_c": round(
                            float(curr.get("apparent_temperature", curr.get("temperature_2m", 0.0))),
                            1,
                        ),
                        "humidity_pct": int(round(float(curr.get("relative_humidity_2m", 0)))),
                        "weather_code": code,
                        "condition": _wmo_condition(code),
                        "is_day": bool(curr.get("is_day", 1)),
                        "cached": False,
                        "stale": False,
                        "configured": True,
                        "updated_at": datetime.now(LOCAL_TZ).isoformat(timespec="seconds"),
                    }
                    self._cache = payload
                    self._cache_mono = now_mono
                    self._save_disk_cache(payload)
                    return dict(payload)
            except Exception as exc:
                logger.warning("Weather fetch failed (%s); serving fallback.", exc)
                if self._cache is not None:
                    stale = dict(self._cache)
                    stale["cached"] = True
                    stale["stale"] = True
                    return stale
                return {
                    "location": display_loc,
                    "region": config.WEATHER_REGION_NAME,
                    "temp_c": None,
                    "feels_like_c": None,
                    "humidity_pct": None,
                    "weather_code": None,
                    "condition": "Offline",
                    "is_day": True,
                    "cached": False,
                    "stale": True,
                    "configured": True,
                    "updated_at": datetime.now(LOCAL_TZ).isoformat(timespec="seconds"),
                }


# ---------------------------------------------------------------------------
# Windows SMTC Worker (Dedicated COM/MTA Thread + Asyncio Event Loop)
# ---------------------------------------------------------------------------


def _empty_media_state() -> dict[str, Any]:
    return {
        "has_session": False,
        "is_spotify_or_zen": False,
        "title": "",
        "artist": "",
        "album": "",
        "source": "",
        "status": "none",
        "position_sec": 0.0,
        "duration_sec": 0.0,
        "can_seek": False,
        "has_artwork": False,
        "artwork_hash": "",
        "smtc_available": SMTC_BACKEND is not None,
    }


class SMTCWorker:
    """Runs Windows WinRT SMTC calls on a dedicated thread to avoid COM deadlocks."""

    def __init__(self) -> None:
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._thread: Optional[threading.Thread] = None
        self._ready = threading.Event()
        self._manager: Any = None
        self._art_lock = threading.Lock()
        self._art_bytes: Optional[bytes] = None
        self._art_mime: str = "image/jpeg"
        self._art_hash: str = ""
        self._art_raw_hash: str = ""
        self._art_track_key: str = ""
        self._art_refresh_polls: int = 0
        self._art_poll_counter: int = 0
        self._known_zen_aumids: set[str] = self._discover_zen_aumids()

    @staticmethod
    def _discover_zen_aumids() -> set[str]:
        """Discover Zen Browser's Windows AppUserModelId(s) (Firefox-fork hex hashes)."""
        found: set[str] = set()
        if IS_WINDOWS and winreg is not None:
            for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
                for base_key in (
                    r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths",
                    r"SOFTWARE\Clients\StartMenuInternet",
                ):
                    try:
                        with winreg.OpenKey(hive, base_key) as k:
                            idx = 0
                            while True:
                                try:
                                    sub = winreg.EnumKey(k, idx)
                                    idx += 1
                                except OSError:
                                    break
                                if "zen" in sub.lower():
                                    found.add(sub.lower())
                    except OSError:
                        continue
            # Also check Firefox-style taskbar / Toast AppUserModelId keys mentioning Zen
            try:
                with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"SOFTWARE\Classes\AppUserModelId") as k:
                    idx = 0
                    while True:
                        try:
                            sub = winreg.EnumKey(k, idx)
                            idx += 1
                        except OSError:
                            break
                        if "zen" in sub.lower():
                            found.add(sub.lower())
            except OSError:
                pass
        return found

    def start(self) -> None:
        if SMTC_BACKEND is None:
            logger.warning(
                "No WinRT/winsdk SMTC package found. Install winrt-runtime and "
                "winrt-Windows.Media.Control for Spotify/Zen Browser media controls."
            )
            return
        if self._thread and self._thread.is_alive():
            return
        self._thread = threading.Thread(
            target=self._thread_main, name="smtc-worker", daemon=True
        )
        self._thread.start()
        self._ready.wait(timeout=4.0)

    def stop(self) -> None:
        if self._loop and self._loop.is_running():
            self._loop.call_soon_threadsafe(self._loop.stop)
        if self._thread:
            self._thread.join(timeout=2.0)

    def _thread_main(self) -> None:
        if IS_WINDOWS:
            try:
                # COINIT_MULTITHREADED (0x0) for WinRT async broker calls
                ctypes.windll.ole32.CoInitializeEx(None, 0)
            except Exception:
                pass
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        self._loop = loop
        self._ready.set()
        try:
            loop.run_forever()
        finally:
            pending = asyncio.all_tasks(loop)
            for task in pending:
                task.cancel()
            if pending:
                loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
            loop.close()
            if IS_WINDOWS:
                try:
                    ctypes.windll.ole32.CoUninitialize()
                except Exception:
                    pass

    async def _get_manager(self) -> Any:
        if self._manager is not None:
            return self._manager
        self._manager = await asyncio.wait_for(SessionManager.request_async(), timeout=3.5)
        return self._manager

    def _is_preferred_app(self, app_id: str) -> bool:
        low = app_id.lower()
        if config.SPOTIFY_MODE == "app":
            return "spotify" in low
        browser_key = config.BROWSER_TYPE
        exe_stem = Path(config.BROWSER_EXE_PATH).stem.lower() if config.BROWSER_EXE_PATH else ""
        if browser_key == "zen":
            if "zen" in low or low in self._known_zen_aumids:
                return True
        elif browser_key == "firefox":
            if "firefox" in low or "308046b0af4a39cb" in low:
                return True
        elif browser_key == "edge":
            if "msedge" in low or "edge" in low:
                return True
        elif browser_key == "chrome":
            if "chrome" in low:
                return True
        elif browser_key == "brave":
            if "brave" in low:
                return True
        return (
            "spotify" in low
            or "zen" in low
            or low in self._known_zen_aumids
            or bool(exe_stem and exe_stem in low)
        )

    def _friendly_source(self, app_id: str) -> str:
        low = app_id.lower()
        if "zen" in low or low in self._known_zen_aumids:
            return "Zen Browser"
        if "spotify" in low:
            return "Spotify"
        if "chrome" in low:
            return "Chrome"
        if "edge" in low or "msedge" in low:
            return "Edge"
        if "firefox" in low:
            return "Firefox"
        if "brave" in low:
            return "Brave"
        # Detect Zen Browser Firefox-fork 16-char hex AUMID dynamically if zen.exe is running
        if len(low) == 16 and all(ch in "0123456789abcdef" for ch in low):
            try:
                for p in psutil.process_iter(["name"]):
                    if (p.info.get("name") or "").lower() == "zen.exe":
                        self._known_zen_aumids.add(low)
                        return "Zen Browser"
            except Exception:
                pass
        cleaned = app_id.replace(".exe", "").replace("_", " ").strip()
        return cleaned[:24] if cleaned else "Windows Media"

    def _select_session(self, mgr: Any) -> tuple[Any, bool]:
        try:
            sessions = list(mgr.get_sessions() or ())
        except Exception:
            sessions = []

        # 1. Prioritize Zen Browser or Spotify sessions
        preferred = [
            s for s in sessions if self._is_preferred_app(str(s.source_app_user_model_id or ""))
        ]
        if preferred:
            # Prefer a currently playing preferred session if multiple exist
            for s in preferred:
                try:
                    if s.get_playback_info().playback_status == PlaybackStatus.PLAYING:
                        return s, True
                except Exception:
                    pass
            return preferred[0], True

        # 2. Fall back to Windows current active session
        try:
            curr = mgr.get_current_session()
            if curr is not None:
                is_pref = self._is_preferred_app(str(curr.source_app_user_model_id or ""))
                return curr, is_pref
        except Exception:
            pass

        # 3. Last resort: any session
        if sessions:
            return sessions[0], False
        return None, False

    @staticmethod
    def _optimize_artwork(raw: bytes, hint: str) -> tuple[bytes, str]:
        """Downscale oversized PNG thumbnails (e.g. 700+ KB) for snappy mobile display."""
        mime = _detect_image_mime(raw, hint)
        if len(raw) <= 220_000:
            return raw, mime
        try:
            from PIL import Image

            with Image.open(io.BytesIO(raw)) as img:
                img = img.convert("RGB")
                if max(img.size) > 480:
                    img.thumbnail((480, 480), Image.Resampling.LANCZOS)
                buf = io.BytesIO()
                img.save(buf, format="JPEG", quality=86, optimize=True)
                return buf.getvalue(), "image/jpeg"
        except Exception:
            return raw, mime

    async def _read_artwork(self, thumb_ref: Any, track_key: str) -> tuple[bool, str]:
        """Read and hash SMTC thumbnail, re-checking across polls after track changes.

        Zen Browser / Spotify Web often updates title/artist before finishing the new
        cover thumbnail stream, so caching blindly on the first poll of a new track
        causes the previous song's cover to stick. Re-reading during the settle window
        (and periodically afterward) ensures cover art always stays in sync.
        """
        with self._art_lock:
            track_changed = track_key != self._art_track_key
            if track_changed:
                self._art_track_key = track_key
                self._art_refresh_polls = 15
                self._art_poll_counter = 0
                if thumb_ref is None:
                    self._art_bytes = None
                    self._art_hash = ""
                    self._art_raw_hash = ""
                    return False, ""
            else:
                self._art_poll_counter += 1
                if thumb_ref is None:
                    self._art_bytes = None
                    self._art_hash = ""
                    self._art_raw_hash = ""
                    return False, ""
                # During settle window after track change, re-read every poll;
                # afterward re-read every 2nd poll to catch late album-art updates cheaply.
                in_settle = self._art_refresh_polls > 0
                if in_settle:
                    self._art_refresh_polls -= 1
                elif self._art_bytes and (self._art_poll_counter % 2 != 0):
                    return True, self._art_hash

        stream = None
        reader = None
        try:
            stream = await asyncio.wait_for(thumb_ref.open_read_async(), timeout=2.5)
            size = int(stream.size)
            if size <= 0 or size > 8 * 1024 * 1024:
                return False, ""
            reader = DataReader(stream.get_input_stream_at(0))
            loaded = await asyncio.wait_for(reader.load_async(size), timeout=2.5)
            buf = bytearray(loaded)
            reader.read_bytes(buf)
            raw = bytes(buf)
            if not raw:
                return False, ""
            raw_digest = hashlib.sha1(raw).hexdigest()[:16]

            with self._art_lock:
                if raw_digest == self._art_raw_hash and self._art_bytes:
                    return True, self._art_hash

            hint = str(getattr(stream, "content_type", "") or "")
            out_bytes, mime = self._optimize_artwork(raw, hint)
            out_digest = hashlib.sha1(out_bytes).hexdigest()[:16]
            with self._art_lock:
                self._art_bytes = out_bytes
                self._art_mime = mime
                self._art_hash = out_digest
                self._art_raw_hash = raw_digest
                # If a brand-new cover arrived during settle window, shorten remaining settle polls
                if not track_changed:
                    self._art_refresh_polls = min(self._art_refresh_polls, 3)
            return True, out_digest
        except Exception as exc:
            logger.debug("Artwork read failed: %s", exc)
            with self._art_lock:
                if self._art_bytes and self._art_track_key == track_key:
                    return True, self._art_hash
            return False, ""
        finally:
            if reader is not None:
                try:
                    reader.close()
                except Exception:
                    pass
            if stream is not None:
                try:
                    stream.close()
                except Exception:
                    pass

    async def _fetch_state_async(self) -> dict[str, Any]:
        mgr = await self._get_manager()
        session, is_pref = self._select_session(mgr)
        if session is None:
            return _empty_media_state()

        app_id = str(session.source_app_user_model_id or "")
        pb = session.get_playback_info()
        pb_status = pb.playback_status if pb else None
        controls = pb.controls if pb else None

        status_str = "stopped"
        if pb_status == PlaybackStatus.PLAYING:
            status_str = "playing"
        elif pb_status == PlaybackStatus.PAUSED:
            status_str = "paused"
        elif pb_status == PlaybackStatus.CHANGING:
            status_str = "playing"
        elif pb_status == PlaybackStatus.CLOSED:
            return _empty_media_state()

        mp = await asyncio.wait_for(session.try_get_media_properties_async(), timeout=2.5)
        title = (getattr(mp, "title", "") or "").strip() if mp else ""
        artist = (getattr(mp, "artist", "") or "").strip() if mp else ""
        album = (getattr(mp, "album_title", "") or "").strip() if mp else ""

        # Empty/idle browser tab or closed media player
        if not title and status_str in ("stopped", "none"):
            return _empty_media_state()
        if not title:
            return _empty_media_state()

        tl = session.get_timeline_properties()
        pos_ticks, end_ticks, _, _ = _live_position_ticks(tl, status_str == "playing")
        pos_sec = round(pos_ticks / config.TICKS_PER_SECOND, 2)
        dur_sec = round(end_ticks / config.TICKS_PER_SECOND, 2)

        can_seek = bool(
            controls is not None
            and getattr(controls, "is_playback_position_enabled", False)
            and dur_sec > 0
        )

        track_key = f"{app_id}|{title}|{artist}|{album}"
        thumb_ref = getattr(mp, "thumbnail", None) if mp else None
        has_art, art_hash = await self._read_artwork(thumb_ref, track_key)

        return {
            "has_session": True,
            "is_spotify_or_zen": is_pref,
            "title": title,
            "artist": artist,
            "album": album,
            "source": self._friendly_source(app_id),
            "source_app_id": app_id,
            "status": status_str,
            "position_sec": pos_sec,
            "duration_sec": dur_sec,
            "can_seek": can_seek,
            "has_artwork": has_art,
            "artwork_hash": art_hash,
            "smtc_available": True,
        }

    async def _control_async(self, action: str, position_sec: Optional[float] = None) -> dict[str, Any]:
        mgr = await self._get_manager()
        session, _ = self._select_session(mgr)
        if session is None:
            return {"ok": False, "action": action, "message": "No active media session"}

        if action == "prev":
            ok = bool(await asyncio.wait_for(session.try_skip_previous_async(), timeout=3.0))
            return {
                "ok": ok,
                "action": action,
                "message": "Skipped to previous" if ok else "Previous track unavailable",
            }

        if action == "next":
            ok = bool(await asyncio.wait_for(session.try_skip_next_async(), timeout=3.0))
            return {
                "ok": ok,
                "action": action,
                "message": "Skipped to next" if ok else "Next track unavailable",
            }

        if action == "play_pause":
            ok = bool(await asyncio.wait_for(session.try_toggle_play_pause_async(), timeout=3.0))
            return {
                "ok": ok,
                "action": action,
                "message": "Toggled playback" if ok else "Play/pause unavailable",
            }

        if action in ("seek_back", "seek_forward", "seek_to"):
            pb = session.get_playback_info()
            is_playing = pb is not None and pb.playback_status == PlaybackStatus.PLAYING
            tl = session.get_timeline_properties()
            if tl is None:
                return {
                    "ok": False,
                    "action": action,
                    "message": "Seek not supported for this track",
                }
            pos_ticks, end_ticks, min_seek_ticks, max_seek_ticks = _live_position_ticks(
                tl, is_playing
            )
            delta = config.SEEK_STEP_SECONDS * config.TICKS_PER_SECOND
            upper = max_seek_ticks if max_seek_ticks > 0 else end_ticks
            if action == "seek_back":
                target = max(min_seek_ticks, pos_ticks - delta)
            elif action == "seek_forward":
                target = min(upper, pos_ticks + delta) if upper > 0 else pos_ticks + delta
            else:
                req_ticks = int(max(0.0, float(position_sec or 0.0)) * config.TICKS_PER_SECOND)
                target = max(min_seek_ticks, req_ticks)
                if upper > 0:
                    target = min(upper, target)

            try:
                ok = bool(
                    await asyncio.wait_for(
                        session.try_change_playback_position_async(int(target)),
                        timeout=3.0,
                    )
                )
            except Exception as exc:
                logger.debug("Seek error: %s", exc)
                ok = False

            if not ok:
                return {
                    "ok": False,
                    "action": action,
                    "message": "Seek not supported for this track",
                }
            msg = (
                "Seeked −10s"
                if action == "seek_back"
                else "Seeked +10s"
                if action == "seek_forward"
                else "Seeked"
            )
            return {
                "ok": True,
                "action": action,
                "position_sec": round(target / config.TICKS_PER_SECOND, 2),
                "message": msg,
            }

        return {"ok": False, "action": action, "message": f"Unknown action: {action}"}

    def _run_coro(self, coro: Any, timeout: float = 4.0) -> Any:
        if self._loop is None or not self._loop.is_running():
            raise RuntimeError("SMTC worker not running")
        future = asyncio.run_coroutine_threadsafe(coro, self._loop)
        try:
            return future.result(timeout=timeout)
        except concurrent.futures.TimeoutError as exc:
            future.cancel()
            # Reset manager handle in case WinRT COM broker restarted
            self._manager = None
            raise TimeoutError("SMTC call timed out") from exc

    def get_state(self) -> dict[str, Any]:
        if SMTC_BACKEND is None:
            return _empty_media_state()
        try:
            return self._run_coro(self._fetch_state_async(), timeout=4.0)
        except Exception as exc:
            logger.debug("SMTC state error: %s", exc)
            self._manager = None
            return _empty_media_state()

    def control(self, action: str, position_sec: Optional[float] = None) -> dict[str, Any]:
        if SMTC_BACKEND is None:
            return {
                "ok": False,
                "action": action,
                "message": "Install winrt-Windows.Media.Control on Windows",
            }
        try:
            return self._run_coro(self._control_async(action, position_sec), timeout=4.5)
        except Exception as exc:
            logger.debug("SMTC control error: %s", exc)
            self._manager = None
            return {"ok": False, "action": action, "message": "Media control unavailable"}

    def get_artwork(self) -> Optional[tuple[bytes, str, str]]:
        with self._art_lock:
            if not self._art_bytes:
                return None
            return (self._art_bytes, self._art_mime, self._art_hash)


# ---------------------------------------------------------------------------
# Browser & Native Spotify App Locator / Launcher
# ---------------------------------------------------------------------------


def _registry_app_path(exe_name: str) -> Optional[str]:
    if not IS_WINDOWS or winreg is None:
        return None
    subkey = rf"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\{exe_name}"
    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        for access in (winreg.KEY_READ, winreg.KEY_READ | winreg.KEY_WOW64_64KEY):
            try:
                with winreg.OpenKey(hive, subkey, 0, access) as key:
                    exe_val, _ = winreg.QueryValueEx(key, None)
                    if exe_val and Path(str(exe_val).strip('"')).is_file():
                        return str(Path(str(exe_val).strip('"')))
            except OSError:
                continue
    return None


def _browser_specs() -> dict[str, dict[str, Any]]:
    local_app = os.environ.get("LOCALAPPDATA", "")
    prog = os.environ.get("ProgramFiles", r"C:\Program Files")
    prog86 = os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")
    return {
        "zen": {
            "name": "Zen Browser",
            "exe": "zen.exe",
            "paths": [
                Path(local_app) / "Programs" / "Zen Browser" / "zen.exe" if local_app else None,
                Path(prog) / "Zen Browser" / "zen.exe",
                Path(prog86) / "Zen Browser" / "zen.exe",
            ],
            "which": ("zen", "zen.exe"),
        },
        "firefox": {
            "name": "Firefox",
            "exe": "firefox.exe",
            "paths": [
                Path(prog) / "Mozilla Firefox" / "firefox.exe",
                Path(prog86) / "Mozilla Firefox" / "firefox.exe",
                Path(local_app) / "Mozilla Firefox" / "firefox.exe" if local_app else None,
            ],
            "which": ("firefox", "firefox.exe"),
        },
        "edge": {
            "name": "Microsoft Edge",
            "exe": "msedge.exe",
            "paths": [
                Path(prog86) / "Microsoft" / "Edge" / "Application" / "msedge.exe",
                Path(prog) / "Microsoft" / "Edge" / "Application" / "msedge.exe",
            ],
            "which": ("msedge", "msedge.exe"),
        },
        "chrome": {
            "name": "Google Chrome",
            "exe": "chrome.exe",
            "paths": [
                Path(prog) / "Google" / "Chrome" / "Application" / "chrome.exe",
                Path(prog86) / "Google" / "Chrome" / "Application" / "chrome.exe",
                Path(local_app) / "Google" / "Chrome" / "Application" / "chrome.exe" if local_app else None,
            ],
            "which": ("chrome", "chrome.exe"),
        },
        "brave": {
            "name": "Brave",
            "exe": "brave.exe",
            "paths": [
                Path(prog) / "BraveSoftware" / "Brave-Browser" / "Application" / "brave.exe",
                Path(prog86) / "BraveSoftware" / "Brave-Browser" / "Application" / "brave.exe",
                Path(local_app) / "BraveSoftware" / "Brave-Browser" / "Application" / "brave.exe" if local_app else None,
            ],
            "which": ("brave", "brave.exe"),
        },
    }


def find_browser(browser_type: Optional[str] = None, explicit_path: str = "") -> Optional[str]:
    btype = (browser_type or config.BROWSER_TYPE or "zen").strip().lower()
    if btype == "default":
        return None

    exe_override = (explicit_path or config.BROWSER_EXE_PATH).strip().strip('"')
    if exe_override:
        p = Path(exe_override)
        if p.is_file():
            return str(p)

    spec = _browser_specs().get(btype)
    if not spec:
        return None

    for path in spec["paths"]:
        if path and path.is_file():
            return str(path)

    reg_hit = _registry_app_path(spec["exe"])
    if reg_hit:
        return reg_hit

    for name in spec["which"]:
        found = shutil.which(name)
        if found:
            return found

    return None


def find_zen_browser() -> Optional[str]:
    return find_browser()


def find_spotify_app() -> Optional[str]:
    if config.SPOTIFY_APP_PATH:
        p = Path(config.SPOTIFY_APP_PATH.strip('"'))
        if p.is_file():
            return str(p)

    app_data = os.environ.get("APPDATA", "")
    local_app = os.environ.get("LOCALAPPDATA", "")
    prog = os.environ.get("ProgramFiles", r"C:\Program Files")
    candidates = [
        Path(app_data) / "Spotify" / "Spotify.exe" if app_data else None,
        Path(local_app) / "Microsoft" / "WindowsApps" / "Spotify.exe" if local_app else None,
        Path(prog) / "Spotify" / "Spotify.exe",
    ]
    for path in candidates:
        if path and path.is_file():
            return str(path)

    reg_hit = _registry_app_path("Spotify.exe")
    if reg_hit:
        return reg_hit

    return shutil.which("Spotify.exe") or shutil.which("spotify")


def launch_spotify_in_zen() -> dict[str, Any]:
    if config.SPOTIFY_MODE == "app":
        exe = find_spotify_app()
        if exe:
            try:
                subprocess.Popen(
                    [exe],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    stdin=subprocess.DEVNULL,
                    creationflags=DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP,
                    close_fds=True,
                )
                logger.info("Launched Spotify Desktop App (%s)", exe)
                return {
                    "ok": True,
                    "launched": "spotify_app",
                    "message": "Launching Spotify app...",
                }
            except Exception as exc:
                logger.warning("Failed to launch Spotify app (%s); trying spotify: URI.", exc)
        if IS_WINDOWS and hasattr(os, "startfile"):
            try:
                os.startfile("spotify:")  # type: ignore[attr-defined]
                return {
                    "ok": True,
                    "launched": "spotify_uri",
                    "message": "Launching Spotify app...",
                }
            except Exception as exc:
                logger.warning("spotify: URI launch failed: %s", exc)
        return {
            "ok": False,
            "launched": "none",
            "message": "Spotify app not found — run setup.bat to switch to web mode or set path",
        }

    url = config.SPOTIFY_WEB_URL
    browser_name = config.BROWSER_NAME
    browser_exe = find_browser()
    if browser_exe:
        try:
            subprocess.Popen(
                [browser_exe, url],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                stdin=subprocess.DEVNULL,
                creationflags=DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP,
                close_fds=True,
            )
            logger.info("Launched Spotify Web in %s (%s)", browser_name, browser_exe)
            return {
                "ok": True,
                "launched": "browser",
                "message": f"Launching Spotify on {browser_name}...",
            }
        except Exception as exc:
            logger.warning("Failed to launch %s (%s); falling back to default.", browser_name, exc)

    try:
        opened = webbrowser.open(url, new=2)
        return {
            "ok": bool(opened),
            "launched": "default",
            "message": (
                f"Opened Spotify in {browser_name}"
                if config.BROWSER_TYPE == "default" and opened
                else f"{browser_name} not found — opened Spotify in default browser"
                if opened
                else "Could not open Spotify Web"
            ),
        }
    except Exception as exc:
        logger.warning("Default browser launch failed: %s", exc)
        return {"ok": False, "launched": "default", "message": "Could not launch browser"}


# ---------------------------------------------------------------------------
# Windows Core Audio Master Volume Controller (Pure ctypes, Zero Dependencies)
# ---------------------------------------------------------------------------


class _GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", ctypes.c_uint32),
        ("Data2", ctypes.c_uint16),
        ("Data3", ctypes.c_uint16),
        ("Data4", ctypes.c_ubyte * 8),
    ]

    @classmethod
    def from_str(cls, s: str) -> "_GUID":
        g = cls()
        ctypes.OleDLL("ole32").CLSIDFromString(ctypes.c_wchar_p(s), ctypes.byref(g))
        return g


def _com_vtbl(ptr: ctypes.c_void_p) -> Any:
    return ctypes.cast(ptr, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents


class WindowsVolumeController:
    """Thread-safe Windows master audio endpoint volume controller via Core Audio COM."""

    _CLSID_ENUM = "{BCDE0395-E52F-467C-8E3D-C4579291692E}"
    _IID_ENUM = "{A95664D2-9614-4F35-A746-DE8DB63617E6}"
    _IID_VOL = "{5CDF2C82-841E-4546-9722-0CF74078229A}"
    _CLSCTX_ALL = 23

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._clsid_enum: Optional[_GUID] = None
        self._iid_enum: Optional[_GUID] = None
        self._iid_vol: Optional[_GUID] = None
        if IS_WINDOWS:
            try:
                self._clsid_enum = _GUID.from_str(self._CLSID_ENUM)
                self._iid_enum = _GUID.from_str(self._IID_ENUM)
                self._iid_vol = _GUID.from_str(self._IID_VOL)
            except Exception as exc:
                logger.debug("Volume GUID init failed: %s", exc)

    def _with_endpoint(self, fn: Any) -> Any:
        if not IS_WINDOWS or self._clsid_enum is None:
            return {"ok": False, "level": None, "muted": False, "message": "Volume control requires Windows"}

        ole32 = ctypes.windll.ole32
        co_hr = ole32.CoInitializeEx(None, 0)
        did_init = co_hr in (0, 1)  # S_OK or S_FALSE
        enum_ptr = ctypes.c_void_p()
        dev_ptr = ctypes.c_void_p()
        vol_ptr = ctypes.c_void_p()
        try:
            hr = ole32.CoCreateInstance(
                ctypes.byref(self._clsid_enum),
                None,
                self._CLSCTX_ALL,
                ctypes.byref(self._iid_enum),
                ctypes.byref(enum_ptr),
            )
            if hr < 0 or not enum_ptr.value:
                raise OSError(f"CoCreateInstance failed: {hr:#x}")

            get_default = ctypes.WINFUNCTYPE(
                ctypes.c_long,
                ctypes.c_void_p,
                ctypes.c_int,
                ctypes.c_int,
                ctypes.POINTER(ctypes.c_void_p),
            )(_com_vtbl(enum_ptr)[4])
            hr = get_default(enum_ptr, 0, 1, ctypes.byref(dev_ptr))  # eRender, eMultimedia
            if hr < 0 or not dev_ptr.value:
                raise OSError(f"GetDefaultAudioEndpoint failed: {hr:#x}")

            activate = ctypes.WINFUNCTYPE(
                ctypes.c_long,
                ctypes.c_void_p,
                ctypes.POINTER(_GUID),
                ctypes.c_uint32,
                ctypes.c_void_p,
                ctypes.POINTER(ctypes.c_void_p),
            )(_com_vtbl(dev_ptr)[3])
            hr = activate(
                dev_ptr,
                ctypes.byref(self._iid_vol),
                self._CLSCTX_ALL,
                None,
                ctypes.byref(vol_ptr),
            )
            if hr < 0 or not vol_ptr.value:
                raise OSError(f"Activate IAudioEndpointVolume failed: {hr:#x}")

            return fn(vol_ptr)
        finally:
            for ptr in (vol_ptr, dev_ptr, enum_ptr):
                if ptr.value:
                    try:
                        release = ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)(
                            _com_vtbl(ptr)[2]
                        )
                        release(ptr)
                    except Exception:
                        pass
            if did_init:
                try:
                    ole32.CoUninitialize()
                except Exception:
                    pass

    @staticmethod
    def _read_from_vol(vol_ptr: ctypes.c_void_p) -> dict[str, Any]:
        get_scalar = ctypes.WINFUNCTYPE(
            ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(ctypes.c_float)
        )(_com_vtbl(vol_ptr)[9])
        get_mute = ctypes.WINFUNCTYPE(
            ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(ctypes.c_int)
        )(_com_vtbl(vol_ptr)[15])

        lvl = ctypes.c_float(0.0)
        muted = ctypes.c_int(0)
        hr1 = get_scalar(vol_ptr, ctypes.byref(lvl))
        hr2 = get_mute(vol_ptr, ctypes.byref(muted))
        if hr1 < 0:
            raise OSError(f"GetMasterVolumeLevelScalar failed: {hr1:#x}")
        return {
            "ok": True,
            "level": max(0, min(100, int(round(float(lvl.value) * 100.0)))),
            "muted": bool(muted.value) if hr2 >= 0 else False,
        }

    def get_volume(self) -> dict[str, Any]:
        with self._lock:
            try:
                return self._with_endpoint(self._read_from_vol)
            except Exception as exc:
                logger.debug("Volume read failed: %s", exc)
                return {"ok": False, "level": None, "muted": False, "message": "Volume unavailable"}

    def set_volume(
        self, level: Optional[int] = None, muted: Optional[bool] = None
    ) -> dict[str, Any]:
        with self._lock:
            try:
                def _apply(vol_ptr: ctypes.c_void_p) -> dict[str, Any]:
                    if level is not None:
                        clamped = max(0, min(100, int(level)))
                        set_scalar = ctypes.WINFUNCTYPE(
                            ctypes.c_long,
                            ctypes.c_void_p,
                            ctypes.c_float,
                            ctypes.c_void_p,
                        )(_com_vtbl(vol_ptr)[7])
                        hr = set_scalar(vol_ptr, ctypes.c_float(clamped / 100.0), None)
                        if hr < 0:
                            raise OSError(f"SetMasterVolumeLevelScalar failed: {hr:#x}")
                    if muted is not None:
                        set_mute = ctypes.WINFUNCTYPE(
                            ctypes.c_long,
                            ctypes.c_void_p,
                            ctypes.c_int,
                            ctypes.c_void_p,
                        )(_com_vtbl(vol_ptr)[14])
                        hr = set_mute(vol_ptr, 1 if muted else 0, None)
                        if hr < 0:
                            raise OSError(f"SetMute failed: {hr:#x}")
                    return self._read_from_vol(vol_ptr)

                return self._with_endpoint(_apply)
            except Exception as exc:
                logger.debug("Volume set failed: %s", exc)
                return {"ok": False, "level": None, "muted": False, "message": "Volume control failed"}


class WindowsAudioMeter:
    """Zero-dependency Windows Core Audio stereo peak meter (IAudioMeterInformation)."""

    _CLSID_ENUM = "{BCDE0395-E52F-467C-8E3D-C4579291692E}"
    _IID_ENUM = "{A95664D2-9614-4F35-A746-DE8DB63617E6}"
    _IID_METER = "{C02216F6-8C67-4B5B-9D00-D008E73E0064}"
    _CLSCTX_ALL = 23

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._clsid_enum: Optional[_GUID] = None
        self._iid_enum: Optional[_GUID] = None
        self._iid_meter: Optional[_GUID] = None
        self._ole_ready = False
        if IS_WINDOWS:
            try:
                self._clsid_enum = _GUID.from_str(self._CLSID_ENUM)
                self._iid_enum = _GUID.from_str(self._IID_ENUM)
                self._iid_meter = _GUID.from_str(self._IID_METER)
                self._ole_ready = True
            except Exception:
                pass

    def _sample_once(self) -> tuple[float, float, float]:
        if not self._ole_ready or self._clsid_enum is None:
            return (0.0, 0.0, 0.0)
        ole32 = ctypes.windll.ole32
        co_hr = ole32.CoInitializeEx(None, 0)
        did_init = co_hr in (0, 1)
        enum_ptr = ctypes.c_void_p()
        dev_ptr = ctypes.c_void_p()
        meter_ptr = ctypes.c_void_p()
        try:
            hr = ole32.CoCreateInstance(
                ctypes.byref(self._clsid_enum),
                None,
                self._CLSCTX_ALL,
                ctypes.byref(self._iid_enum),
                ctypes.byref(enum_ptr),
            )
            if hr < 0 or not enum_ptr.value:
                return (0.0, 0.0, 0.0)

            get_default = ctypes.WINFUNCTYPE(
                ctypes.c_long,
                ctypes.c_void_p,
                ctypes.c_int,
                ctypes.c_int,
                ctypes.POINTER(ctypes.c_void_p),
            )(_com_vtbl(enum_ptr)[4])
            hr = get_default(enum_ptr, 0, 1, ctypes.byref(dev_ptr))
            if hr < 0 or not dev_ptr.value:
                return (0.0, 0.0, 0.0)

            activate = ctypes.WINFUNCTYPE(
                ctypes.c_long,
                ctypes.c_void_p,
                ctypes.POINTER(_GUID),
                ctypes.c_uint32,
                ctypes.c_void_p,
                ctypes.POINTER(ctypes.c_void_p),
            )(_com_vtbl(dev_ptr)[3])
            hr = activate(
                dev_ptr,
                ctypes.byref(self._iid_meter),
                self._CLSCTX_ALL,
                None,
                ctypes.byref(meter_ptr),
            )
            if hr < 0 or not meter_ptr.value:
                return (0.0, 0.0, 0.0)

            get_peak = ctypes.WINFUNCTYPE(
                ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(ctypes.c_float)
            )(_com_vtbl(meter_ptr)[3])
            get_ch_count = ctypes.WINFUNCTYPE(
                ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32)
            )(_com_vtbl(meter_ptr)[4])
            get_ch_peaks = ctypes.WINFUNCTYPE(
                ctypes.c_long,
                ctypes.c_void_p,
                ctypes.c_uint32,
                ctypes.POINTER(ctypes.c_float),
            )(_com_vtbl(meter_ptr)[5])

            pk = ctypes.c_float(0.0)
            hr = get_peak(meter_ptr, ctypes.byref(pk))
            peak = max(0.0, min(1.0, float(pk.value))) if hr >= 0 else 0.0

            left = peak
            right = peak
            cc = ctypes.c_uint32(0)
            if get_ch_count(meter_ptr, ctypes.byref(cc)) >= 0 and cc.value >= 2:
                arr = (ctypes.c_float * cc.value)()
                if get_ch_peaks(meter_ptr, cc.value, arr) >= 0:
                    left = max(0.0, min(1.0, float(arr[0])))
                    right = max(0.0, min(1.0, float(arr[1])))
            return (peak, left, right)
        except Exception:
            return (0.0, 0.0, 0.0)
        finally:
            for ptr in (meter_ptr, dev_ptr, enum_ptr):
                if ptr.value:
                    try:
                        release = ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)(
                            _com_vtbl(ptr)[2]
                        )
                        release(ptr)
                    except Exception:
                        pass
            if did_init:
                try:
                    ole32.CoUninitialize()
                except Exception:
                    pass

    def get_peaks(self) -> tuple[float, float, float]:
        with self._lock:
            return self._sample_once()


# ---------------------------------------------------------------------------
# FastAPI Application & Lifecycle
# ---------------------------------------------------------------------------

stats_sampler = SystemStatsSampler()
weather_service = WeatherService()
smtc_worker = SMTCWorker()
volume_ctrl = WindowsVolumeController()
audio_meter = WindowsAudioMeter()


@asynccontextmanager
async def lifespan(app: FastAPI):
    video_wp = config.STATIC_DIR / "wallpaper.mp4"
    if video_wp.is_file():
        logger.info("Loaded live looped video wallpaper: %s", video_wp)
    elif config.WALLPAPER_PATH.is_file():
        logger.info("Loaded custom wallpaper: %s", config.WALLPAPER_PATH)
    else:
        logger.warning(
            "Custom wallpaper not found at %s — using warm amber-to-charcoal gradient fallback. "
            "Drop your Pikachu rain wallpaper there to enable it automatically.",
            config.WALLPAPER_PATH,
        )

    if config.SPOTIFY_MODE == "app":
        sp_path = find_spotify_app()
        logger.info(
            "Spotify mode: Native App (%s)",
            sp_path if sp_path else "will try spotify: URI",
        )
    else:
        browser_path = find_browser()
        logger.info(
            "Spotify mode: Web via %s (%s)",
            config.BROWSER_NAME,
            browser_path if browser_path else "default browser fallback",
        )
    logger.info("SMTC backend: %s", SMTC_BACKEND or "Unavailable")

    stats_sampler.start()
    smtc_worker.start()

    # Warm weather cache asynchronously so startup is instant
    asyncio.create_task(weather_service.get_weather())

    yield

    smtc_worker.stop()
    stats_sampler.stop()


app = FastAPI(title="Pikachu Desk Dashboard", lifespan=lifespan)


class MediaControlRequest(BaseModel):
    action: Literal["prev", "seek_back", "play_pause", "seek_forward", "next", "seek_to"]
    position_sec: Optional[float] = None


class VolumeUpdateRequest(BaseModel):
    level: Optional[int] = None
    muted: Optional[bool] = None


# Mount static directory
config.STATIC_DIR.mkdir(parents=True, exist_ok=True)
app.mount("/static", StaticFiles(directory=str(config.STATIC_DIR)), name="static")


@app.get("/", include_in_schema=False)
async def serve_index() -> FileResponse:
    return FileResponse(config.STATIC_DIR / "index.html", media_type="text/html")


@app.get("/manifest.json", include_in_schema=False)
async def serve_manifest() -> FileResponse:
    return FileResponse(
        config.STATIC_DIR / "manifest.json",
        media_type="application/manifest+json",
    )


@app.get("/api/config")
async def api_config() -> JSONResponse:
    net_label = config.NET_LABEL
    if not net_label:
        net_label = (
            config.NET_INTERFACE.upper()
            if config.NET_INTERFACE and config.NET_INTERFACE.lower() != "auto"
            else "WI-FI / NET"
        )
    return JSONResponse(
        {
            "device_name": config.DEVICE_NAME,
            "cpu_label": CPU_DISPLAY_LABEL,
            "gpu_label": config.GPU_LABEL or "GPU",
            "memory_label": config.MEMORY_LABEL,
            "storage_label": config.STORAGE_LABEL,
            "net_label": net_label,
            "stats_cards": config.STATS_CARDS,
            "cpu_temp_source": config.CPU_TEMP_SOURCE,
            "spotify_mode": config.SPOTIFY_MODE,
            "browser_type": config.BROWSER_TYPE,
            "browser_name": config.BROWSER_NAME,
            "weather_location": config.WEATHER_DISPLAY_NAME,
            "weather_configured": bool(
                config.WEATHER_GEOCODE_QUERY
                or config.WEATHER_GEOCODE_FALLBACK_QUERY
                or (
                    config.WEATHER_FALLBACK_LAT is not None
                    and config.WEATHER_FALLBACK_LON is not None
                )
            ),
        }
    )


@app.get("/api/stats")
async def api_stats() -> JSONResponse:
    return JSONResponse(stats_sampler.get_snapshot())


@app.get("/api/weather")
async def api_weather() -> JSONResponse:
    data = await weather_service.get_weather()
    return JSONResponse(data)


@app.get("/api/media")
async def api_media() -> JSONResponse:
    state = await asyncio.to_thread(smtc_worker.get_state)
    vol = await asyncio.to_thread(volume_ctrl.get_volume)
    state["volume"] = {"level": vol.get("level"), "muted": bool(vol.get("muted", False))}
    return JSONResponse(state)


@app.get("/api/volume")
async def api_volume_get() -> JSONResponse:
    vol = await asyncio.to_thread(volume_ctrl.get_volume)
    return JSONResponse(vol)


@app.post("/api/volume")
async def api_volume_set(req: VolumeUpdateRequest) -> JSONResponse:
    vol = await asyncio.to_thread(volume_ctrl.set_volume, req.level, req.muted)
    return JSONResponse(vol)


@app.websocket("/ws/audio")
async def ws_audio_peaks(websocket: WebSocket) -> None:
    await websocket.accept()
    try:
        while True:
            peak, left, right = await asyncio.to_thread(audio_meter.get_peaks)
            await websocket.send_json(
                {
                    "p": round(peak, 3),
                    "l": round(left, 3),
                    "r": round(right, 3),
                }
            )
            await asyncio.sleep(0.05)  # ~20 Hz peak feed (lightweight on LAN & mobile)
    except (WebSocketDisconnect, RuntimeError, Exception):
        pass


@app.get("/api/media/artwork")
async def api_media_artwork() -> Response:
    art = smtc_worker.get_artwork()
    if art is None:
        raise HTTPException(status_code=404, detail="No artwork available")
    data, mime, digest = art
    return Response(
        content=data,
        media_type=mime,
        headers={
            "ETag": f'"{digest}"',
            "Cache-Control": "public, max-age=300",
        },
    )


@app.post("/api/media/control")
async def api_media_control(req: MediaControlRequest) -> JSONResponse:
    result = await asyncio.to_thread(smtc_worker.control, req.action, req.position_sec)
    return JSONResponse(result)


@app.post("/api/media/launch")
async def api_media_launch() -> JSONResponse:
    result = await asyncio.to_thread(launch_spotify_in_zen)
    return JSONResponse(result)


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host=config.HOST, port=config.PORT, log_level="info")
