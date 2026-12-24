@echo off
rem Starts the FabricLens lab and web interface. Close this window to stop it.
cd /d "%~dp0"
start "" /min cmd /c "timeout /t 8 >nul & start http://localhost:8080"
wsl.exe -d Ubuntu-24.04 -- bash scripts/serve.sh
pause
