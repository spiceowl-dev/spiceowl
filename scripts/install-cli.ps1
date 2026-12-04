<#
.SYNOPSIS
  SpiceOwl Lightweight CLI-Only Installer (Windows PowerShell)

.DESCRIPTION
  Installs `spiceowl`, `spiceowl-server`, and `spiceowl-adctools` into an
  isolated user-level virtualenv under %LOCALAPPDATA%\SpiceOwl-CLI\venv and
  adds its Scripts directory to the current user's PATH.

  Does NOT register spiceowl://, does NOT add startup entries, does NOT start
  any background daemon, and does NOT open a browser.

.EXAMPLE
  irm https://raw.githubusercontent.com/spiceowl-dev/spiceowl/main/scripts/install-cli.ps1 | iex

.EXAMPLE
  .\scripts\install-cli.ps1 -FromPyPI

.EXAMPLE
  .\scripts\install-cli.ps1 -Uninstall
#>

[CmdletBinding()]
param(
    [string]$Source = "https://github.com/spiceowl-dev/spiceowl/archive/refs/heads/main.zip",
    [switch]$FromPyPI,
    [string]$Version = "",
    [string]$Extras = "",
    [string]$InstallDir = "",
    [switch]$NoPathUpdate,
    [switch]$Uninstall
)

$ErrorActionPreference = "Stop"

if (-not $InstallDir) {
    $localApp = if ($env:LOCALAPPDATA) { $env:LOCALAPPDATA } else { Join-Path $HOME "AppData\Local" }
    $InstallDir = Join-Path $localApp "SpiceOwl-CLI"
}
$VenvDir = Join-Path $InstallDir "venv"
$ScriptsDir = Join-Path $VenvDir "Scripts"
$UvDir = Join-Path $InstallDir "bin"
$UvExe = Join-Path $UvDir "uv.exe"

function Remove-FromUserPath([string]$DirToRemove) {
    $current = [Environment]::GetEnvironmentVariable("Path", "User")
    if (-not $current) { return }
    $normTarget = $DirToRemove.TrimEnd("\").ToLowerInvariant()
    $kept = @()
    foreach ($part in ($current -split ";")) {
        $trimmed = $part.Trim()
        if ($trimmed -and ($trimmed.TrimEnd("\").ToLowerInvariant() -ne $normTarget)) {
            $kept += $trimmed
        }
    }
    [Environment]::SetEnvironmentVariable("Path", ($kept -join ";"), "User")
}

function Add-ToUserPath([string]$DirToAdd) {
    $current = [Environment]::GetEnvironmentVariable("Path", "User")
    $normTarget = $DirToAdd.TrimEnd("\").ToLowerInvariant()
    $parts = @()
    $exists = $false
    if ($current) {
        foreach ($part in ($current -split ";")) {
            $trimmed = $part.Trim()
            if ($trimmed) {
                $parts += $trimmed
                if ($trimmed.TrimEnd("\").ToLowerInvariant() -eq $normTarget) {
                    $exists = $true
                }
            }
        }
    }
    if (-not $exists) {
        $parts += $DirToAdd
        [Environment]::SetEnvironmentVariable("Path", ($parts -join ";"), "User")
    }
    if (-not (($env:Path -split ";") | Where-Object { $_.Trim().TrimEnd("\").ToLowerInvariant() -eq $normTarget })) {
        $env:Path = "$DirToAdd;$env:Path"
    }
}

function Test-Python311([string]$Exe, [string[]]$PrefixArgs = @()) {
    try {
        $checkArgs = @()
        $checkArgs += $PrefixArgs
        $checkArgs += @("-X", "utf8", "-c", "import ssl, sqlite3, sys, venv; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)")
        & $Exe @checkArgs *> $null
        return ($LASTEXITCODE -eq 0)
    } catch {
        return $false
    }
}

if ($Uninstall) {
    Write-Host "Uninstalling SpiceOwl CLI (no web connector or user data touched)..."
    if (-not $NoPathUpdate) {
        Remove-FromUserPath $ScriptsDir
    }
    if (Test-Path $InstallDir) {
        Remove-Item -Recurse -Force $InstallDir
        Write-Host "  removed $InstallDir"
    }
    Write-Host "SpiceOwl CLI uninstalled."
    return
}

Write-Host "============================================================"
Write-Host "  SpiceOwl CLI Installer (Lightweight / No Web UI or Daemon)"
Write-Host "============================================================"

New-Item -ItemType Directory -Force -Path $InstallDir | Out-Null

$PyExe = $null
$PyArgs = @()
$UseUv = $null

# 1. Discover an existing standard Python 3.11+ runtime
if ($env:SPICEOWL_PYTHON -and (Test-Path $env:SPICEOWL_PYTHON)) {
    if (Test-Python311 $env:SPICEOWL_PYTHON) {
        $PyExe = $env:SPICEOWL_PYTHON
    }
}

if (-not $PyExe) {
    $pyLauncher = Get-Command py -ErrorAction SilentlyContinue
    if ($pyLauncher) {
        foreach ($v in @("-3.14", "-3.13", "-3.12", "-3.11", "-3")) {
            if (Test-Python311 $pyLauncher.Source @($v)) {
                $PyExe = $pyLauncher.Source
                $PyArgs = @($v)
                break
            }
        }
    }
}

if (-not $PyExe) {
    foreach ($cmdName in @("python3.exe", "python.exe")) {
        $cmd = Get-Command $cmdName -ErrorAction SilentlyContinue
        if ($cmd -and (Test-Python311 $cmd.Source)) {
            $PyExe = $cmd.Source
            break
        }
    }
}

if (-not $PyExe) {
    $candidates = @(
        (Join-Path $env:LOCALAPPDATA "Programs\Python\Python314\python.exe"),
        (Join-Path $env:LOCALAPPDATA "Programs\Python\Python313\python.exe"),
        (Join-Path $env:LOCALAPPDATA "Programs\Python\Python312\python.exe"),
        (Join-Path $env:LOCALAPPDATA "Programs\Python\Python311\python.exe"),
        (Join-Path $env:ProgramFiles "Python314\python.exe"),
        (Join-Path $env:ProgramFiles "Python313\python.exe"),
        (Join-Path $env:ProgramFiles "Python312\python.exe"),
        (Join-Path $env:ProgramFiles "Python311\python.exe")
    )
    foreach ($p in $candidates) {
        if ($p -and (Test-Path $p) -and (Test-Python311 $p)) {
            $PyExe = $p
            break
        }
    }
}

if (-not $PyExe) {
    Write-Host "[1/3] Python 3.11+ not found; bootstrapping standalone uv runtime (no admin needed)..."
    New-Item -ItemType Directory -Force -Path $UvDir | Out-Null
    if (Test-Path $UvExe) {
        $UseUv = $UvExe
    } else {
        $uvCmd = Get-Command uv -ErrorAction SilentlyContinue
        if ($uvCmd) {
            $UseUv = $uvCmd.Source
        } else {
            $env:UV_UNMANAGED_INSTALL = $UvDir
            [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
            Invoke-RestMethod "https://astral.sh/uv/install.ps1" | Invoke-Expression
            if (Test-Path $UvExe) {
                $UseUv = $UvExe
            } else {
                throw "Failed to bootstrap uv. Please install Python 3.12 from https://www.python.org/downloads/windows/ and retry."
            }
        }
    }
    & $UseUv python install 3.12
    if ($LASTEXITCODE -ne 0) { throw "uv failed to install Python 3.12." }
    Write-Host "[2/3] Creating isolated CLI virtualenv at $VenvDir..."
    & $UseUv venv --python 3.12 --seed --clear $VenvDir *> $null
    if ($LASTEXITCODE -ne 0) {
        & $UseUv venv --python 3.12 --clear $VenvDir
        if ($LASTEXITCODE -ne 0) { throw "uv failed to create virtualenv at $VenvDir." }
    }
} else {
    Write-Host "[1/3] Using Python runtime: $PyExe $($PyArgs -join ' ')"
    Write-Host "[2/3] Creating isolated CLI virtualenv at $VenvDir..."
    $existingVenvPy = Join-Path $ScriptsDir "python.exe"
    $reuse = $false
    if (Test-Path $existingVenvPy) {
        & $existingVenvPy -X utf8 -c "import ssl, sqlite3, sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)" *> $null
        if ($LASTEXITCODE -eq 0) { $reuse = $true }
    }
    if (-not $reuse) {
        $venvArgs = @()
        $venvArgs += $PyArgs
        $venvArgs += @("-m", "venv", "--clear", $VenvDir)
        & $PyExe @venvArgs
        if ($LASTEXITCODE -ne 0) { throw "Failed to create virtualenv at $VenvDir." }
    }
}

$VenvPy = Join-Path $ScriptsDir "python.exe"
$IsLocalDir = Test-Path -Path $Source -PathType Container

if ($FromPyPI -or $Version) {
    $InstallSpec = if ($Extras) { "spiceowl[$Extras]" } else { "spiceowl" }
    if ($Version) { $InstallSpec = "${InstallSpec}==${Version}" }
} elseif ($Extras) {
    $InstallSpec = if ($IsLocalDir) { "${Source}[${Extras}]" } else { "spiceowl[${Extras}] @ ${Source}" }
} else {
    $InstallSpec = $Source
}

Write-Host "[3/3] Installing SpiceOwl CLI ($InstallSpec)..."
if ($UseUv) {
    if ((-not $Extras) -and $IsLocalDir) {
        & $UseUv pip install --python $VenvPy --force-reinstall --no-deps --no-build-isolation $InstallSpec *> $null
        if ($LASTEXITCODE -ne 0) {
            & $UseUv pip install --python $VenvPy --force-reinstall --no-deps $InstallSpec
        }
    } elseif (-not $Extras) {
        & $UseUv pip install --python $VenvPy --upgrade --no-deps $InstallSpec
    } else {
        & $UseUv pip install --python $VenvPy --upgrade $InstallSpec
    }
} else {
    if ((-not $Extras) -and $IsLocalDir) {
        & $VenvPy -m pip install --force-reinstall --no-deps --no-build-isolation --quiet $InstallSpec *> $null
        if ($LASTEXITCODE -ne 0) {
            & $VenvPy -m pip install --force-reinstall --no-deps --quiet $InstallSpec
        }
    } elseif (-not $Extras) {
        & $VenvPy -m pip install --upgrade --no-deps --quiet $InstallSpec
    } else {
        & $VenvPy -m pip install --upgrade --quiet $InstallSpec
    }
}
if ($LASTEXITCODE -ne 0) { throw "Failed to install SpiceOwl CLI from $InstallSpec." }

if (-not $NoPathUpdate) {
    Add-ToUserPath $ScriptsDir
}

$SpiceOwlExe = Join-Path $ScriptsDir "spiceowl.exe"
if (-not (Test-Path $SpiceOwlExe)) {
    throw "Installation verification failed: $SpiceOwlExe was not created."
}
$ver = & $SpiceOwlExe --version
if ($LASTEXITCODE -ne 0) {
    throw "Installation verification failed when running spiceowl --version."
}

Write-Host ""
Write-Host "============================================================"
Write-Host "  Installed: $ver"
Write-Host "  Binaries : $ScriptsDir (no daemon, no browser)"
Write-Host "============================================================"
Write-Host ""
Write-Host "Quick CLI commands (open a new terminal if 'spiceowl' is not found yet):"
Write-Host "  spiceowl init                           # Interactive environment & SSH host setup"
Write-Host "  spiceowl hosts list --table             # List registered EDA hosts"
Write-Host "  spiceowl direct run --netlist ./tb.scs  # Prepare, stage, launch, watch & report"
Write-Host "  spiceowl remote api GET /api/direct/runs # Call a remote spiceowl-server API"
Write-Host ""
Write-Host "Uninstall anytime:"
Write-Host "  & ([scriptblock]::Create((irm https://raw.githubusercontent.com/spiceowl-dev/spiceowl/main/scripts/install-cli.ps1))) -Uninstall"
