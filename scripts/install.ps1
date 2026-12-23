param(
    [ValidateSet("default", "cn")]
    [string]$Mirror = "default",
    [string]$Registry = "",
    [ValidateSet("all", "r", "sas")]
    [string]$Only = "all",
    [switch]$SkipImages,
    [switch]$BuildImages,
    [switch]$FallbackBuild
)

$ErrorActionPreference = "Stop"
$env:PYTHONUTF8 = "1"

$HarnessDir = Split-Path -Parent $PSScriptRoot
Push-Location $HarnessDir
try {
    if ($Mirror -eq "cn") {
        Write-Host "[INFO] Using China mirrors for PyPI and uv-managed Python downloads."
        $env:UV_INDEX_URL = "https://pypi.tuna.tsinghua.edu.cn/simple"
        $env:UV_PYTHON_INSTALL_MIRROR = "https://registry.npmmirror.com/-/binary/python-build-standalone"
        $env:PIP_INDEX_URL = "https://pypi.tuna.tsinghua.edu.cn/simple"
    }

    # Ensure uv is available (uv automatically installs Python 3.11+ when missing).
    $UvCmd = Get-Command uv -ErrorAction SilentlyContinue
    if (-not $UvCmd) {
        Write-Host "[INFO] uv not found. Installing standalone uv (no preinstalled Python required)..."
        try {
            Invoke-RestMethod -Uri "https://astral.sh/uv/install.ps1" | Invoke-Expression
        } catch {
            Write-Warning "Failed to install uv automatically: $_"
            Write-Warning "Fallback: install Python 3.11+ and run scripts\setup.bat"
            throw
        }
        $CandidateDirs = @(
            (Join-Path $env:USERPROFILE ".local\bin"),
            (Join-Path $env:USERPROFILE ".cargo\bin")
        )
        foreach ($Dir in $CandidateDirs) {
            if ((Test-Path $Dir) -and (-not ($env:PATH -split ";" | Where-Object { $_ -eq $Dir }))) {
                $env:PATH = "$Dir;$env:PATH"
            }
        }
        $UvCmd = Get-Command uv -ErrorAction SilentlyContinue
        if (-not $UvCmd) {
            throw "uv was installed, but uv.exe was not found on PATH. Restart PowerShell or run scripts\setup.bat."
        }
    }

    Write-Host "[INFO] Syncing locked Python environment with uv (installs Python automatically if needed)..."
    & uv sync --frozen
    if ($LASTEXITCODE -ne 0) {
        throw "uv sync --frozen failed with exit code $LASTEXITCODE"
    }

    $VenvPython = Join-Path $HarnessDir ".venv\Scripts\python.exe"
    if (-not (Test-Path $VenvPython)) {
        throw "Expected virtual environment Python at $VenvPython"
    }

    if (-not $SkipImages) {
        $DockerCmd = Get-Command docker -ErrorAction SilentlyContinue
        $DockerRunning = $false
        if ($DockerCmd) {
            & docker info *> $null
            if ($LASTEXITCODE -eq 0) {
                $DockerRunning = $true
            }
        }
        if ($DockerRunning) {
            $SandboxArgs = @("scripts\sandboxes.py")
            if ($BuildImages) {
                $SandboxArgs += @("build", "--only", $Only)
            } else {
                $SandboxArgs += @("pull", "--only", $Only)
                if ($Registry) {
                    $SandboxArgs += @("--registry", $Registry)
                }
                if ($FallbackBuild) {
                    $SandboxArgs += "--fallback-build"
                }
            }
            & $VenvPython @SandboxArgs
            if ($LASTEXITCODE -ne 0) {
                Write-Warning "Sandbox image setup did not finish cleanly. See hints above."
            }
        } else {
            Write-Host ""
            Write-Warning "Docker Desktop is not running yet."
            Write-Host "  Stages 1-3 (preprocess, shell_annotation, browser ARS review) already work without Docker."
            Write-Host "  For Stages 4-5 (R & OpenSAS execution):"
            Write-Host "    1. Install/start Docker Desktop (WSL 2 backend): https://docs.docker.com/get-docker/"
            Write-Host "    2. If WSL 2 is missing, run in Administrator PowerShell: wsl --install"
            Write-Host "    3. Then pull prebuilt images: .\.venv\Scripts\python.exe scripts\sandboxes.py pull"
        }
    }

    Write-Host ""
    Write-Host "=== Environment Doctor ==="
    & $VenvPython scripts\sandboxes.py doctor

    Write-Host ""
    Write-Host "Next quickstart:"
    Write-Host "  .\start.bat opencode examples\demo1 --prepare-only"
    Write-Host "  .\.venv\Scripts\python.exe -m pytest -q"
} finally {
    Pop-Location
}
