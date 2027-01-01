@echo off
rem PSP2000 PC Streamer launcher for Windows.
rem Examples:
rem   Launch-PSPStreamer.bat
rem   Launch-PSPStreamer.bat --connect 192.168.0.50
rem   Launch-PSPStreamer.bat --listen
setlocal
cd /d "%~dp0"
set "PY=%~dp0.venv\Scripts\python.exe"
if not exist "%PY%" (
  echo Setting up local Python environment in .venv ^(first run only^)...
  powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0Setup-PSPStreamer.ps1"
  if errorlevel 1 (
    pause
    exit /b 1
  )
)
title PSP2000 PC Streamer
"%PY%" "%~dp0pc_streamer\main.py" --open %*
if errorlevel 1 (
  pause
  exit /b 1
)
