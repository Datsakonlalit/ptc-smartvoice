@echo off
setlocal
cd /d "%~dp0..\.."
title PTC SmartVoice Auto-PA v3 Master Server
:loop
python -m uvicorn app.api.main:app --host 0.0.0.0 --port 8000
timeout /t 5 /nobreak >nul
goto loop
