@echo off
setlocal
cd /d "%~dp0"
if not exist .venv (
  echo Creating Python environment...
  py -3 -m venv .venv || goto :err
  call .venv\Scripts\activate.bat
  python -m pip install --upgrade pip
  pip install -r requirements.txt || goto :err
) else (
  call .venv\Scripts\activate.bat
)
set PORT=8765
start "" chrome "http://127.0.0.1:%PORT%"
echo Starting on http://127.0.0.1:%PORT%  (Ctrl+C to stop).
python app.py
goto :eof
:err
echo Setup failed. Install Python 3.10+ from python.org (tick "Add to PATH") and try again.
pause
