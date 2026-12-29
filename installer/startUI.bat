@echo off
rem Opens the window of MTSmartMinutes.
cd /d "%~dp0"
set PYTHONNOUSERSITE=1
set PYTHONPATH=
set PYTHONHOME=
if not exist "runtime\installed.ok" (
  echo The program is not installed yet. Please run install.bat first.
  pause
  exit /b 1
)
start "" "runtime\pythonw.exe" -m mtsmartminutes.ui.app
