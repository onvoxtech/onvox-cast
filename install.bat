@echo off
cd /d "%~dp0"
echo Installing OnVOX Cast packages (needs internet, one time only)...
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
echo.
echo Done! Now double-click run.bat
pause
