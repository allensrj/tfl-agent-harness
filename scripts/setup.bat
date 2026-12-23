@echo off
setlocal EnableExtensions

set "HARNESS_DIR=%~dp0.."
pushd "%HARNESS_DIR%" || exit /b 1

where uv >nul 2>nul
if %ERRORLEVEL% EQU 0 (
    echo Using uv to install locked Python dependencies into .venv...
    uv sync --frozen
    if errorlevel 1 (
        popd
        exit /b 1
    )
) else (
    echo uv not found; falling back to venv + pip ^(uv is recommended: https://docs.astral.sh/uv/getting-started/installation/^).
    set "SYS_PY="
    where py >nul 2>nul
    if %ERRORLEVEL% EQU 0 (
        set "SYS_PY=py -3"
    ) else (
        where python >nul 2>nul
        if %ERRORLEVEL% EQU 0 (
            set "SYS_PY=python"
        )
    )
    if not defined SYS_PY (
        echo Error: Python 3.11+ is required. 1>&2
        popd
        exit /b 1
    )
    %SYS_PY% -m venv .venv
    if errorlevel 1 (
        popd
        exit /b 1
    )
    ".venv\Scripts\python.exe" -m pip install --upgrade pip
    if errorlevel 1 (
        popd
        exit /b 1
    )
    ".venv\Scripts\python.exe" -m pip install -e ".[dev]"
    if errorlevel 1 (
        popd
        exit /b 1
    )
)

echo.
echo Python dependencies are ready in .venv.
echo Next, start Docker Desktop and build the isolated execution sandboxes:
echo   docker build -t tfl-r-sandbox sandbox/
echo   docker build -t tfl-sas-sandbox:0.9.1 sandbox/sas/   ^(required for SAS^)
echo.
echo Unified launcher ^(CMD: start.bat ... ^| PowerShell: .\start.bat ...^):
echo   start.bat opencode    examples\demo1 --prepare-only
echo   start.bat claude-code examples\demo1 --prepare-only
echo   start.bat codex       examples\demo1 --prepare-only
echo   start.bat pi          examples\demo1
echo   start.bat dsh         examples\demo1 --prepare-only
echo   start.bat workbuddy   examples\demo1 --prepare-only

popd
exit /b 0
