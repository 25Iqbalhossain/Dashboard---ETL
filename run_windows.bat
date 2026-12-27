@echo off
cd /d "%~dp0"
if not exist .venv\Scripts\python.exe py -m venv .venv
.venv\Scripts\python.exe -m pip install -q -r requirements.txt
if errorlevel 1 (
  echo Dependency installation failed. Check your internet connection and requirements.txt.
  pause
  exit /b 1
)
if not exist .env (
  copy .env.example .env
  echo Fill in your password and host in .env, save it, then run this file again.
  notepad .env
  pause
  exit /b
)
.venv\Scripts\python.exe -m uvicorn backend.main:app --host 127.0.0.1 --port 8501
if errorlevel 1 (
  echo The frontend server could not start. Confirm all dependencies installed successfully.
)
pause
