@echo off
REM Builds warp_bench.exe (D3D11 WARP frame-rate probe) with the Visual Studio x64 toolchain.
setlocal
set "VSROOT=%ProgramFiles%\Microsoft Visual Studio\18\Community"
call "%VSROOT%\VC\Auxiliary\Build\vcvars64.bat" >nul 2>&1
if errorlevel 1 ( echo [build] vcvars64.bat failed & exit /b 1 )
cd /d "%~dp0"
cl /nologo /std:c++17 /EHsc /O2 /MT /DUNICODE /D_UNICODE warp_bench.cpp ^
   /Fe:warp_bench.exe /link d3d11.lib dxgi.lib d3dcompiler.lib user32.lib
if errorlevel 1 ( echo [build] FAILED & exit /b 1 )
del /q *.obj >nul 2>&1
echo [build] OK: %~dp0warp_bench.exe
for %%F in (warp_bench.exe) do echo [build] size: %%~zF bytes
endlocal
