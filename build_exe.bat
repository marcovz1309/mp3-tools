@echo off
rem Builds a Windows program folder in dist\MP3 Tools (onedir = fast start).
rem   build_exe.bat        everything, including the Loudness page
rem   build_exe.bat lite   without numpy/soundfile (smaller, no Loudness page)
chcp 65001 >nul
cd /d "%~dp0"
python -m pip install --user --disable-pip-version-check -q pyinstaller customtkinter mutagen pillow requests
set EXCL=
if /i "%~1"=="lite" (
  set EXCL=--exclude-module numpy --exclude-module soundfile
) else (
  python -m pip install --user --disable-pip-version-check -q numpy soundfile
)
python app.py --icon mp3alati.ico --collect-all customtkinter %EXCL% app.py
python -m PyInstaller --noconfirm --clean --onedir --windowed --name "MP3 Tools" --icon mp3alati.ico --collect-all customtkinter %EXCL% app.py
echo.
echo Done: dist\MP3 Tools\MP3 Tools.exe  (copy the whole folder)
pause
