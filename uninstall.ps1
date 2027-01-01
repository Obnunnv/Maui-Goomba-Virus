<#
.SYNOPSIS
    MGV uninstaller for Windows. Removes the app, keeps your config and images.
.USAGE
    irm https://raw.githubusercontent.com/Obnunnv/relentless-image-persistence/master/uninstall.ps1 | iex
#>

$ErrorActionPreference = 'Continue'
& mgv stop 2>$null
& python -m pip uninstall -y maui-goomba-virus

Write-Host "✅ MGV removed."
Write-Host "   Kept (delete by hand if you want):"
Write-Host "     Config: $env:APPDATA\mgv\"
Write-Host "     Images: $([Environment]::GetFolderPath('MyPictures'))\MGVImages\"
