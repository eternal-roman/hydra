@echo off
title HYDRA Demo
cd /d "%~dp0"

REM Dashboard plus an offline demo agent: synthetic prices, simulated fills,
REM no exchange keys, no WSL, no kraken-cli, nothing saved. The safe first
REM run (M10, v2.36.0). Sign in with the local account.
REM The install lives in .venv. python on PATH is not this checkout.
set "HYDRA_PY=%~dp0.venv\Scripts\python.exe"
if not exist "%HYDRA_PY%" set "HYDRA_PY=python"
set "HYDRA_EXPORT=%TEMP%\hydra_platform_export_%RANDOM%.cmd"
"%HYDRA_PY%" -m hydra_platform --export-cmd > "%HYDRA_EXPORT%"
for /f "usebackq delims=" %%L in ("%HYDRA_EXPORT%") do set "%%L"
del /q "%HYDRA_EXPORT%" >nul 2>&1

echo ========================================
echo  HYDRA - Offline Demo
echo ========================================
echo.
echo  Synthetic market data and simulated fills. No orders reach Kraken.
echo  Dashboard: http://localhost:3000
echo  Python: %HYDRA_PY%
echo.

start "HYDRA Dashboard" cmd /c start_dashboard.bat
timeout /t 3 /nobreak >nul
"%HYDRA_PY%" -u hydra_agent.py --demo
pause
