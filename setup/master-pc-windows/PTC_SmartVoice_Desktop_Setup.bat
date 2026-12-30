@echo off
setlocal
title PTC SmartVoice Auto-PA - Desktop Setup
set "ROOT_DIR=%~dp0..\.."
cd /d "%ROOT_DIR%"
where python >nul 2>&1
if errorlevel 1 (
    echo [ERROR] Python not found. Please install Python 3.10+ and try again.
    pause
    exit /b 1
)
python -c "import paramiko" >nul 2>&1
if errorlevel 1 (
    echo [INFO] Installing paramiko for SSH Auto-Setup...
    python -m pip install -q paramiko
)
where pythonw >nul 2>&1
if not errorlevel 1 (
    start "" pythonw "%ROOT_DIR%\tools\master_desktop_gui.py"
) else (
    python "%ROOT_DIR%\tools\master_desktop_gui.py"
)
endlocal
