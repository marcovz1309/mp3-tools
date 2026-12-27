@echo off
rem Builds a Windows program folder in dist\MP3 Tools (onedir = fast start).
rem   build_exe.bat        everything, including the Loudness page
rem   build_exe.bat lite   without numpy/soundfile (smaller, no Loudness page)
chcp 65001 >nul
cd /d "%~dp0"
rem Python 3.12 / 3.13 is preferred (3.14 ships Tk 9, not yet well tested with CustomTkinter)
set PY=python
py -3.12 -c "1" >nul 2>nul && set PY=py -3.12
if "%PY%"=="python" py -3.13 -c "1" >nul 2>nul && set PY=py -3.13
echo Using: %PY%
%PY% -m pip install --user --disable-pip-version-check -q pyinstaller customtkinter mutagen pillow requests
set EXCL=
if /i "%~1"=="lite" (
  set EXCL=--exclude-module numpy --exclude-module soundfile
) else (
  %PY% -m pip install --user --disable-pip-version-check -q numpy soundfile
)
%PY% app.py --icon mp3alati.ico
%PY% -m PyInstaller --noconfirm --clean --onedir --windowed --name "MP3 Tools" --icon mp3alati.ico --collect-all customtkinter %EXCL% app.py
if errorlevel 1 (echo Build failed. & pause & exit /b 1)
rem zip for a GitHub release, with the version in the name
for /f %%v in ('%PY% -c "import edition; print(edition.VERSION)"') do set VER=%%v
set ZIP=dist\MP3-Tools-%VER%-windows.zip
if exist "%ZIP%" del "%ZIP%"
powershell -NoProfile -Command "Compress-Archive -Path 'dist\MP3 Tools' -DestinationPath '%ZIP%'"
echo.
echo Done: dist\MP3 Tools\MP3 Tools.exe  (copy the whole folder)
echo Zip for GitHub: %ZIP%
pause

