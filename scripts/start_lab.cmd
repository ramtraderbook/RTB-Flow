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
if /i "%RTB_LAB_ENGINE%"=="python" goto lab_python
if defined RTB_NATIVE_ENGINE goto lab_override
set "RTB_NATIVE_ENGINE=absorption,aggressive,bar_stats,changepoint,cvd,delta,extras,flow_confluence,flow_ema,footprint,funding,general_accumulators,imbalance,level_rejection,liquidation,net_positions,ohlcv,oi_signals,oi_tracker,price_levels,sweep,technical,trapped,velocity,volume_profile,vwap,vwap_multiperiod"
echo Motor de indicadores: Rust (27 slots)
goto lab_engine_ready
:lab_python
set "RTB_NATIVE_ENGINE="
echo Motor de indicadores: Python
goto lab_engine_ready
:lab_override
echo Motor de indicadores: RTB_NATIVE_ENGINE=%RTB_NATIVE_ENGINE%
:lab_engine_ready
set "RTB_LAB_GENERATOR=1"
set "RTB_LAB_AI=1"
set "RTB_LAB_AI_DATA_PORT=8000"
set "RTB_LAB_RESEARCH_DATA_PORT=8000"
"%ROOT%\.venv-nautilus\Scripts\python.exe" scripts\lab_supervisor.py start --daemon %*
set "RESULT=%ERRORLEVEL%"
popd
endlocal & exit /b %RESULT%
