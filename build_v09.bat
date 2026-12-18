@echo off
cd /d "%~dp0"
"C:\Users\olzld\AppData\Local\Programs\Python\Python313\python.exe" -m PyInstaller --onefile --windowed --clean --noconfirm --name HandsfriendHelper_v09 app_v09.py
pause
