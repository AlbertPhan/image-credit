@echo off
rem Build a standalone dist\ImageCredit.exe (no Python needed to run it).
cd /d "%~dp0"

py -3 -m pip install --upgrade pyinstaller -r requirements.txt
if errorlevel 1 goto :fail

py -3 -m PyInstaller --noconfirm --clean --onefile --windowed --name ImageCredit ^
    --collect-binaries imageio_ffmpeg image_credit.py
if errorlevel 1 goto :fail

echo.
echo Built dist\ImageCredit.exe
echo Settings and downloads are stored next to the EXE.
pause
exit /b 0

:fail
echo.
echo Build failed. See the messages above.
pause
exit /b 1
