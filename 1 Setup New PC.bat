@echo off
rem Prepares a new computer: installs what is missing, then says what works.
chcp 65001 >nul
cd /d "%~dp0"
set PYTHONUTF8=1
python --version >nul 2>&1
if errorlevel 1 (
  echo Python was not found. Install Python 3.11 or newer from python.org and tick "Add to PATH", then open this file again.
  pause
  exit /b 1
)
python tools\new_computer.py
pause
