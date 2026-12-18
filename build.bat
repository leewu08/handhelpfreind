@echo off
cd /d "%~dp0"
py -3.13 -m pip install -r requirements.txt
if errorlevel 1 goto fail
py -3.13 -m PyInstaller --onefile --windowed --clean --noconfirm --name HandsfriendHelper_v0.9.4 app.py
if errorlevel 1 goto fail
echo Built: dist\HandsfriendHelper_v0.9.4.exe
pause
exit /b 0
:fail
echo Build failed. Check Python 3.13 and the messages above.
pause
exit /b 1
