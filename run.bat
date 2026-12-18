@echo off
cd /d "%~dp0"
py -3.13 -c "import playwright" >nul 2>&1
if errorlevel 1 (
    py -3.13 -m pip install -r requirements.txt
    if errorlevel 1 goto fail
)
py -3.13 app.py
if errorlevel 1 goto fail
exit /b 0
:fail
echo Run failed. Check Python 3.13 and the messages above.
pause
exit /b 1
