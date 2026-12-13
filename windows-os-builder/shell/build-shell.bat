@echo off
REM Builds PocketWinShell.exe with the installed Visual Studio x64 toolchain.
REM Static CRT (/MT) is required: the guest image ships no VC++ redistributable, and the shell must
REM start even on a freshly applied image with nothing else installed.
setlocal

set "VSROOT=%ProgramFiles%\Microsoft Visual Studio\18\Community"
if not exist "%VSROOT%\VC\Auxiliary\Build\vcvars64.bat" (
    echo [build] vcvars64.bat not found under "%VSROOT%"
    exit /b 1
)
call "%VSROOT%\VC\Auxiliary\Build\vcvars64.bat" >nul 2>&1
if errorlevel 1 (
    echo [build] vcvars64.bat failed
    exit /b 1
)

cd /d "%~dp0"

echo [build] compiling PocketWinShell.exe
REM /std:c++17 is required: the parser writes through std::string::data(), which is const-only
REM before C++17 and fails to compile against a default-standard toolchain.
cl /nologo /std:c++17 /EHsc /O2 /W3 /MT /DUNICODE /D_UNICODE ^
   PocketWinShell.cpp LaunchManifest.cpp ^
   /Fe:PocketWinShell.exe /link /SUBSYSTEM:CONSOLE advapi32.lib user32.lib
if errorlevel 1 (
    echo [build] FAILED
    exit /b 1
)

del /q *.obj >nul 2>&1
echo [build] OK: %~dp0PocketWinShell.exe
for %%F in (PocketWinShell.exe) do echo [build] size: %%~zF bytes
endlocal
