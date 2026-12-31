@echo off
setlocal
echo Reading local Codex usage...
python -B "%~dp0skills\daily-tokens\scripts\usage.py" --output "%~dp0daily-tokens.html" --open
if errorlevel 1 (
    echo Please check that Python 3.14 or later is available.
    pause
    exit /b 1
)
