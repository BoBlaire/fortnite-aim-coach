@echo off
rem Fortnite Aim Coach: run "aim <command>" from this folder (e.g. .\aim serve)
rem Finds Python even when it is not on PATH: the usual install folder, then the py launcher, then python.
cd /d "%~dp0"
set "PYEXE=%LOCALAPPDATA%\Programs\Python\Python313\python.exe"
if exist "%PYEXE%" goto run
set "PYEXE=%SystemRoot%\py.exe"
if exist "%PYEXE%" goto runpy
set "PYEXE=python"
:run
"%PYEXE%" -X utf8 -m aimcoach %*
exit /b %ERRORLEVEL%
:runpy
"%PYEXE%" -3 -X utf8 -m aimcoach %*
exit /b %ERRORLEVEL%
