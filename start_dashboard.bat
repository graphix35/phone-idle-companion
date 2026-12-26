@echo off
setlocal enabledelayedexpansion
title Pikachu Desk Dashboard
cd /d "%~dp0"

set "HOST=0.0.0.0"
set "PORT=5000"
set "DEVICE_NAME=MY PC"
set "PHONE_NAME=Phone"
set "LAN_IP=localhost"

:: Locate Python interpreter (supports PATH 'python' or 'py -3')
set "PY_EXE="
for /f "usebackq delims=" %%p in (`where python 2^>nul`) do (
    if not defined PY_EXE (
        "%%p" -c "import sys; raise SystemExit(0 if sys.version_info >= (3,10) else 1)" >nul 2>nul
        if not errorlevel 1 set "PY_EXE=%%p"
    )
)
if not defined PY_EXE (
    where py >nul 2>nul
    if not errorlevel 1 (
        for /f "usebackq delims=" %%p in (`py -3 -c "import sys; print(sys.executable) if sys.version_info >= (3,10) else sys.exit(1)" 2^>nul`) do (
            if not defined PY_EXE set "PY_EXE=%%p"
        )
    )
)
if not defined PY_EXE (
    echo.
    echo  [!] Python 3.10+ not found. Please run setup.bat to install Python and libraries.
    echo.
    pause
    exit /b 1
)

:: Verify core libraries exist
"%PY_EXE%" -c "import fastapi, uvicorn, httpx, psutil" >nul 2>nul
if errorlevel 1 (
    echo.
    echo  [!] Missing Python libraries. Please run setup.bat to install them automatically.
    echo.
    pause
    exit /b 1
)

:: Read safe settings from config.py (which loads .env)
for /f "usebackq tokens=1* delims==" %%a in (`"%PY_EXE%" -c "import config; print('HOST=' + config.HOST); print('PORT=' + str(config.PORT)); print('DEVICE_NAME=' + config.DEVICE_NAME); print('PHONE_NAME=' + config.PHONE_NAME)" 2^>nul`) do (
    if "%%a"=="HOST" set "HOST=%%b"
    if "%%a"=="PORT" set "PORT=%%b"
    if "%%a"=="DEVICE_NAME" set "DEVICE_NAME=%%b"
    if "%%a"=="PHONE_NAME" set "PHONE_NAME=%%b"
)

title Pikachu Desk Dashboard ^(%DEVICE_NAME%^)

:: Detect primary Wi-Fi / LAN IPv4 address using Python (no locale-dependent parsing)
for /f "usebackq delims=" %%i in (`"%PY_EXE%" -c "import socket; s=socket.socket(socket.AF_INET,socket.SOCK_DGRAM); s.connect(('8.8.8.8',80)); print(s.getsockname()[0]); s.close()" 2^>nul`) do (
    set "LAN_IP=%%i"
)

echo.
echo  ================================================================
echo     PIKACHU EXCLUSIVE DESK DASHBOARD  [%DEVICE_NAME% -^> %PHONE_NAME%]
echo  ================================================================
echo.
if not exist "%~dp0.env" (
    echo     [Tip] No .env found yet. Run setup.bat to configure your
    echo           city, PC name, browser path, and port!
    echo.
)
echo     Open on %PHONE_NAME% (same Wi-Fi):
echo       http://%LAN_IP%:%PORT%
echo.
echo     Open locally on PC:
echo       http://127.0.0.1:%PORT%
echo.
echo     Optional USB ADB reverse (enables native Wake Lock + zero Wi-Fi lag):
echo       adb reverse tcp:%PORT% tcp:%PORT%
echo       Then open http://localhost:%PORT% on your %PHONE_NAME%!
echo.
if not exist "%~dp0static\wallpaper.jpg" (
    echo     [Reminder] Drop your custom wallpaper at:
    echo       %~dp0static\wallpaper.jpg
    echo     ^(Using warm amber-to-charcoal gradient fallback until then.^)
    echo.
)
echo     Press Ctrl+C to stop the server.
echo  ================================================================
echo.

"%PY_EXE%" -m uvicorn server:app --host %HOST% --port %PORT% --no-access-log

echo.
echo  Dashboard server stopped.
pause
