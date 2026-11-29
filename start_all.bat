@echo off
title HYDRA Launcher
cd /d "%~dp0"

echo ========================================
echo  HYDRA - Starting All Services
echo ========================================
echo.
echo  Agent path = capital-preservation rails (not growth-alpha claim).
echo  Strategy per pair: evidence-gated, see run_strategy_gate.bat.
echo  Heartbeat P(up) research: set HYDRA_START_HEARTBEAT=1 to start it.
echo  S3 shadow: set HYDRA_S3_STRATEGY=1 (still no orders).
echo.
REM M10 (v2.36.0): this is the production watchdog, not a demo.
echo  LIVE: this starts the production agent, which places REAL limit orders
echo  on Kraken with the saved key. For a no-risk run use start_demo.bat.
echo  Starting in 10 seconds. Ctrl+C cancels; any key starts now.
timeout /t 10
echo.

:: Start dashboard in a new window
start "HYDRA Dashboard" cmd /c start_dashboard.bat

:: Small delay to let dashboard bind its port
timeout /t 3 /nobreak >nul

:: Agent watchdog. With HYDRA_START_HEARTBEAT=1, start_hydra.bat starts
:: heartbeat once before the restart loop (idempotent). Do not also launch
:: start_heartbeat.bat here -- a python -m fallback would not show
:: heartbeat.exe and would spawn a second pair of confirmer windows.
start "HYDRA Agent" cmd /c start_hydra.bat

echo All services launched. Close the windows to stop.
