@echo off
setlocal EnableExtensions
title Pikachu Desk Dashboard - Setup Wizard
cd /d "%~dp0"

echo.
echo  ================================================================
echo     PIKACHU DESK DASHBOARD - AUTO-INSTALLER ^& SETUP WIZARD
echo  ================================================================
echo.

:: ------------------------------------------------------------------
:: 1. Locate a real Python 3.10+ interpreter (skip MS Store alias)
:: ------------------------------------------------------------------
set "PY_EXE="
call :FIND_PYTHON

if not defined PY_EXE (
    echo  [!] Python 3.10+ was not found on this PC.
    echo      Attempting automatic installation of Python 3.12...
    echo.
    call :INSTALL_PYTHON
    call :REFRESH_PATH
    call :FIND_PYTHON
)

if not defined PY_EXE (
    echo.
    echo  [Error] Automatic Python installation could not be completed.
    echo          Please install Python 3.12+ from:
    echo            https://www.python.org/downloads/
    echo          Be sure to check "Add python.exe to PATH" and re-run setup.bat.
    echo.
    pause
    exit /b 1
)

for /f "usebackq delims=" %%v in (`"%PY_EXE%" -c "import sys; print('.'.join(map(str, sys.version_info[:3])))"`) do set "PY_VER=%%v"
echo  [OK] Using Python %PY_VER% (%PY_EXE%)

:: ------------------------------------------------------------------
:: 2. Ensure pip is installed and working
:: ------------------------------------------------------------------
"%PY_EXE%" -m pip --version >nul 2>nul
if errorlevel 1 (
    echo  [!] pip not found. Bootstrapping pip...
    "%PY_EXE%" -m ensurepip --upgrade
    if errorlevel 1 (
        echo  [Error] Failed to install pip. Check your Python installation.
        pause
        exit /b 1
    )
)

:: ------------------------------------------------------------------
:: 3. Check & auto-install missing Python libraries from requirements
:: ------------------------------------------------------------------
if exist "%~dp0requirements.txt" (
    echo  [*] Checking required Python libraries...
    "%PY_EXE%" -c "import importlib.metadata as m, re, sys; reqs=[l.split(';')[0].strip() for l in open('requirements.txt',encoding='utf-8') if l.strip() and not l.strip().startswith('#') and (';' not in l or sys.platform in l)]; names=[re.split(r'[<>=\[~ ]', r)[0].split('[')[0].strip() for r in reqs]; dists={x.metadata.get('Name','').lower().replace('_','-') for x in m.distributions()}; missing=[n for n in names if n.lower().replace('_','-') not in dists]; print('MISSING:' + ','.join(missing)) if missing else None; sys.exit(1 if missing else 0)" > "%TEMP%\pika_deps_check.txt" 2>nul
    if errorlevel 1 (
        echo  [!] Installing missing libraries from requirements.txt...
        type "%TEMP%\pika_deps_check.txt"
        echo.
        "%PY_EXE%" -m pip install --upgrade pip
        "%PY_EXE%" -m pip install -r "%~dp0requirements.txt"
        if errorlevel 1 (
            echo.
            echo  [Warning] Some optional packages failed to install.
            echo            Core dashboard packages may still work. Check output above.
            echo.
        ) else (
            echo  [OK] All required Python libraries are installed.
        )
    ) else (
        echo  [OK] All required Python libraries are already installed.
    )
    if exist "%TEMP%\pika_deps_check.txt" del /q "%TEMP%\pika_deps_check.txt" >nul 2>nul
)

:: ------------------------------------------------------------------
:: 4. Verify core server imports work before running wizard
:: ------------------------------------------------------------------
"%PY_EXE%" -c "import fastapi, uvicorn, httpx, psutil" >nul 2>nul
if errorlevel 1 (
    echo  [!] Core libraries missing after check — retrying install...
    "%PY_EXE%" -m pip install fastapi "uvicorn[standard]" httpx psutil tzdata
    if errorlevel 1 (
        echo  [Error] Could not install core libraries. Check internet connection.
        pause
        exit /b 1
    )
)

:: ------------------------------------------------------------------
:: 5. Run interactive configuration wizard (setup.py)
:: ------------------------------------------------------------------
"%PY_EXE%" "%~dp0setup.py"
set "SETUP_EXIT=%ERRORLEVEL%"

echo.
if not "%SETUP_EXIT%"=="0" (
    echo  Setup exited with code %SETUP_EXIT%.
    pause
    exit /b %SETUP_EXIT%
)

choice /C YN /N /M "  Start the dashboard server now? [Y/N]: "
if errorlevel 2 (
    echo.
    echo  Run start_dashboard.bat anytime to launch the dashboard.
    echo.
    pause
    exit /b 0
)

call "%~dp0start_dashboard.bat"
exit /b 0


:: ==================================================================
:: Subroutines
:: ==================================================================

:FIND_PYTHON
:: Try 'python' in PATH
for /f "usebackq delims=" %%p in (`where python 2^>nul`) do (
    if not defined PY_EXE (
        "%%p" -c "import sys; raise SystemExit(0 if sys.version_info >= (3,10) else 1)" >nul 2>nul
        if not errorlevel 1 set "PY_EXE=%%p"
    )
)
if defined PY_EXE goto :eof

:: Try 'py -3' launcher
where py >nul 2>nul
if not errorlevel 1 (
    for /f "usebackq delims=" %%p in (`py -3 -c "import sys; print(sys.executable) if sys.version_info >= (3,10) else sys.exit(1)" 2^>nul`) do (
        if not defined PY_EXE set "PY_EXE=%%p"
    )
)
if defined PY_EXE goto :eof

:: Check common Windows Python install folders
for /d %%d in ("%LOCALAPPDATA%\Programs\Python\Python3*" "C:\Program Files\Python3*" "C:\Python3*") do (
    if not defined PY_EXE if exist "%%d\python.exe" (
        "%%d\python.exe" -c "import sys; raise SystemExit(0 if sys.version_info >= (3,10) else 1)" >nul 2>nul
        if not errorlevel 1 set "PY_EXE=%%d\python.exe"
    )
)
goto :eof


:INSTALL_PYTHON
where winget >nul 2>nul
if not errorlevel 1 (
    echo  [*] Installing Python 3.12 via winget...
    winget install --id Python.Python.3.12 -e --source winget --accept-package-agreements --accept-source-agreements
    if not errorlevel 1 goto :eof
    echo  [!] winget install did not succeed; falling back to official installer...
)

set "PY_INSTALLER=%TEMP%\python-3.12.8-amd64.exe"
echo  [*] Downloading Python 3.12 installer from python.org...
powershell -NoProfile -ExecutionPolicy Bypass -Command "Invoke-WebRequest -Uri 'https://www.python.org/ftp/python/3.12.8/python-3.12.8-amd64.exe' -OutFile '%PY_INSTALLER%' -UseBasicParsing"
if errorlevel 1 (
    echo  [Error] Failed to download Python installer.
    goto :eof
)
echo  [*] Running silent Python installation ^(per-user, adding to PATH^)...
start /wait "" "%PY_INSTALLER%" /quiet InstallAllUsers=0 PrependPath=1 Include_pip=1 Include_launcher=1 Include_test=0
del /q "%PY_INSTALLER%" >nul 2>nul
goto :eof


:REFRESH_PATH
for /f "usebackq delims=" %%p in (`powershell -NoProfile -Command "[Environment]::GetEnvironmentVariable('Path','Machine') + ';' + [Environment]::GetEnvironmentVariable('Path','User')" 2^>nul`) do (
    set "PATH=%%p"
)
goto :eof
