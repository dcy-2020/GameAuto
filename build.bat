@echo off
setlocal
cd /d "%~dp0"
set "PYINSTALLER_CONFIG_DIR=%~dp0.pyinstaller-cache"
if not exist ".venv\Scripts\python.exe" (
    echo Run run.bat once to create the Python 3.11+ environment.
    pause
    exit /b 1
)
if exist ".venv\tcl\tcl8.6\init.tcl" set "TCL_LIBRARY=%~dp0.venv\tcl\tcl8.6"
if exist ".venv\tcl\tk8.6\tk.tcl" set "TK_LIBRARY=%~dp0.venv\tcl\tk8.6"
".venv\Scripts\python.exe" -m pip install -r requirements-build.txt
if errorlevel 1 goto :failed
".venv\Scripts\python.exe" -m unittest discover -s tests -v
if errorlevel 1 goto :failed
".venv\Scripts\python.exe" -m PyInstaller --noconfirm build.spec
if errorlevel 1 goto :failed
echo Build OK: dist\GameAutoDaily.exe
pause
exit /b 0
:failed
echo Build FAILED. Review the error above.
pause
exit /b 1
