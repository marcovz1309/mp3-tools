@echo off
chcp 65001 >nul
cd /d "%~dp0"
where python >nul 2>nul || (echo Python is not installed: https://www.python.org/downloads/  ^(tick "Add python.exe to PATH"^) & pause & exit /b)
python -c "import customtkinter, mutagen, PIL, requests" 2>nul || python -m pip install --user --disable-pip-version-check -q customtkinter mutagen pillow requests
python -c "import numpy, soundfile" 2>nul || python -m pip install --user --disable-pip-version-check -q numpy soundfile
start "" pythonw app.py

