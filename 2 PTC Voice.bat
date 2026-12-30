@echo off
rem Opens PTC Voice, the main program.
cd /d "%~dp0"
if not exist "dist\PTC Voice.exe" (
  echo dist\PTC Voice.exe is missing. Build it with tools\build_ptc_voice.bat
  pause
  exit /b 1
)
start "" "dist\PTC Voice.exe"
