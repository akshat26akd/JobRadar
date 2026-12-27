@echo off
setlocal
cd /d "%~dp0"
title JobRadar

if not exist ".venv\Scripts\python.exe" (
  echo Creating Python virtual environment...
  python -m venv .venv || goto :error
)

rem Optional package index (e.g. company mirror). Delete pip.ini to use public PyPI.
if exist "pip.ini" copy /y "pip.ini" ".venv\pip.ini" >nul

fc /b "requirements.txt" ".venv\requirements.installed" >nul 2>&1
if errorlevel 1 (
  echo Installing dependencies - first run only, may take a few minutes...
  ".venv\Scripts\python.exe" -m pip install --disable-pip-version-check -r requirements.txt || goto :error
  copy /y "requirements.txt" ".venv\requirements.installed" >nul
)

".venv\Scripts\python.exe" run.py %*
goto :eof

:error
echo.
echo Setup failed. See the messages above.
if exist "pip.ini" echo If this computer is not on the company network, delete pip.ini and run this again.
pause
exit /b 1
