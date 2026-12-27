@echo off
setlocal EnableExtensions
set "PYTHONUTF8=1"

set "HARNESS_DIR=%~dp0.."
pushd "%HARNESS_DIR%" || exit /b 1

set "MIRROR="
set "IMAGE_ACTION="
set "FALLBACK_BUILD="
set "REGISTRY="
set "DOCKER_CTX="
set "CTX_ARG="
set "ONLY=all"
set "SKIP_DOCTOR="
set "IMAGE_EXIT=0"
set "SYS_PY="
set "VENV_PY=.venv\Scripts\python.exe"

:parse_args
if "%~1"=="" goto args_done
if /i "%~1"=="-h" goto show_help
if /i "%~1"=="--help" goto show_help
if "%~1"=="/?" goto show_help
if /i "%~1"=="--mirror" goto opt_mirror
if /i "%~1"=="--pull-images" goto opt_pull_images
if /i "%~1"=="--build-images" goto opt_build_images
if /i "%~1"=="--fallback-build" goto opt_fallback_build
if /i "%~1"=="--registry" goto opt_registry
if /i "%~1"=="--docker-context" goto opt_docker_context
if /i "%~1"=="--only" goto opt_only
if /i "%~1"=="--skip-doctor" goto opt_skip_doctor
echo Unknown option: %~1 1>&2
goto show_help_err

:opt_mirror
if "%~2"=="" goto missing_value
set "MIRROR=%~2"
shift
shift
goto parse_args

:opt_pull_images
set "IMAGE_ACTION=pull"
shift
goto parse_args

:opt_build_images
set "IMAGE_ACTION=build"
shift
goto parse_args

:opt_fallback_build
set "FALLBACK_BUILD=--fallback-build"
shift
goto parse_args

:opt_registry
if "%~2"=="" goto missing_value
set "REGISTRY=%~2"
shift
shift
goto parse_args

:opt_docker_context
if "%~2"=="" goto missing_value
set "DOCKER_CTX=%~2"
shift
shift
goto parse_args

:opt_only
if "%~2"=="" goto missing_value
set "ONLY=%~2"
shift
shift
goto parse_args

:opt_skip_doctor
set "SKIP_DOCTOR=1"
shift
goto parse_args

:missing_value
echo Error: Option %~1 requires a value. 1>&2
popd
exit /b 1

:show_help
echo Usage: scripts\setup.bat [--mirror cn] [--pull-images^|--build-images] [--fallback-build] [--registry PREFIX] [--docker-context NAME] [--only all^|r^|sas] [--skip-doctor]
echo.
echo Options:
echo   --mirror cn       Use China mirrors for PyPI and uv-managed Python downloads
echo   --pull-images     Pull prebuilt R and OpenSAS Docker sandbox images
echo   --build-images    Build R and OpenSAS Docker sandbox images locally
echo   --fallback-build  Build locally if pulling prebuilt images fails
echo   --registry PREFIX Override Docker registry prefix for prebuilt images
echo   --docker-context NAME Docker CLI context name ^(e.g. kiri, desktop-linux^)
echo   --only all^|r^|sas  Select which sandbox image^(s^) to pull or build
echo   --skip-doctor     Skip environment diagnostics at the end
popd
exit /b 0

:show_help_err
echo Usage: scripts\setup.bat [--mirror cn] [--pull-images^|--build-images] [--fallback-build] [--registry PREFIX] [--docker-context NAME] [--only all^|r^|sas] [--skip-doctor] 1>&2
popd
exit /b 1

:args_done
if /i "%MIRROR%"=="cn" goto set_cn_mirror
goto check_uv

:set_cn_mirror
echo Using China mirrors for PyPI and uv-managed Python downloads.
set "UV_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple"
set "UV_PYTHON_INSTALL_MIRROR=https://registry.npmmirror.com/-/binary/python-build-standalone"
set "PIP_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple"

:check_uv
where uv >nul 2>nul
if not errorlevel 1 goto use_uv
if exist "%USERPROFILE%\.local\bin\uv.exe" set "PATH=%USERPROFILE%\.local\bin;%PATH%"
if exist "%USERPROFILE%\.cargo\bin\uv.exe" set "PATH=%USERPROFILE%\.cargo\bin;%PATH%"
where uv >nul 2>nul
if not errorlevel 1 goto use_uv
goto use_pip

:use_uv
echo Using uv to install locked Python dependencies into .venv...
uv sync --frozen
if errorlevel 1 goto fail_exit
goto after_python

:use_pip
echo uv not found; falling back to venv + pip.
echo Optional: install uv in CMD with: winget install --id=astral-sh.uv -e
py -3 -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)" >nul 2>nul
if not errorlevel 1 goto found_py_launcher
python -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)" >nul 2>nul
if not errorlevel 1 goto found_python
echo Error: Python 3.11+ was not found on PATH. 1>&2
echo Choose one option, then reopen CMD and re-run scripts\setup.bat: 1>&2
echo   1. Recommended: winget install --id=astral-sh.uv -e 1>&2
echo   2. Alternative: install Python 3.11+ from https://www.python.org/downloads/ 1>&2
echo      and check "Add python.exe to PATH" during installation. 1>&2
goto fail_exit

:found_py_launcher
set "SYS_PY=py -3"
goto have_sys_py

:found_python
set "SYS_PY=python"

:have_sys_py
echo Using %SYS_PY% to create .venv and install dependencies via pip...
%SYS_PY% -m venv .venv
if errorlevel 1 goto fail_exit
"%VENV_PY%" -m pip install --upgrade pip
if errorlevel 1 goto fail_exit
"%VENV_PY%" -m pip install -e ".[dev]"
if errorlevel 1 goto fail_exit

:after_python
if not exist "%VENV_PY%" (
    echo Error: Expected virtual environment Python at %VENV_PY% 1>&2
    goto fail_exit
)
if defined DOCKER_CTX set CTX_ARG=--context "%DOCKER_CTX%"
if /i "%IMAGE_ACTION%"=="pull" goto do_pull
if /i "%IMAGE_ACTION%"=="build" goto do_build
goto after_images

:do_pull
if defined REGISTRY goto do_pull_registry
"%VENV_PY%" scripts\sandboxes.py pull --only "%ONLY%" %CTX_ARG% %FALLBACK_BUILD%
if errorlevel 1 set "IMAGE_EXIT=1"
goto after_images

:do_pull_registry
"%VENV_PY%" scripts\sandboxes.py pull --only "%ONLY%" --registry "%REGISTRY%" %CTX_ARG% %FALLBACK_BUILD%
if errorlevel 1 set "IMAGE_EXIT=1"
goto after_images

:do_build
"%VENV_PY%" scripts\sandboxes.py build --only "%ONLY%" %CTX_ARG%
if errorlevel 1 set "IMAGE_EXIT=1"
goto after_images

:after_images
echo.
if not "%IMAGE_EXIT%"=="0" goto warn_images
echo Python dependencies are ready in .venv.
goto run_doctor

:warn_images
echo [WARN] Python dependencies are ready in .venv ^(Stages 1-3 work now^),
echo        but sandbox image setup did not complete.
echo        Start Docker Desktop ^(WSL 2 backend^) and retry:
echo          %VENV_PY% scripts\sandboxes.py pull

:run_doctor
if defined SKIP_DOCTOR goto show_next
echo.
echo === Environment Doctor ===
"%VENV_PY%" scripts\sandboxes.py doctor %CTX_ARG%

:show_next
if defined IMAGE_ACTION goto show_launcher
echo.
echo Next, start Docker Desktop ^(WSL 2 backend^) and pull prebuilt sandboxes:
echo   %VENV_PY% scripts\sandboxes.py pull
echo   ^(Fallback local build: %VENV_PY% scripts\sandboxes.py build^)

:show_launcher
echo.
echo Unified launcher ^(Windows CMD^):
echo   start.bat opencode    examples\demo1 --prepare-only
echo   start.bat codex       examples\demo1 --prepare-only
echo   start.bat pi          examples\demo1
echo   start.bat dsh         examples\demo1 --prepare-only
echo   start.bat workbuddy   examples\demo1 --prepare-only
echo.
echo Verify installation:
echo   %VENV_PY% -m pytest -q

popd
exit /b %IMAGE_EXIT%

:fail_exit
popd
exit /b 1
