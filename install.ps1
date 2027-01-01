<# One-command Windows installer. Runtime and Python are private to MGV. #>
$ErrorActionPreference = 'Stop'
$owner = 'Obnunnv'
$repository = 'Maui-Goomba-Virus'
$branch = 'master'
$sourceUrl = "https://github.com/$owner/$repository/archive/refs/heads/$branch.zip"
$appHome = Join-Path $env:LOCALAPPDATA 'MGV'
$binDir = Join-Path $appHome 'bin'
$tempDir = Join-Path ([IO.Path]::GetTempPath()) ("mgv-install-" + [guid]::NewGuid().ToString('N'))

try {
    $architecture = $env:PROCESSOR_ARCHITECTURE
    if ($env:PROCESSOR_ARCHITEW6432) { $architecture = $env:PROCESSOR_ARCHITEW6432 }
    if ($architecture -notin @('AMD64', 'ARM64')) {
        throw "Unsupported CPU architecture: $architecture. MGV supports Windows x64 and ARM64."
    }

    New-Item -ItemType Directory -Force -Path $appHome, $binDir, $tempDir | Out-Null
    $oldMgv = Join-Path $binDir 'mgv.exe'
    if (Test-Path -LiteralPath $oldMgv) { & $oldMgv stop 2>$null | Out-Null }

    $archive = Join-Path $tempDir 'mgv.zip'
    $unpack = Join-Path $tempDir 'unpack'
    New-Item -ItemType Directory -Force -Path $unpack | Out-Null
    Write-Host "Downloading MGV source from $owner/$repository@$branch..." -ForegroundColor Cyan
    Invoke-WebRequest -Uri $sourceUrl -OutFile $archive -TimeoutSec 180
    Expand-Archive -LiteralPath $archive -DestinationPath $unpack -Force
    $source = Get-ChildItem -LiteralPath $unpack -Directory | Select-Object -First 1
    if (-not $source -or -not (Test-Path -LiteralPath (Join-Path $source.FullName 'pyproject.toml'))) {
        throw 'The downloaded MGV source archive did not contain pyproject.toml.'
    }

    if (-not (Test-Path -LiteralPath (Join-Path $binDir 'uv.exe'))) {
        Write-Host 'Installing a private Python runtime manager...' -ForegroundColor Cyan
        $env:UV_INSTALL_DIR = $binDir
        $env:UV_NO_MODIFY_PATH = '1'
        Invoke-RestMethod 'https://astral.sh/uv/install.ps1' | Invoke-Expression
    }
    $uv = Join-Path $binDir 'uv.exe'
    if (-not (Test-Path -LiteralPath $uv)) { throw "uv did not install into $binDir." }
    $env:UV_PYTHON_INSTALL_DIR = Join-Path $appHome 'python'
    $env:UV_MANAGED_PYTHON = '1'
    $env:UV_TOOL_DIR = Join-Path $appHome 'tools'
    $env:UV_TOOL_BIN_DIR = $binDir
    $env:UV_CACHE_DIR = Join-Path $appHome 'cache'

    Write-Host 'Installing MGV and its isolated Python runtime...' -ForegroundColor Cyan
    & $uv python install 3.12 --install-dir $env:UV_PYTHON_INSTALL_DIR
    if ($LASTEXITCODE -ne 0) { throw 'Could not install the private Python runtime.' }
    & $uv tool install --python 3.12 --force $source.FullName
    if ($LASTEXITCODE -ne 0) { throw 'Could not install MGV.' }

    $userPath = [Environment]::GetEnvironmentVariable('Path', 'User')
    $pathParts = @($userPath -split ';' | Where-Object { $_ -and $_.TrimEnd('\') -ine $binDir.TrimEnd('\') })
    [Environment]::SetEnvironmentVariable('Path', ((@($binDir) + $pathParts) -join ';'), 'User')
    if (-not ($env:Path -split ';' | Where-Object { $_.TrimEnd('\') -ieq $binDir.TrimEnd('\') })) {
        $env:Path = "$binDir;$env:Path"
    }

    $mgv = Join-Path $binDir 'mgv.exe'
    & $mgv start
    if ($LASTEXITCODE -ne 0) { throw 'MGV installed, but the background process did not start.' }
    $runKey = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Run'
    New-Item -Path $runKey -Force | Out-Null
    $powerShell = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
    $escapedMgv = $mgv.Replace("'", "''")
    $startupCommand = '"{0}" -NoLogo -NoProfile -NonInteractive -WindowStyle Hidden -Command "& ''{1}'' start --visual-only"' -f $powerShell, $escapedMgv
    New-ItemProperty -Path $runKey -Name 'MGV' -Value $startupCommand -PropertyType String -Force | Out-Null
    & $mgv status
    Write-Host 'MGV installed. It starts visually at sign-in. Use mgv, mgv stop, mgv status, or mgv uninstall.' -ForegroundColor Green
}
catch {
    throw "MGV install failed: $($_.Exception.Message) Run the installer again to retry."
}
finally {
    Remove-Item -LiteralPath $tempDir -Recurse -Force -ErrorAction SilentlyContinue
}
