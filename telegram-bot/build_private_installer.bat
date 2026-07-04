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
echo.
echo Done. Client EXE: dist\MiltonPrivateInstaller.exe
echo.
echo IMPORTANT:
echo Before sending this EXE to users, set DEFAULT_INSTALLER_API_URL
echo in private_installer_app.py to your Oracle API URL.
pause
