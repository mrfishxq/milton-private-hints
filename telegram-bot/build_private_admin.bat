@echo off
cd /d "%~dp0"
python -m pip install -r requirements.txt
python -m pip install pyinstaller
python -m PyInstaller --clean --onefile --windowed --name MiltonPrivateAdmin ^
  --icon assets\milton_private.ico ^
  --add-data "assets\milton_private.ico;assets" ^
  private_installer_admin_app.py
echo.
echo Done. Admin EXE: dist\MiltonPrivateAdmin.exe
pause
