$ErrorActionPreference = 'Stop'
$testsPath = Join-Path $PSScriptRoot 'tests'

$launcher = Get-Command py -ErrorAction SilentlyContinue
if ($launcher) {
    & $launcher.Source -3 -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)' 2>$null
    if ($LASTEXITCODE -eq 0) {
        & $launcher.Source -3 -m unittest discover -s $testsPath -v
        exit $LASTEXITCODE
    }
}

foreach ($name in @('python3', 'python')) {
    $python = Get-Command $name -ErrorAction SilentlyContinue
    if (-not $python) { continue }
    & $python.Source -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)' 2>$null
    if ($LASTEXITCODE -eq 0) {
        & $python.Source -m unittest discover -s $testsPath -v
        exit $LASTEXITCODE
    }
}

throw 'CitySense tests require Python 3.10 or newer. Install Python 3 or add it to PATH, then run this script again.'
