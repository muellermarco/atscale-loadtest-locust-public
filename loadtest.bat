@echo off
rem loadtest launcher for Windows: runs scripts\loadtest.py with all arguments.
rem It uses Python 3.10 or newer from PATH (python or py -3). The run commands
rem install Locust into .venv the first time (see README "Install").
rem Usage: loadtest.bat <command> [options]     loadtest.bat --help
setlocal
set "ROOT=%~dp0"
set "PY="
python -c "import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>&1 && set "PY=python"
if not defined PY py -3 -c "import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>&1 && set "PY=py -3"
if not defined PY (
  echo Python 3.10 or newer is needed. Install it from https://www.python.org/downloads/ ^(tick "Add python.exe to PATH"^), then run this again.
  exit /b 1
)
%PY% "%ROOT%scripts\loadtest.py" %*
exit /b %errorlevel%
