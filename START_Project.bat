@echo off
setlocal
cd /d "%~dp0"
title DataCo Global - BIDM Dashboard

echo ============================================================
echo   DataCo Global - Late Delivery Control Tower
echo ============================================================
echo.

where py >nul 2>nul
if %errorlevel%==0 (
    set "PYTHON=py -3"
) else (
    where python >nul 2>nul
    if errorlevel 1 (
        echo ERROR: Python 3 was not found.
        echo Install Python 3.10 or newer from https://www.python.org/downloads/
        echo During installation, enable "Add Python to PATH".
        pause
        exit /b 1
    )
    set "PYTHON=python"
)

if not exist ".venv\Scripts\python.exe" (
    echo [1/3] Creating a private Python environment...
    %PYTHON% -m venv .venv
    if errorlevel 1 goto :error
)

echo [2/3] Installing or updating project libraries...
".venv\Scripts\python.exe" -m pip install --upgrade pip
if errorlevel 1 goto :error
".venv\Scripts\python.exe" -m pip install -r requirements.txt
if errorlevel 1 goto :error

if not exist "warehouse_bidm.sqlite" (
    echo ERROR: warehouse_bidm.sqlite is missing from this folder.
    echo The supplied project ZIP should include this database.
    pause
    exit /b 1
)

echo [3/3] Starting the dashboard...
echo The browser should open automatically. Keep this window open while using it.
".venv\Scripts\python.exe" -m streamlit run app.py
if errorlevel 1 goto :error
exit /b 0

:error
echo.
echo Something went wrong. Read the error above, check your internet connection,
echo and confirm Python 3.10+ is installed.
pause
exit /b 1
