@echo off
setlocal EnableExtensions DisableDelayedExpansion
for %%I in ("%~dp0..") do set "ROOT=%%~fI"
pushd "%ROOT%" || exit /b 1
if not defined RTB_DB_PATH set "RTB_DB_PATH=%ROOT%\rtbflow.db"
echo Base de datos: "%RTB_DB_PATH%"
if /i "%RTB_DATA_INDICATOR_SOURCE%"=="legacy" echo Indicadores: legacy (rollback)
if /i "%RTB_DATA_INDICATOR_SOURCE%"=="shadow" echo Indicadores: shadow
if /i not "%RTB_DATA_INDICATOR_SOURCE%"=="legacy" if /i not "%RTB_DATA_INDICATOR_SOURCE%"=="shadow" echo Indicadores: nodo Rust (127.0.0.1:8002)
set "RTB_DATA_RESEARCH_INPUTS=1"
set "RTB_DATA_AI_INPUTS=1"
python scripts\supervisor.py start --split --daemon %*
set "RESULT=%ERRORLEVEL%"
popd
endlocal & exit /b %RESULT%
