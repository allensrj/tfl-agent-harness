@echo off
setlocal EnableExtensions

set "HARNESS_DIR=%~dp0"
if "%HARNESS_DIR:~-1%"=="\" set "HARNESS_DIR=%HARNESS_DIR:~0,-1%"

set "PYTHON_BIN="
if exist "%HARNESS_DIR%\.venv\Scripts\python.exe" (
    set "PYTHON_BIN=%HARNESS_DIR%\.venv\Scripts\python.exe"
) else if exist "%HARNESS_DIR%\.venv\bin\python.exe" (
    set "PYTHON_BIN=%HARNESS_DIR%\.venv\bin\python.exe"
) else if exist "%HARNESS_DIR%\.venv\bin\python" (
    set "PYTHON_BIN=%HARNESS_DIR%\.venv\bin\python"
)

if not defined PYTHON_BIN (
    echo Please run scripts\setup.bat first to initialize the Python virtual environment. 1>&2
    exit /b 1
)

set "PYTHONUTF8=1"
if defined PYTHONPATH (
    set "PYTHONPATH=%HARNESS_DIR%;%PYTHONPATH%"
) else (
    set "PYTHONPATH=%HARNESS_DIR%"
)

"%PYTHON_BIN%" -m harness.launcher %*
exit /b %ERRORLEVEL%
