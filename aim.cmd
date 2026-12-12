@echo off
rem Fortnite Aim Coach: run "aim <command>" from this folder (e.g. .\aim serve)
rem Finds Python 3.11 or newer even when it is not on PATH: .venv, then the usual 3.13
rem install folder, then the py launcher asking for 3.13, 3.12 and 3.11 by name.
rem Never plain "python" (that can be the Microsoft Store stub) or "py -3" (any 3.x).
cd /d "%~dp0"
rem The project's own environment first: it has the screen-capture packages (README "Capture test").
set "PYEXE=%~dp0.venv\Scripts\python.exe"
if exist "%PYEXE%" goto run
set "PYEXE=%LOCALAPPDATA%\Programs\Python\Python313\python.exe"
if exist "%PYEXE%" goto run
set "PYLAUNCHER="
if exist "%SystemRoot%\py.exe" set "PYLAUNCHER=%SystemRoot%\py.exe"
if not defined PYLAUNCHER if exist "%LOCALAPPDATA%\Programs\Python\Launcher\py.exe" set "PYLAUNCHER=%LOCALAPPDATA%\Programs\Python\Launcher\py.exe"
if not defined PYLAUNCHER goto nopython
for %%v in (3.13 3.12 3.11) do (
  "%PYLAUNCHER%" -%%v -c "" >nul 2>&1 && (
    set "PYVER=-%%v"
    goto runpy
  )
)
:nopython
echo Fortnite Aim Coach needs Python 3.11 or newer, and none was found.
echo Install Python 3.13 from python.org (keep "py launcher" ticked), then run this again.
exit /b 9009
:run
"%PYEXE%" -X utf8 -m aimcoach %*
exit /b %ERRORLEVEL%
:runpy
"%PYLAUNCHER%" %PYVER% -X utf8 -m aimcoach %*
exit /b %ERRORLEVEL%
