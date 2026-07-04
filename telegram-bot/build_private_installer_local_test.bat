@echo off
cd /d "%~dp0"
python -m pip install pyinstaller
python -m PyInstaller --onefile --windowed --name MiltonPrivateInstallerLocalTest ^
  --add-data "bot_users.db;." ^
  --add-data "private_hints_files;private_hints_files" ^
  private_installer_app.py
echo.
echo Done. Local test EXE: dist\MiltonPrivateInstallerLocalTest.exe
echo Do not send this local-test build to users because it includes local data/files.
pause
