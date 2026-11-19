@echo off
setlocal EnableExtensions DisableDelayedExpansion
for %%I in ("%~dp0..") do set "ROOT=%%~fI"
pushd "%ROOT%\frontend" || exit /b 1
set "VITE_APP_PROFILE=lab"
rem Ctrl+C detiene la interfaz.
call npm run dev
set "RESULT=%ERRORLEVEL%"
popd
endlocal & exit /b %RESULT%
