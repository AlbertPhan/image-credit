@echo off
cd /d "%~dp0"

where py >nul 2>&1
if not errorlevel 1 (
    py -3 "%~dp0image_credit.py" %*
) else (
    where python >nul 2>&1
    if errorlevel 1 (
        echo Python was not found. Install Python 3 and try again.
        pause
        exit /b 1
    )
    python "%~dp0image_credit.py" %*
)

if errorlevel 1 (
    echo.
    echo Image Credit exited with an error. See the message above.
    pause
)
