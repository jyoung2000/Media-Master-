@echo off
rem mediaMaster: build, test and install on Docker Desktop. Double-click to run.
rem Writes install\logs\docker-test.log. Options: -SkipLive  -NoInstall  -KeepTestData
cd /d "%~dp0"
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0docker-test.ps1" %*
echo.
echo Finished. The full log is in %~dp0logs\docker-test.log
pause
