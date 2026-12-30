@echo off
rem Stop only the MAREA watchdog; MAREA keeps running.
setlocal
set "ROOT=%~dp0.."
cd /d "%ROOT%"
"%ROOT%\.venv-nautilus\Scripts\python.exe" -B "%ROOT%\scripts\keep_marea_alive.py" stop %*
endlocal
