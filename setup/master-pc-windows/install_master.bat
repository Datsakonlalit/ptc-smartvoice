@echo off
setlocal
cd /d "%~dp0..\.."
powershell -NoProfile -ExecutionPolicy Bypass -File "%CD%\scripts\setup_master.ps1" -RegisterAutoStart
pause
