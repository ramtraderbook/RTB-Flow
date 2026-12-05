@echo off
setlocal EnableExtensions DisableDelayedExpansion
for %%I in ("%~dp0..") do set "ROOT=%%~fI"
pushd "%ROOT%" || exit /b 1
python scripts\data_freshness_monitor.py --expect-l2-recorder --expect-hf-recorder --logs-dir "%ROOT%\logs" --repeat-intervals 900,3600,7200 --heartbeat-hours 8,20 --log-file "%ROOT%\logs\data_freshness_monitor.log" %*
set "RESULT=%ERRORLEVEL%"
popd
endlocal & exit /b %RESULT%
