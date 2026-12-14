@echo off
setlocal
cd /d "%~dp0"
if exist ".venv\Scripts\python.exe" (
  ".venv\Scripts\python.exe" CHECK_PROJECT.py
) else (
  where py >nul 2>nul
  if errorlevel 1 (
    echo Python 3 was not found. Install Python 3.10+ first.
    pause
    exit /b 1
  )
  py -3 CHECK_PROJECT.py
)
echo.
pause
