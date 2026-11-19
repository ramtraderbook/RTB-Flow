@echo off
setlocal EnableExtensions DisableDelayedExpansion
for %%I in ("%~dp0..") do set "ROOT=%%~fI"
pushd "%ROOT%" || exit /b 1
if not exist "%ROOT%\.venv-nautilus\Scripts\python.exe" (
    echo Error: no se encuentra Python en .venv-nautilus. 1>&2
    popd
    exit /b 1
)
if not defined RTB_DB_PATH set "RTB_DB_PATH=%ROOT%\rtbflow.db"
echo Base de datos: "%RTB_DB_PATH%"
set "RTB_LAB_GENERATOR=1"
set "RTB_LAB_AI=1"
set "RTB_LAB_AI_DATA_PORT=8000"
set "RTB_LAB_RESEARCH_DATA_PORT=8000"
"%ROOT%\.venv-nautilus\Scripts\python.exe" scripts\lab_supervisor.py start --daemon %*
set "RESULT=%ERRORLEVEL%"
popd
endlocal & exit /b %RESULT%
