@echo off
setlocal
if exist "%~dp0.venv\Scripts\python.exe" (
    "%~dp0.venv\Scripts\python.exe" "%~dp0livery_app.py"
) else (
    where py >nul 2>nul
    if errorlevel 1 (
        python "%~dp0livery_app.py"
    ) else (
        py -3 "%~dp0livery_app.py"
    )
)
if errorlevel 1 pause
