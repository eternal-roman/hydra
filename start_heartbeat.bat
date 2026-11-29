@echo off
title HYDRA Heartbeat
cd /d "%~dp0"

echo ========================================
echo  HYDRA - Heartbeat P(up) confirmer
echo ========================================
echo.
echo  Research / dashboard only. No order path.
echo  Writes heartbeat\data\heartbeat_status_BTC_USD.json
echo  and heartbeat_status_ETH_USD.json
echo  ZEC is flow-FAIL on the real-tape ledger; not started.
echo.

REM Idempotent: start_hydra.bat and start_all.bat both call this.
REM A leftover heartbeat.exe means the confirmer is already writing
REM status files -- do not spawn a second pair of windows.
tasklist /FI "IMAGENAME eq heartbeat.exe" 2>nul | findstr /I /C:"heartbeat.exe" >nul
if not errorlevel 1 (
  echo Heartbeat already running -- skip launch.
  goto :eof
)

REM Prefer the install in .venv over whatever python or heartbeat is on PATH.
set "HYDRA_PY=%~dp0.venv\Scripts\python.exe"
if not exist "%HYDRA_PY%" set "HYDRA_PY=python"
set "HB_EXE=%~dp0.venv\Scripts\heartbeat.exe"
if exist "%HB_EXE%" goto :hb_launch_exe
where heartbeat >nul 2>&1
if errorlevel 1 goto :hb_use_python
set "HB_EXE=heartbeat"
goto :hb_launch_exe
:hb_use_python
"%HYDRA_PY%" -c "import sys" >nul 2>&1
if errorlevel 1 echo ERROR: heartbeat CLI not on PATH and python not found.
if errorlevel 1 echo Install with: pip install -e heartbeat
if errorlevel 1 goto :eof
set "PYTHONPATH=%~dp0heartbeat\src;%PYTHONPATH%"
echo heartbeat.exe not on PATH -- using the installed python -m heartbeat.cli
if not exist "%~dp0heartbeat\data" mkdir "%~dp0heartbeat\data"
start "HYDRA Heartbeat BTC/USD" /D "%~dp0heartbeat" cmd /c ""%HYDRA_PY%" -m heartbeat.cli run --pair BTC/USD --tf 1h"
timeout /t 2 /nobreak >nul
start "HYDRA Heartbeat ETH/USD" /D "%~dp0heartbeat" cmd /c ""%HYDRA_PY%" -m heartbeat.cli run --pair ETH/USD --tf 1h"
goto :hb_done
:hb_launch_exe
echo Heartbeat: %HB_EXE%
if not exist "%~dp0heartbeat\data" mkdir "%~dp0heartbeat\data"
start "HYDRA Heartbeat BTC/USD" /D "%~dp0heartbeat" cmd /c ""%HB_EXE%" run --pair BTC/USD --tf 1h"
timeout /t 2 /nobreak >nul
start "HYDRA Heartbeat ETH/USD" /D "%~dp0heartbeat" cmd /c ""%HB_EXE%" run --pair ETH/USD --tf 1h"
:hb_done

echo Heartbeat windows launched. Close them to stop.
echo.
