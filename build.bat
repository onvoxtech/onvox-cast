@echo off
title Building OnVOX Cast
cd /d "%~dp0"

echo ==================================================
echo   OnVOX Cast - build EXE and installer
echo   OnVOX Technologies
echo ==================================================
echo.

echo [1/3] Installing packages and PyInstaller...
python -m pip install --upgrade pip
python -m pip install -r requirements.txt pyinstaller
if errorlevel 1 goto fail

echo.
echo [2/3] Building "OnVOX Cast.exe" (takes a few minutes)...
python -m PyInstaller --noconfirm --clean onvox_cast.spec
if errorlevel 1 goto fail
echo The program is ready in:  dist\OnVOX Cast\OnVOX Cast.exe
echo.

echo [3/3] Building the installer...
set "ISCC="
if exist "%ProgramFiles(x86)%\Inno Setup 6\ISCC.exe" set "ISCC=%ProgramFiles(x86)%\Inno Setup 6\ISCC.exe"
if exist "%ProgramFiles%\Inno Setup 6\ISCC.exe" set "ISCC=%ProgramFiles%\Inno Setup 6\ISCC.exe"
if exist "%LocalAppData%\Programs\Inno Setup 6\ISCC.exe" set "ISCC=%LocalAppData%\Programs\Inno Setup 6\ISCC.exe"
if not defined ISCC goto noinno

"%ISCC%" "installer\OnVOX_Cast.iss"
if errorlevel 1 goto fail
echo.
echo ==================================================
echo   DONE!  Your installer is:
echo   Output\OnVOX_Cast_Setup_1.4.0.exe
echo ==================================================
explorer Output
pause
exit /b 0

:noinno
echo.
echo Inno Setup 6 is not installed, so only the program folder was built.
echo To also make the Setup.exe installer:
echo   1. Install Inno Setup 6 (free) from  https://jrsoftware.org/isdl.php
echo      or run:  winget install --id JRSoftware.InnoSetup -e
echo   2. Run build.bat again.
echo.
echo You can already run:  dist\OnVOX Cast\OnVOX Cast.exe
pause
exit /b 0

:fail
echo.
echo *** Build failed - scroll up to see the error, or send it to Claude. ***
pause
exit /b 1
