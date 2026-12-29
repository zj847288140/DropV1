@echo off
setlocal
cd /d "%~dp0"

python -m pip install -r requirements.txt
if errorlevel 1 goto :fail

rem Always rebuild the icon from dist\icon.ico before packaging
python prepare_icon.py
if errorlevel 1 goto :fail

python -m PyInstaller ^
  --noconfirm ^
  --clean ^
  --distpath dist ^
  -F ^
  --noupx ^
  -w ^
  --name=Drop ^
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

if errorlevel 1 goto :fail
rem icon.ico is bundled via --add-data
echo.
echo Build done: dist\Drop.exe
exit /b 0

:fail
echo.
echo Build failed. Check the log above.
exit /b 1
