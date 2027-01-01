<# 
.SYNOPSIS
    Install Maui Goomba Virus (MGV) on Windows
.USAGE
    irm https://raw.githubusercontent.com/Obnunnv/Maui-Goomba-Virus/main/install.ps1 | iex
#>

if (-not (Get-Command python -ErrorAction SilentlyContinue) -and -not (Get-Command python3 -ErrorAction SilentlyContinue)) { Write-Error "❌ Python 3.10+ required"; exit 1 }

$pythonCmd = if (Get-Command python3) { "python3" } else { "python" }
$pyVersion = & $pythonCmd -c "import sys; print(f'{sys.version_info.major}.{sys.version_info.minor}')"
if ([version]$pyVersion -lt [version]"3.10") { Write-Error "❌ Python 3.10+ required, found $pyVersion"; exit 1 }

Write-Host "📦 Installing MGV..." -ForegroundColor Cyan
$pipCmd = if (Get-Command pip3) { "pip3" } else { "pip" }
& $pipCmd install --user maui-goomba-virus

# Add user Scripts to PATH if not already there
$userScripts = Join-Path $env:LOCALAPPDATA "Programs\Python\Python$($pyVersion)\Scripts"
if (-not ($env:PATH -split ';' | Where-Object { $_ -eq $userScripts })) {
    Write-Host "📍 Adding Python Scripts to PATH..." -ForegroundColor Cyan
    [Environment]::SetEnvironmentVariable("PATH", $env:PATH + ";$userScripts", "User")
    Write-Host "   Added to User PATH (restart PowerShell to take effect)" -ForegroundColor Yellow
}

Write-Host "`n✅ MGV installed. Run: mgv --image ~\Pictures\photo.png" -ForegroundColor Green
Write-Host "📖 Docs: https://github.com/Obnunnv/Maui-Goomba-Virus" -ForegroundColor Cyan