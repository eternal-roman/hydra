@echo off
title HYDRA Demo
cd /d "%~dp0"

REM Dashboard plus an offline demo agent: synthetic prices, simulated fills,
REM no exchange keys, no WSL, no kraken-cli, nothing saved. The safe first
REM run (M10, v2.35.2). Sign in with the local account.
for /f "usebackq delims=" %%L in (`python -m hydra_platform --export-cmd`) do set "%%L"

echo ========================================
echo  HYDRA - Offline Demo
echo ========================================
echo.
echo  Synthetic market data and simulated fills. No orders reach Kraken.
echo  Dashboard: http://localhost:3000
echo.

start "HYDRA Dashboard" cmd /c start_dashboard.bat
timeout /t 3 /nobreak >nul
python -u hydra_agent.py --demo
pause
