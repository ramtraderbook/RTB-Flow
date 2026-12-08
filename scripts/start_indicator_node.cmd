@echo off
setlocal EnableExtensions DisableDelayedExpansion
for %%I in ("%~dp0..") do set "ROOT=%%~fI"
pushd "%ROOT%" || exit /b 1
if not exist "%ROOT%\.venv-nautilus\Scripts\python.exe" (
    echo Error: no se encuentra Python en .venv-nautilus. 1>&2
    popd
    exit /b 1
)
if /i "%RTB_INDICATOR_NODE_ENGINE%"=="python" goto node_python
if defined RTB_NATIVE_ENGINE goto node_ready
set "RTB_NATIVE_ENGINE=absorption,aggressive,bar_stats,changepoint,cvd,delta,extras,flow_confluence,flow_ema,footprint,funding,general_accumulators,imbalance,level_rejection,liquidation,net_positions,ohlcv,oi_signals,oi_tracker,price_levels,sweep,technical,trapped,velocity,volume_profile,vwap,vwap_multiperiod"
goto node_ready
:node_python
set "RTB_NATIVE_ENGINE="
:node_ready
"%ROOT%\.venv-nautilus\Scripts\python.exe" scripts\indicator_node_supervisor.py start --daemon %*
set "RESULT=%ERRORLEVEL%"
popd
endlocal & exit /b %RESULT%
