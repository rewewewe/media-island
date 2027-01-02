@echo off
setlocal
cd /d "%~dp0"
if exist "MediaIsland.exe" (
  start "" "%~dp0MediaIsland.exe"
  exit /b 0
)
if exist "dist\MediaIsland.exe" (
  start "" "%~dp0dist\MediaIsland.exe"
  exit /b 0
)
if not exist ".venv\Scripts\python.exe" (
  py -3.12 -c "import sys" >nul 2>nul
  if errorlevel 1 (
    where.exe python.exe 2>nul | findstr.exe /i /v /l "\WindowsApps\python.exe" >nul
    if errorlevel 1 goto portable
    python -m venv .venv || goto failed
  ) else (
    py -3.12 -m venv .venv || goto failed
  )
)
".venv\Scripts\python.exe" -c "import PySide6.QtWidgets, winsdk.windows.media.control, pycaw.pycaw" >nul 2>nul
if errorlevel 1 (
  ".venv\Scripts\python.exe" -m pip install -r requirements.txt || goto failed
)
start "" ".venv\Scripts\pythonw.exe" "island.py"
exit /b 0
:failed
echo Could not prepare the development environment.
:portable
chcp 65001 >nul
echo Это исходный код для разработчиков. Для готовой программы Python не нужен.
echo Скачайте MediaIsland.exe и запустите его двойным щелчком.
echo https://github.com/rewewewe/media-island/releases/latest/download/MediaIsland.exe
choice /c YN /m "Скачать MediaIsland.exe с GitHub через браузер?"
if errorlevel 2 exit /b 1
if errorlevel 1 start "" "https://github.com/rewewewe/media-island/releases/latest/download/MediaIsland.exe"
exit /b 1
