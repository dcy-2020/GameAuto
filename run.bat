@echo off
setlocal
cd /d "%~dp0"
set "GA_PY="
if exist ".venv\Scripts\python.exe" goto :runtime
py -3 --version >nul 2>&1 && set "GA_PY=py -3"
if not defined GA_PY python --version >nul 2>&1 && set "GA_PY=python"
if not defined GA_PY goto :missing
%GA_PY% -c "import sys; sys.exit(0 if sys.version_info >= (3,11) else 1)"
if errorlevel 1 goto :missing
if not exist ".venv\Scripts\python.exe" %GA_PY% -m venv .venv
if errorlevel 1 goto :failed
:runtime
if exist ".venv\tcl\tcl8.6\init.tcl" set "TCL_LIBRARY=%~dp0.venv\tcl\tcl8.6"
if exist ".venv\tcl\tk8.6\tk.tcl" set "TK_LIBRARY=%~dp0.venv\tcl\tk8.6"
".venv\Scripts\python.exe" -m pip install --disable-pip-version-check --cache-dir "%~dp0.pip-cache" -r requirements.txt
if errorlevel 1 goto :failed
".venv\Scripts\python.exe" main.py %*
if errorlevel 1 goto :failed
exit /b 0
:missing
echo Install Python 3.11 or newer and add it to PATH.
pause
exit /b 1
:failed
echo GameAuto could not start. Review the error above.
pause
exit /b 1
