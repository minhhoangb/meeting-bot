@echo off
setlocal
pushd "%~dp0worker" || exit /b 1
if exist "%~dp0.venv\Scripts\python.exe" (
    "%~dp0.venv\Scripts\python.exe" -m worker.personal.desktop
) else (
    py -3 -m worker.personal.desktop
)
if errorlevel 1 (
    echo.
    echo Could not open the application. See the setup instructions in README.md.
    pause
)
popd
endlocal
