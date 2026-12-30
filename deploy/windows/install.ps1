# Install Windows runtime dependencies for chatgpt-batch-relogin.
# Run from PowerShell:
#   powershell -ExecutionPolicy Bypass -File .\deploy\windows\install.ps1

$ErrorActionPreference = "Stop"

$RootDir = (Resolve-Path (Join-Path $PSScriptRoot "..\..")).Path
Set-Location $RootDir

function Find-Python {
    foreach ($candidate in @("py -3", "python", "python3")) {
        try {
            if ($candidate -eq "py -3") {
                $version = & py -3 -c "import sys; print(f'{sys.version_info.major}.{sys.version_info.minor}')" 2>$null
                if ($LASTEXITCODE -eq 0 -and $version) { return "py -3" }
            } else {
                $version = & $candidate -c "import sys; print(f'{sys.version_info.major}.{sys.version_info.minor}')" 2>$null
                if ($LASTEXITCODE -eq 0 -and $version) { return $candidate }
            }
        } catch {
        }
    }
    return $null
}

function Find-Chrome {
    $paths = @(
        (Join-Path $env:ProgramFiles "Google\Chrome\Application\chrome.exe"),
        (Join-Path ${env:ProgramFiles(x86)} "Google\Chrome\Application\chrome.exe"),
        (Join-Path $env:LOCALAPPDATA "Google\Chrome\Application\chrome.exe")
    )
    foreach ($path in $paths) {
        if ($path -and (Test-Path $path)) { return $path }
    }
    return $null
}

$python = Find-Python
if (-not $python) {
    Write-Error "Python 3.10+ is required. Install it from https://www.python.org/downloads/ and re-run this script."
}

$chrome = Find-Chrome
if (-not $chrome) {
    Write-Error "Google Chrome is required. Install it from https://www.google.com/chrome/ and re-run this script."
}
Write-Host "Using Chrome: $chrome"

if (-not (Test-Path ".venv")) {
    if ($python -eq "py -3") {
        & py -3 -m venv .venv
    } else {
        & $python -m venv .venv
    }
}

$venvPython = Join-Path $RootDir ".venv\Scripts\python.exe"
& $venvPython -m pip install --upgrade pip
& $venvPython -m pip install -r requirements.txt
& $venvPython -m patchright install chrome

$pnpm = Get-Command pnpm -ErrorAction SilentlyContinue
if ($pnpm) {
    Push-Location frontend
    pnpm install
    pnpm build
    Pop-Location
} else {
    Write-Warning "Node.js 22+ and pnpm are required to build frontend/. Install them, then run: cd frontend; pnpm install; pnpm build"
}

New-Item -ItemType Directory -Force -Path "data" | Out-Null
New-Item -ItemType Directory -Force -Path "data\sub2api_profiles" | Out-Null

if (-not (Test-Path ".env")) {
    Copy-Item ".env.example" ".env"
    Write-Host "Created .env from .env.example. Edit SUB2API_BASE and admin credentials before starting."
}

Write-Host ""
Write-Host "Install finished."
Write-Host "Start with:"
Write-Host "  powershell -ExecutionPolicy Bypass -File .\deploy\windows\start.ps1"
