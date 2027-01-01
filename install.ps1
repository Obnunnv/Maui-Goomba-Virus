<#
.SYNOPSIS
    MGV one-command installer for Windows.
.USAGE
    irm https://raw.githubusercontent.com/Obnunnv/relentless-image-persistence/master/install.ps1 | iex
    Safe to run repeatedly (upgrades in place, never starts a second copy).
#>

$ErrorActionPreference = 'Stop'
# Package source; override for local/testing installs: $env:MGV_SOURCE = 'C:\path\to\repo'
$pkgSource = if ($env:MGV_SOURCE) { $env:MGV_SOURCE } else { 'git+https://github.com/Obnunnv/relentless-image-persistence.git' }

$pythonCmd = if (Get-Command python3 -ErrorAction SilentlyContinue) { 'python3' } else { 'python' }
if (-not (Get-Command $pythonCmd -ErrorAction SilentlyContinue)) {
    Write-Error "Python 3.10+ is required. Install it from https://www.python.org/downloads/ (check 'Add to PATH'), then re-run."
}
$ver = & $pythonCmd -c "import sys; print(f'{sys.version_info.major}.{sys.version_info.minor}')"
if ([version]$ver -lt [version]'3.10') { Write-Error "Python 3.10+ required, found $ver." }

Write-Host "📦 Installing MGV..." -ForegroundColor Cyan
& $pythonCmd -m pip install --user --upgrade pip 2>$null
& $pythonCmd -m pip install --user --upgrade $pkgSource
if ($LASTEXITCODE -ne 0) { Write-Error "Package installation failed. Check the source: $pkgSource" }

# Put mgv.exe on PATH (per-user pip Scripts dir).
$userScripts = & $pythonCmd -c "import site; print(site.USER_BASE)" | ForEach-Object { Join-Path $_ 'Scripts' }
if (-not ($env:PATH -split ';' | Where-Object { $_ -eq $userScripts })) {
    [Environment]::SetEnvironmentVariable('PATH', "$env:PATH;$userScripts", 'User')
    $env:PATH += ";$userScripts"
    Write-Host "📍 Added $userScripts to your PATH (new terminals pick it up)." -ForegroundColor Yellow
}

# Start MGV right away.
$mgvStatus = & mgv status 2>$null
if ($LASTEXITCODE -eq 0) {
    Write-Host "✅ MGV was already running and has been upgraded in place." -ForegroundColor Green
    Write-Host "   Restart it to use the new version:  mgv stop; mgv start"
} else {
    & mgv start
    if ($LASTEXITCODE -ne 0) { Write-Error "MGV did not start. Run 'mgv start' to see the error." }
}

Write-Host ""
Write-Host "🎉 MGV is ready." -ForegroundColor Green
Write-Host "   Status:  mgv status"
Write-Host "   Stop:    mgv stop"
Write-Host "   Config:  $env:APPDATA\mgv\config.yaml"
