@echo off
setlocal
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  py -3.12 -m venv .venv || python -m venv .venv || goto failed
)
".venv\Scripts\python.exe" -c "import PySide6.QtWidgets, winsdk.windows.media.control, pycaw.pycaw" >nul 2>nul
if errorlevel 1 (
  ".venv\Scripts\python.exe" -m pip install -r requirements.txt || goto failed
)
start "" ".venv\Scripts\pythonw.exe" "island.py"
exit /b 0
:failed
echo Please install 64-bit Python 3.12 or launch MediaIsland.exe.
pause
exit /b 1
