@echo off
rem MAREA watchdog (starts MAREA again if it dies; no Windows auto-start).
setlocal
set "ROOT=%~dp0.."
cd /d "%ROOT%"
"%ROOT%\.venv-nautilus\Scripts\python.exe" -B "%ROOT%\scripts\keep_marea_alive.py" start %*
endlocal
