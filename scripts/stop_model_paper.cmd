@echo off
rem Stop the MAREA model paper bot (simulated only); keeps simulated positions.
setlocal
set "ROOT=%~dp0.."
cd /d "%ROOT%"
"%ROOT%\.venv-nautilus\Scripts\python.exe" -B "%ROOT%\scripts\model_paper_supervisor.py" stop %*
endlocal
