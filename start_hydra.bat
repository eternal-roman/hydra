@echo off
title HYDRA Trading Agent
cd /d "%~dp0"

REM The install lives in .venv. python on PATH is not this checkout.
set "HYDRA_PY=%~dp0.venv\Scripts\python.exe"
if not exist "%HYDRA_PY%" set "HYDRA_PY=python"
REM Point HYDRA_ENV_PATH, HYDRA_AUTH_DB_PATH and HYDRA_AUTH_STATE_PATH at
REM the active files. An existing repo copy wins. Paths only, never values.
set "HYDRA_EXPORT=%TEMP%\hydra_platform_export_%RANDOM%.cmd"
"%HYDRA_PY%" -m hydra_platform --export-cmd > "%HYDRA_EXPORT%"
for /f "usebackq delims=" %%L in ("%HYDRA_EXPORT%") do set "%%L"
del /q "%HYDRA_EXPORT%" >nul 2>&1

echo ========================================
echo  HYDRA - Auto-Restart Launcher
echo ========================================
echo  Python: %HYDRA_PY%
echo.

REM Pairs: 'auto' seeds the three v2.29 cores BTC/USD, ETH/USD, ZEC/USD and
REM adds one satellite per additional held asset, so held SOL is worked as a
REM normal tradable satellite. This launcher used to hardcode the legacy
REM SOL/USD,SOL/BTC,BTC/USD triangle, which an explicit --pairs kept alive
REM long after v2.29 retired it as the default - 90d real tape found no SOL
REM edge, AUC 0.56 FAIL, and the SOL/BTC bridge only ever drains exit_only.
REM Production was therefore trading a rejected pair set with no ETH or ZEC.
REM --mode competition --resume are load-bearing: do not remove them.
REM The heartbeat P(up) research process is opt-in: set
REM HYDRA_START_HEARTBEAT=1 to start it once here, before the watchdog loop.
REM It has no order path, and its committed AUCs predate the 2026-10 label
REM leak fix, so it informs nothing a trade depends on until re-run.
REM start_heartbeat.bat is idempotent if heartbeat.exe is already up.
if "%HYDRA_START_HEARTBEAT%"=="1" call "%~dp0start_heartbeat.bat"
:loop
REM M13 (v2.36.0): a busy :8765 at restart used to end this watchdog for
REM good. Wait and name the PID instead; the agent starts once it is free.
set "HYDRA_PORT_PID="
for /f "tokens=5" %%P in ('netstat -ano ^| findstr /R /C:":8765 .*LISTENING"') do set "HYDRA_PORT_PID=%%P"
if defined HYDRA_PORT_PID (
  echo [%date% %time%] Port 8765 is in use by PID %HYDRA_PORT_PID%. Checking again in 30 seconds.
  echo   If that is a leftover agent, stop it: taskkill /PID %HYDRA_PORT_PID%
  echo   Press Ctrl+C to quit this launcher.
  timeout /t 30 /nobreak >nul
  goto loop
)
echo [%date% %time%] Starting HYDRA agent...
"%HYDRA_PY%" -u hydra_agent.py --pairs auto --mode competition --resume
echo.
echo [%date% %time%] HYDRA exited (code %errorlevel%). Restarting in 10 seconds...
echo Press Ctrl+C to stop.
timeout /t 10 /nobreak >nul
goto loop
