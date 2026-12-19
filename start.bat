@echo off
setlocal EnableExtensions
title OpenCode IP Rotator

REM Always work from the folder where this file lives (shortcuts safe).
cd /d "%~dp0"

REM Optional first argument carries chosen mode across UAC elevation.
if not "%~1"=="" set "EGRESS_MODE=%~1"

REM ---- Configuration -------------------------------------------------------
if not defined PORT set "PORT=8000"
set "HEALTH_URL=http://127.0.0.1:%PORT%/health"
set "DASHBOARD_URL=http://127.0.0.1:%PORT%/dashboard"
set "SELF=%~f0"

REM Optional switches for advanced users:
REM   set EGRESS_MODE=auto|no-warp|direct - pick outbound mode without prompt
REM   set WARP_ENABLED=0                  - shortcut for EGRESS_MODE=no-warp
REM   set ROTATOR_SKIP_ELEVATE=1          - do not request Administrator rights
REM   set ROTATOR_NO_BROWSER=1            - do not auto-open the dashboard browser

REM Friendly Unicode output for logs (country flags etc.)
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"
chcp 65001 >nul 2>&1

echo ============================================================
echo   OpenCode IP Rotator - Launcher
echo ============================================================
echo.

REM ---- 1. Already running? Just open the dashboard -------------------------
powershell -NoProfile -Command "try { $r = Invoke-RestMethod -Uri '%HEALTH_URL%' -TimeoutSec 2; if ($r.status -eq 'healthy') { exit 0 } else { exit 1 } } catch { exit 1 }" >nul 2>&1
if not errorlevel 1 (
    echo [INFO] Server sudah berjalan di http://127.0.0.1:%PORT%
    echo [INFO] Membuka dashboard...
    if not defined ROTATOR_NO_BROWSER start "" "%DASHBOARD_URL%"
    exit /b 0
)

REM ---- 2. Locate Python 3 -------------------------------------------------
set "PY_LAUNCHER="
py -3 --version >nul 2>&1
if not errorlevel 1 set "PY_LAUNCHER=py -3"
if not defined PY_LAUNCHER (
    python --version >nul 2>&1
    if not errorlevel 1 set "PY_LAUNCHER=python"
)
if not defined PY_LAUNCHER (
    echo [ERROR] Python 3 tidak ditemukan.
    echo         Install Python 3.10+ dari https://www.python.org/downloads/
    echo         dan centang "Add python.exe to PATH", lalu jalankan lagi file ini.
    echo.
    pause
    exit /b 1
)

REM ---- 3. Create the virtual environment on first run --------------------
if not exist ".venv\Scripts\python.exe" (
    echo [Setup] Membuat virtual environment ^(.venv^)...
    %PY_LAUNCHER% -m venv ".venv"
    if errorlevel 1 (
        echo [ERROR] Gagal membuat virtual environment.
        echo.
        pause
        exit /b 1
    )
)
set "VENV_PY=.venv\Scripts\python.exe"

REM ---- 4. Install dependencies only when requirements.txt changed --------
set "REQ_COPY=.venv\requirements.installed.txt"
set "NEED_INSTALL=0"
fc /b "requirements.txt" "%REQ_COPY%" >nul 2>&1
if errorlevel 1 set "NEED_INSTALL=1"

if "%NEED_INSTALL%"=="1" (
    echo [Setup] Memasang dependensi ^(hanya saat pertama kali / requirements berubah^)...
    "%VENV_PY%" -m pip install -r "requirements.txt" --disable-pip-version-check
    if errorlevel 1 (
        echo.
        echo [ERROR] Gagal memasang dependensi. Periksa koneksi internet lalu coba lagi.
        echo.
        pause
        exit /b 1
    )
    copy /y "requirements.txt" "%REQ_COPY%" >nul
    echo [Setup] Dependensi siap.
    echo.
)

REM ---- 5. Make sure the port is free --------------------------------------
powershell -NoProfile -Command "try { $c = New-Object Net.Sockets.TcpClient; $c.Connect('127.0.0.1', %PORT%); $c.Close(); exit 0 } catch { exit 1 }" >nul 2>&1
if not errorlevel 1 (
    echo [ERROR] Port %PORT% sudah dipakai aplikasi lain.
    echo         Tutup aplikasi tersebut, atau pakai port lain:
    echo         set PORT=8080 ^&^& start.bat
    echo.
    pause
    exit /b 1
)

REM ---- 6. Choose egress mode (with or without WARP) -----------------------
if not defined EGRESS_MODE if defined WARP_ENABLED (
    if /i "%WARP_ENABLED%"=="0" set "EGRESS_MODE=no-warp"
    if /i "%WARP_ENABLED%"=="false" set "EGRESS_MODE=no-warp"
    if /i "%WARP_ENABLED%"=="no" set "EGRESS_MODE=no-warp"
    if /i "%WARP_ENABLED%"=="off" set "EGRESS_MODE=no-warp"
)
if not defined EGRESS_MODE if not defined ROTATOR_SKIP_ELEVATE (
    echo Pilih mode koneksi keluar:
    echo   [1] Auto ^(Proxy pool -^> WARP -^> Langsung^) [default]
    echo   [2] Tanpa WARP ^(Proxy pool -^> Langsung, tanpa Admin^)
    echo   [3] Direct ^(IP ISP saja, tanpa Admin^)
    echo.
    set "MODE_CHOICE=1"
    set /p MODE_CHOICE="Pilihan [1-3, Enter=1]: "
    if "%MODE_CHOICE%"=="2" (
        set "EGRESS_MODE=no-warp"
    ) else if "%MODE_CHOICE%"=="3" (
        set "EGRESS_MODE=direct"
    ) else (
        set "EGRESS_MODE=auto"
    )
    echo.
)
if not defined EGRESS_MODE set "EGRESS_MODE=auto"

echo [INFO] Mode koneksi: %EGRESS_MODE%
echo.

if /i "%EGRESS_MODE%"=="no-warp" goto :start_server
if /i "%EGRESS_MODE%"=="direct" goto :start_server

REM ---- 7. Warn when Cloudflare WARP is not installed ----------------------
where warp-cli >nul 2>&1
if errorlevel 1 if not exist "%ProgramFiles%\Cloudflare\Cloudflare WARP\warp-cli.exe" (
    echo [WARN] Cloudflare WARP tidak ditemukan - rotasi IP via WARP tidak tersedia.
    echo        Install WARP atau isi data\proxies.txt untuk rotasi via proxy.
    echo.
)

REM ---- 8. Run as Administrator (WARP CLI needs it on Windows) -------------
if defined ROTATOR_SKIP_ELEVATE goto :start_server
net session >nul 2>&1
if not errorlevel 1 goto :start_server

echo [Setup] Meminta hak Administrator untuk rotasi WARP...
REM Do not open the browser here: the elevated copy calls
REM :open_browser_when_ready itself, and if elevation is denied this copy
REM reaches :start_server below. Opening it here too caused two tabs.
powershell -NoProfile -Command "try { Start-Process -FilePath $env:SELF -ArgumentList $env:EGRESS_MODE -Verb RunAs -ErrorAction Stop; exit 0 } catch { exit 1 }" >nul 2>&1
if not errorlevel 1 exit /b 0
echo [WARN] Hak Administrator ditolak. Lanjut tanpa admin; rotasi WARP mungkin gagal.
echo.

:start_server
call :open_browser_when_ready

echo [INFO] Menjalankan server di http://127.0.0.1:%PORT%
echo [INFO] Dashboard: %DASHBOARD_URL%
echo [INFO] Tekan Ctrl+C untuk menghentikan server.
echo.

"%VENV_PY%" main.py
set "EXIT_CODE=%ERRORLEVEL%"

echo.
if not "%EXIT_CODE%"=="0" (
    echo [ERROR] Server berhenti dengan kode keluar %EXIT_CODE%.
    pause
) else (
    echo [INFO] Server dihentikan.
)
endlocal & exit /b %EXIT_CODE%

:open_browser_when_ready
if defined ROTATOR_NO_BROWSER exit /b 0
start "" powershell -NoProfile -WindowStyle Hidden -Command "for ($i = 0; $i -lt 90; $i++) { try { $r = Invoke-RestMethod -Uri '%HEALTH_URL%' -TimeoutSec 2; if ($r.status -eq 'healthy') { Start-Process '%DASHBOARD_URL%'; break } } catch {}; Start-Sleep -Seconds 1 }" >nul 2>&1
exit /b 0
