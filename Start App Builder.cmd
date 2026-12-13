@echo off
setlocal
if not exist "%~dp0.venv\Scripts\capstone-web.exe" (
    echo Multi-Agent App Builder needs a one-time installation.
    echo Open PowerShell in the folder containing this launcher and run:
    echo   py -3.13 -m venv .venv
    echo   .\.venv\Scripts\python.exe -m pip install -e .
    pause
    exit /b 1
)
"%~dp0.venv\Scripts\capstone-web.exe" --guided %*
set "launch_code=%errorlevel%"
if not "%launch_code%"=="0" if not "%launch_code%"=="130" pause
exit /b %launch_code%
