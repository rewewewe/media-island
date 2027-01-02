@echo off
setlocal
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  py -3.12 -m venv .venv || python -m venv .venv || goto failed
)
".venv\Scripts\python.exe" -m pip install -r requirements.txt pyinstaller==6.22.3 || goto failed
".venv\Scripts\python.exe" -c "from comtypes.client import GetModule; GetModule('UIAutomationCore.dll')" || goto failed
".venv\Scripts\python.exe" -m PyInstaller --clean --noconfirm --onefile --windowed --name MediaIsland --icon icon.ico --hidden-import winsdk._winrt --hidden-import comtypes.gen.UIAutomationClient --additional-hooks-dir hooks --noupx island.py || goto failed
".venv\Scripts\python.exe" package_windows.py || goto failed
exit /b 0
:failed
pause
exit /b 1
