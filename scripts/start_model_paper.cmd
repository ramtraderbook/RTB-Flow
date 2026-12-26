@echo off
rem MAREA model paper bot (simulated only) - manual start, no Windows auto-start.
setlocal
set "ROOT=%~dp0.."
cd /d "%ROOT%"
"%ROOT%\.venv-nautilus\Scripts\python.exe" -B "%ROOT%\scripts\model_paper_supervisor.py" start %*
endlocal
