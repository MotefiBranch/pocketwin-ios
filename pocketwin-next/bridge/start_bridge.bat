@echo off
setlocal
cd /d "%~dp0"
if not exist "bridge.json" (
    echo [PocketWin Next] bridge.json was not found.
    echo Copy bridge.example.json to bridge.json and set libraryRoots to your game folders.
    pause
    exit /b 1
)
python run_bridge.py serve --config bridge.json
if errorlevel 1 pause
