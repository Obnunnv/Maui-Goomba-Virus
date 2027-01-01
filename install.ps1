<# 
.SYNOPSIS
    Install Maui Goomba Virus (MGV) on Windows

.DESCRIPTION
    Installs MGV and its dependencies via pip, adds to PATH, and installs optional dependencies.

.USAGE
    irm https://raw.githubusercontent.com/Obnunnv/maui-goomba-virus/main/install.ps1 | iex
#>

[CmdletBinding()]
param()

Write-Host "🔧 Installing Maui Goomba Virus (MGV)..." -ForegroundColor Cyan

# Check PowerShell version
$psVersion = $PSVersionTable.PSVersion.Major
if ($psVersion -lt 5) {
    Write-Error "PowerShell 5.1+ required (found $psVersion)"
    exit 1
}
Write-Host "✅ PowerShell $psVersion detected" -ForegroundColor Green

# Check Python
if (-not (Get-Command python -ErrorAction SilentlyContinue) -and -not (Get-Command python3 -ErrorAction SilentlyContinue)) {
    Write-Error "❌ Python 3.10+ required but not found"
    exit 1
}

$pythonCmd = if (Get-Command python3 -ErrorAction SilentlyContinue) { "python3" } else { "python" }
$pyVersion = & $pythonCmd -c "import sys; print(f'{sys.version_info.major}.{sys.version_info.minor}')"
$versionParts = $pyVersion -split '\.'
if ([int]$versionParts[0] -lt 3 -or ([int]$versionParts[0] -eq 3 -and [int]$versionParts[1] -lt 10)) {
    Write-Error "❌ Python 3.10+ required, found $pyVersion"
    exit 1
}
Write-Host "✅ Python $pyVersion detected" -ForegroundColor Green

# Install MGV via pip
Write-Host "📦 Installing MGV via pip..." -ForegroundColor Cyan
$pipCmd = if (Get-Command pip3 -ErrorAction SilentlyContinue) { "pip3" } else { "pip" }
& $pipCmd install --user maui-goomba-virus

# Add user Scripts to PATH if not already there
$userScripts = Join-Path $env:LOCALAPPDATA "Programs\Python\Python$($pyVersion)\Scripts"
if (-not ($env:PATH -split ';' | Where-Object { $_ -eq $userScripts })) {
    Write-Host "📍 Adding Python Scripts to PATH..." -ForegroundColor Cyan
    [Environment]::SetEnvironmentVariable("PATH", $env:PATH + ";$userScripts", "User")
    Write-Host "   Added to User PATH (restart PowerShell to take effect)" -ForegroundColor Yellow
}

Write-Host "`n✅ Installation complete!" -ForegroundColor Green
Write-Host ""
Write-Host "🚀 Quick start:" -ForegroundColor Cyan
Write-Host "   mgv --image ~\Pictures\my-photo.png"
Write-Host "   mgv --doctor        # Check system compatibility"
Write-Host "   mgv --tui           # Interactive mode"
Write-Host ""
Write-Host "📖 Documentation: https://github.com/Obnunnv/maui-goomba-virus" -ForegroundColor Cyan