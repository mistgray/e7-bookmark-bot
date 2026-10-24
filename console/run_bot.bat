@echo off
setlocal
rem ============================================================
rem  e7 bookmark bot launcher (double-click to start)
rem  - no args      : interactive menu (z/x/c presets, number=count)
rem  - with args    : passed through to run_bot.py
rem    e.g.  run_bot.bat --dry-run
rem          run_bot.bat --max-refresh 50
rem  - Ctrl+C during run = stop + settlement
rem ============================================================
cd /d "%~dp0\.."
set "PYTHON_EXE=%CD%\.venv\Scripts\python.exe"
set "PYTHON_ARGS="
if exist "%PYTHON_EXE%" goto ready

where python >nul 2>nul
if not errorlevel 1 (
    set "PYTHON_EXE=python"
    goto ready
)
where py >nul 2>nul
if not errorlevel 1 (
    set "PYTHON_EXE=py"
    set "PYTHON_ARGS=-3"
    goto ready
)
echo Python was not found. Install Python and follow README.md first.
goto end

:ready
if "%~1"=="" goto menu
"%PYTHON_EXE%" %PYTHON_ARGS% console\run_bot.py %*
goto end

:menu
"%PYTHON_EXE%" %PYTHON_ARGS% console\launcher.py

:end
echo.
echo ---- exited, press any key to close ----
pause >nul
