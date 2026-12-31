@echo off
setlocal EnableExtensions DisableDelayedExpansion
pushd "%~dp0" || exit /b 1
set "status=1"
set "version="
set "found="
set "PYLAUNCHER_ALLOW_INSTALL="
set "PYLAUNCHER_ALWAYS_INSTALL="
set "PYTHON_MANAGER_AUTOMATIC_INSTALL=false"
if not exist "token_window.pyw" (
    echo Keep start.cmd and token_window.pyw together with the other program files.
    goto finish
)

rem Prefer a project environment, then an activated environment.
set "runner=.venv\Scripts\python.exe"
if exist "%runner%" goto selected
set "runner=%VIRTUAL_ENV%\Scripts\python.exe"
if defined VIRTUAL_ENV if exist "%runner%" goto selected
set "runner=%CONDA_PREFIX%\python.exe"
if defined CONDA_PREFIX if exist "%runner%" goto selected

for %%P in (python.exe) do set "runner=%%~$PATH:P"
if defined runner (
    call :launch
    if not errorlevel 1 goto success
)

rem Only try the Windows launcher if a Python 3 runtime is already registered.
for %%P in (py.exe) do set "runner=%%~$PATH:P"
if not defined runner goto failed
"%runner%" -0p 2>nul | "%SystemRoot%\System32\findstr.exe" /r /c:"3\.[0-9]" >nul
if errorlevel 1 goto failed
set "version=-3"

:selected
call :launch
if not errorlevel 1 goto success
:failed
if not defined found echo A Windows Python 3.10+ installation with pythonw.exe is required. Check your .venv, python or py.
goto finish

:success
set "status=0"
:finish
if "%status%"=="1" if /i not "%~1"=="--quiet" pause
popd
exit /b %status%

:launch
"%runner%" %version% -E -B -c "import sys; sys.exit(sys.version_info < (3, 10))" >nul 2>&1
if errorlevel 1 exit /b 1
set "found=1"
rem Make Conda DLLs visible only to this process and its GUI child.
set "code=import os, subprocess, sys; sys.tracebacklimit=0; from pathlib import Path; home=Path(sys.executable).parent;"
set "code=%code% os.environ['PATH']=os.pathsep.join([str(home),str(home/'Library'/'bin'),os.environ.get('PATH','')]);"
set "code=%code% from PySide6 import QtCore, QtWidgets, QtNetwork;"
set "code=%code% __import__('zstandard' if sys.version_info < (3,14) else 'compression.zstd');"
set "code=%code% subprocess.Popen([home/'pythonw.exe','-E','-B','token_window.pyw']);"
"%runner%" %version% -E -B -c "%code%"
if not errorlevel 1 exit /b 0
echo Unable to start. Check pythonw.exe and the program files.
echo To install dependencies, open Command Prompt in this folder and run:
echo   "%runner%" %version% -m pip install -r requirements.txt
exit /b 1
