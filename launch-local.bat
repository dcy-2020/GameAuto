@echo off
setlocal
cd /d "%~dp0"
if not exist ".venv\Scripts\pythonw.exe" (
    echo Missing source runtime. Run run.bat to install it.
    exit /b 1
)
if exist ".venv\tcl\tcl8.6\init.tcl" set "TCL_LIBRARY=%~dp0.venv\tcl\tcl8.6"
if exist ".venv\tcl\tk8.6\tk.tcl" set "TK_LIBRARY=%~dp0.venv\tcl\tk8.6"
".venv\Scripts\pythonw.exe" main.py --config "%~dp0config.json"
