@echo off
setlocal EnableExtensions DisableDelayedExpansion
for %%I in ("%~dp0..") do set "ROOT=%%~fI"
pushd "%ROOT%" || exit /b 1
if not defined RTB_DB_PATH set "RTB_DB_PATH=%ROOT%\rtbflow.db"
echo Base de datos: "%RTB_DB_PATH%"
echo Indicadores: nodo Rust (127.0.0.1:8002)
if exist "%ROOT%\scripts\start_indicator_node.cmd" call "%ROOT%\scripts\start_indicator_node.cmd"
set "RTB_DATA_RESEARCH_INPUTS=1"
set "RTB_DATA_AI_INPUTS=1"
if not defined DEPTH_L2_RAW_MAX_GB set "DEPTH_L2_RAW_MAX_GB=400"
python scripts\supervisor.py start --split --daemon %*
set "RESULT=%ERRORLEVEL%"
popd
endlocal & exit /b %RESULT%
