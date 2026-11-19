@echo off
setlocal
for %%I in ("%~dp0..") do set "ROOT=%%~fI"
pushd "%ROOT%" || exit /b 1
set "RTB_DATA_RESEARCH_INPUTS=1"
set "RTB_DATA_AI_INPUTS=1"
python scripts\supervisor.py start --split --daemon %*
set "RESULT=%ERRORLEVEL%"
popd
endlocal & exit /b %RESULT%
