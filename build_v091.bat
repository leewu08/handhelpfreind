@echo off
cd /d "%~dp0"
set "PYTHON=C:\Users\olzld\AppData\Local\Programs\Python\Python313\python.exe"
if not exist "%PYTHON%" (
  echo Python not found: %PYTHON%
  pause
  exit /b 1
)
"%PYTHON%" -m PyInstaller --onefile --windowed --clean --noconfirm --name HandsfriendHelper_v091 app_v091.py
pause
