@echo off
setlocal EnableExtensions DisableDelayedExpansion
for %%I in ("%~dp0..") do set "ROOT=%%~fI"
pushd "%ROOT%" || exit /b 1
python scripts\data_freshness_monitor.py --expect-l2-recorder %*
set "RESULT=%ERRORLEVEL%"
popd
endlocal & exit /b %RESULT%
