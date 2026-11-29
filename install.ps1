# One-command install for Windows (audit section 9).
#   powershell -ExecutionPolicy Bypass -File install.ps1
# Finds Python 3.11+ (py launcher, then python, then uv), creates .venv,
# installs Hydra editable with its dev tools and the heartbeat package, then
# writes the desktop program Hydra Trader.lnk over any older Hydra shortcut,
# then runs `hydra setup` (dashboard packages, kraken-cli check, doctor). Paper and
# live reach kraken-cli through WSL; installing WSL needs an admin prompt and
# a reboot, so this script only says how. It never downloads kraken-cli.
# Safe to re-run.
$ErrorActionPreference = "Stop"
Set-Location -Path $PSScriptRoot

function Find-Python {
    $candidates = @(@("py", "-3.12"), @("py", "-3.11"), @("python"))
    foreach ($c in $candidates) {
        $exe = $c[0]
        $pyArgs = @($c | Select-Object -Skip 1)
        if (Get-Command $exe -ErrorAction SilentlyContinue) {
            & $exe @pyArgs -c "import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)" 2>$null
            if ($LASTEXITCODE -eq 0) { return ,$c }
        }
    }
    return $null
}

$venvPy = Join-Path $PSScriptRoot ".venv\Scripts\python.exe"
if (-not (Test-Path $venvPy)) {
    $py = Find-Python
    if ($null -ne $py) {
        $exe = $py[0]
        $pyArgs = @($py | Select-Object -Skip 1)
        Write-Host "install: creating .venv with $($py -join ' ')"
        & $exe @pyArgs -m venv .venv
        if ($LASTEXITCODE -ne 0) { throw "install: venv creation failed" }
    }
    elseif (Get-Command uv -ErrorAction SilentlyContinue) {
        Write-Host "install: no Python 3.11+ found; creating .venv with uv"
        & uv venv --python 3.12 .venv
        if ($LASTEXITCODE -ne 0) { throw "install: uv venv failed" }
    }
    else {
        Write-Error "install: needs Python 3.11 or newer (winget install Python.Python.3.12), or uv."
        exit 1
    }
}

& $venvPy -m pip install --upgrade pip | Out-Null
Write-Host "install: installing Hydra (editable) and the heartbeat package"
& $venvPy -m pip install -e ".[dev]" -e heartbeat
if ($LASTEXITCODE -ne 0) { throw "install: pip install failed" }

Write-Host "install: desktop shortcut, replacing any that point at an older install"
& $venvPy -m hydra_cli shortcuts --apply
if ($LASTEXITCODE -ne 0) { throw "install: shortcut check failed" }

if (-not (Get-Command wsl -ErrorAction SilentlyContinue)) {
    Write-Host "install: WSL is not installed. Paper and live call kraken-cli through WSL."
    Write-Host "         From an admin prompt run: wsl --install   then reboot. Demo works without it."
}

& $venvPy -m hydra_cli setup @args
$code = $LASTEXITCODE
Write-Host ""
Write-Host "install: done. Activate with: .venv\Scripts\Activate.ps1"
exit $code
