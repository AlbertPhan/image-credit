@echo off
rem Build a standalone dist\ImageCredit.exe (no Python needed to run it).
cd /d "%~dp0"

rem PyInstaller's temporary files go outside OneDrive: OneDrive locks new folders while
rem syncing them, which makes the build fail with "Access is denied" when cleaning up.
set "WORK=%TEMP%\image-credit-build"

tasklist /FI "IMAGENAME eq ImageCredit.exe" 2>nul | find /I "ImageCredit.exe" >nul
if not errorlevel 1 (
    echo ImageCredit.exe is running. Close it first, then run this again.
    goto :fail
)

py -3 -m pip install --upgrade pyinstaller -r requirements.txt
if errorlevel 1 goto :fail

rem EXE icon from milky_small_icon_credit.png (small sizes use just the face).
if not exist "%WORK%" mkdir "%WORK%"
py -3 -c "import sys, image_credit; image_credit.save_icon(sys.argv[1])" "%WORK%\ImageCredit.ico"
if errorlevel 1 goto :fail

py -3 -m PyInstaller --noconfirm --clean --onefile --windowed --name ImageCredit ^
    --workpath "%WORK%\build" --specpath "%WORK%" --distpath "%~dp0dist" ^
    --icon "%WORK%\ImageCredit.ico" --add-data "%~dp0milky_small_icon_credit.png;." ^
    --collect-binaries imageio_ffmpeg --hidden-import find_sources "%~dp0image_credit.py"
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
