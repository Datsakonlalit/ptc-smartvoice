@echo off
rem Builds PTC Voice after its page or Rust code was changed. Needs Rust (rustup.rs) and Visual Studio Build Tools (C++).
rem Close PTC Voice first.
cd /d "%~dp0..\desktop-rust\src-tauri"
cargo build --release --locked --features tauri/custom-protocol
if errorlevel 1 (
  echo BUILD FAILED. The old program still works. If it says access denied, close PTC Voice and try again.
  exit /b 1
)
copy /y "target\release\ptc_remote_control.exe" "..\..\dist\PTC Voice.exe"
if errorlevel 1 exit /b 1
echo DONE
