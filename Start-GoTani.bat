@echo off
setlocal
cd /d "%~dp0"
title GoTani

rem Portable Windows zip: its own Python sits in the python folder.
if exist "python\python.exe" goto portable

set "PY="
py -3 -c "import sys; sys.exit(sys.version_info[:2] < (3, 12))" >nul 2>&1 && set "PY=py -3"
if not defined PY python -c "import sys; sys.exit(sys.version_info[:2] < (3, 12))" >nul 2>&1 && set "PY=python"
if not defined PY goto nopython
%PY% start.py %*
goto end

:portable
"python\python.exe" start.py %*
goto end

:nopython
echo.
echo   Python 3.12 atau lebih baru tidak ditemukan.  /  Python 3.12 or newer was not found.
echo   Unduh / Download: https://www.python.org/downloads/
echo   Centang "Add python.exe to PATH" saat instalasi.  /  Tick "Add python.exe to PATH" during install.

:end
echo.
pause
