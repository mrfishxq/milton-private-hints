@echo off
cd /d "%~dp0"
python -m pip install -r requirements.txt
python -m pip install pyinstaller

python -m PyInstaller --clean --onefile --windowed --name MiltonPrivateInstaller ^
  --icon assets\milton_private.ico ^
  --add-data "assets\milton_private.ico;assets" ^
  --hidden-import pystray._win32 ^
  --hidden-import PIL.Image ^
  --hidden-import PIL.IcoImagePlugin ^
  private_installer_user_app.py

python -m PyInstaller --clean --onefile --windowed --name MiltonPrivateAdmin ^
  --icon assets\milton_private.ico ^
  --add-data "assets\milton_private.ico;assets" ^
  private_installer_admin_app.py

echo.
echo Done.
echo User EXE:  dist\MiltonPrivateInstaller.exe
echo Admin EXE: dist\MiltonPrivateAdmin.exe
pause
