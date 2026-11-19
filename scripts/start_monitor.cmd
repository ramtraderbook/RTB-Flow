@echo off
setlocal
for %%I in ("%~dp0..") do set "ROOT=%%~fI"
if not defined RTB_MONITOR_TELEGRAM_TOKEN goto missing
if not defined RTB_MONITOR_TELEGRAM_CHAT_ID goto missing
pushd "%ROOT%" || exit /b 1
python scripts\data_freshness_monitor.py --expect-l2-recorder %*
set "RESULT=%ERRORLEVEL%"
popd
endlocal & exit /b %RESULT%
:missing
echo Configure Telegram una vez con:
echo setx RTB_MONITOR_TELEGRAM_TOKEN "..."
echo setx RTB_MONITOR_TELEGRAM_CHAT_ID "..."
echo Abra una terminal nueva despues de configurarlo.
exit /b 1
