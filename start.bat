@echo off
rem Joget Agent for Windows. Double-click this file.
cd /d "%~dp0"

where py >nul 2>nul && (set PYTHON=py -3) || (set PYTHON=python)
%PYTHON% -c "import sys; sys.exit(sys.version_info < (3, 10))" || (
  echo Python 3.10 or newer is needed: https://www.python.org/downloads/
  pause & exit /b 1)

if not exist .venv\Scripts\python.exe (
  echo Setting up for the first time...
  %PYTHON% -m venv .venv || (echo Could not create .venv. & pause & exit /b 1)
)

fc /b requirements.txt .venv\installed.txt >nul 2>nul
if errorlevel 1 (
  echo Installing...
  .venv\Scripts\python -m pip install --quiet -r requirements.txt || (echo Install failed. & pause & exit /b 1)
  copy /y requirements.txt .venv\installed.txt >nul
)

.venv\Scripts\python -c "import os,sys,getpass; from dotenv import dotenv_values as v; have=os.environ.get('ANTHROPIC_API_KEY') or v('.env').get('ANTHROPIC_API_KEY'); key='' if have else getpass.getpass('Paste your Claude API key (hidden) and press Enter: ').strip(); key and open('.env','a').write('\nANTHROPIC_API_KEY='+key+'\n'); sys.exit(0 if have or key else 1)"
if errorlevel 1 (echo No key entered. & pause & exit /b 1)

echo Joget Agent is at http://127.0.0.1:8000 . Connect your VPN if the project needs it.
echo Keep this window open. Press Ctrl+C to stop.
start "" /b cmd /c "timeout /t 3 >nul & start http://127.0.0.1:8000"
.venv\Scripts\python web.py || pause
