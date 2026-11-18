$ErrorActionPreference = 'Stop'
$serverPath = Join-Path $PSScriptRoot 'server.py'

$launcher = Get-Command py -ErrorAction SilentlyContinue
if ($launcher) {
    & $launcher.Source -3 -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)' 2>$null
    if ($LASTEXITCODE -eq 0) {
        & $launcher.Source -3 $serverPath
        exit $LASTEXITCODE
    }
}

foreach ($name in @('python3', 'python')) {
    $python = Get-Command $name -ErrorAction SilentlyContinue
    if (-not $python) { continue }
    & $python.Source -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)' 2>$null
    if ($LASTEXITCODE -eq 0) {
        & $python.Source $serverPath
        exit $LASTEXITCODE
    }
}

throw 'CitySense requires Python 3.10 or newer. Install Python 3 or add it to PATH, then run this script again.'
