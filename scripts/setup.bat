@echo off
setlocal EnableExtensions

set "HARNESS_DIR=%~dp0.."
pushd "%HARNESS_DIR%" || exit /b 1

set "MIRROR="
set "IMAGE_ACTION="
set "FALLBACK_BUILD="
set "REGISTRY="
set "ONLY=all"
set "SKIP_DOCTOR="

:parse_args
if "%~1"=="" goto args_done
if /i "%~1"=="--mirror" (
    set "MIRROR=%~2"
    shift
    shift
    goto parse_args
)
if /i "%~1"=="--pull-images" (
    set "IMAGE_ACTION=pull"
    shift
    goto parse_args
)
if /i "%~1"=="--build-images" (
    set "IMAGE_ACTION=build"
    shift
    goto parse_args
)
if /i "%~1"=="--fallback-build" (
    set "FALLBACK_BUILD=--fallback-build"
    shift
    goto parse_args
)
if /i "%~1"=="--registry" (
    set "REGISTRY=%~2"
    shift
    shift
    goto parse_args
)
if /i "%~1"=="--only" (
    set "ONLY=%~2"
    shift
    shift
    goto parse_args
)
if /i "%~1"=="--skip-doctor" (
    set "SKIP_DOCTOR=1"
    shift
    goto parse_args
)
echo Unknown option: %~1 1>&2
popd
exit /b 1

:args_done
if /i "%MIRROR%"=="cn" (
    echo Using China mirrors for PyPI and uv-managed Python downloads.
    set "UV_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple"
    set "UV_PYTHON_INSTALL_MIRROR=https://registry.npmmirror.com/-/binary/python-build-standalone"
    set "PIP_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple"
)

where uv >nul 2>nul
if %ERRORLEVEL% EQU 0 (
    echo Using uv to install locked Python dependencies into .venv...
    uv sync --frozen
    if errorlevel 1 (
        popd
        exit /b 1
    )
) else (
    echo uv not found; falling back to venv + pip ^(recommended PowerShell installer: .\scripts\install.ps1^).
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
        echo Error: Python 3.11+ is required, or run .\scripts\install.ps1 in PowerShell to auto-install uv and Python. 1>&2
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

set "VENV_PY=.venv\Scripts\python.exe"

if /i "%IMAGE_ACTION%"=="pull" (
    if defined REGISTRY (
        "%VENV_PY%" scripts\sandboxes.py pull --only "%ONLY%" --registry "%REGISTRY%" %FALLBACK_BUILD%
    ) else (
        "%VENV_PY%" scripts\sandboxes.py pull --only "%ONLY%" %FALLBACK_BUILD%
    )
    if errorlevel 1 (
        popd
        exit /b 1
    )
)
if /i "%IMAGE_ACTION%"=="build" (
    "%VENV_PY%" scripts\sandboxes.py build --only "%ONLY%"
    if errorlevel 1 (
        popd
        exit /b 1
    )
)

echo.
echo Python dependencies are ready in .venv.
if not defined SKIP_DOCTOR (
    echo.
    echo === Environment Doctor ===
    "%VENV_PY%" scripts\sandboxes.py doctor
)

if not defined IMAGE_ACTION (
    echo.
    echo Next, start Docker Desktop ^(WSL 2 backend^) and pull prebuilt sandboxes:
    echo   %VENV_PY% scripts\sandboxes.py pull
    echo   ^(Fallback local build: %VENV_PY% scripts\sandboxes.py build^)
)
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
