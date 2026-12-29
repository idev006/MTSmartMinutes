@echo off
rem Installs MTSmartMinutes in this folder. Safe to run again.
cd /d "%~dp0"
if not exist "installer\install.ps1" (
  echo Please extract the whole zip file first, then run install.bat again.
  pause
  exit /b 1
)
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "installer\install.ps1" %*
set RESULT=%ERRORLEVEL%
if not defined MTSM_NO_PAUSE pause
exit /b %RESULT%
