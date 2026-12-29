@echo off
setlocal
cd /d "%~dp0"

rem Python 3.8 is the last version supporting Windows 7; 3.9+ depends on
rem api-ms-win-core-path-l1-1-0.dll, which is unavailable on Windows 7.
rem Prefer bundled .tools\python38, otherwise fall back to the py launcher.

set "PY38=%~dp0.tools\python38\python.exe"
set "PY38_VER="
if exist "%PY38%" goto HAVE_PY38

where py >nul 2>&1
if errorlevel 1 goto NO_PY38
py -3.8 -c "import sys; assert sys.version_info[:2] == (3, 8)" >nul 2>&1
if errorlevel 1 goto NO_PY38
set "PY38=py"
set "PY38_VER=3.8"

:HAVE_PY38
"%PY38%" %PY38_VER% -m pip install --disable-pip-version-check -r requirements.txt
if errorlevel 1 goto FAIL

rem Always rebuild the icon from dist\icon.ico before packaging
python prepare_icon.py
if errorlevel 1 goto FAIL

"%PY38%" %PY38_VER% -m PyInstaller ^
  --noconfirm ^
  --clean ^
  --distpath dist ^
  -F ^
  --noupx ^
  -w ^
  --name=Drop_Win7 ^
  --icon=icon.ico ^
  --add-data "icon.ico;." ^
  --add-data "assets/icons;assets/icons" ^
  --collect-data customtkinter ^
  --collect-data tkinterdnd2 ^
  --collect-binaries tkinterdnd2 ^
  --hidden-import tkinterdnd2 ^
  --hidden-import keyboard ^
  --hidden-import pystray ^
  --hidden-import pystray._win32 ^
  --hidden-import docx ^
  --hidden-import openpyxl ^
  --hidden-import xlrd ^
  --hidden-import pptx ^
  --hidden-import PyPDF2 ^
  --hidden-import PIL.ImageTk ^
  --collect-data PIL ^
  main.py
if errorlevel 1 goto FAIL

rem icon.ico is bundled via --add-data

echo Build done: dist\Drop_Win7.exe
goto END

:NO_PY38
echo Python 3.8 not found. Windows 7 builds require Python 3.8.

:FAIL
echo Build failed.

:END
endlocal
