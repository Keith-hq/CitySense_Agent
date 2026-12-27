param([switch]$Staff, [switch]$CourseDemo)

$ErrorActionPreference = 'Stop'
$serverPath = Join-Path $PSScriptRoot 'server.py'
if ($CourseDemo) { $env:CITYSENSE_PUBLIC_ORIGIN = '' }
if ($CourseDemo -and -not $env:CITYSENSE_DB_PATH) {
    $env:CITYSENSE_DB_PATH = Join-Path $PSScriptRoot 'instance/course/city_sense.sqlite3'
}
$env:CITYSENSE_COURSE_MODE = if ($CourseDemo) { '1' } else { '0' }
if (-not (Test-Path Env:CITYSENSE_AMAP_KEY)) {
    $env:CITYSENSE_AMAP_KEY = '8fa702bb1899b71d501b242a338ad7a1'
}
$env:CITYSENSE_COURSE_DATA = if ($CourseDemo -or (-not $Staff -and -not $env:CITYSENSE_PUBLIC_ORIGIN)) { '1' } else { '0' }
if ($CourseDemo) {
    $env:CITYSENSE_SERVICE_STUB = '1'
}

function Start-CitySenseApp {
    param([string]$Executable)

    $planner = $null
    $modelPath = Join-Path $env:LOCALAPPDATA 'CitySense\models\qwen2.5-0.5b-instruct\model.safetensors'
    if (-not (Test-Path Env:CITYSENSE_LOCAL_PLANNER) -and (Test-Path -LiteralPath $modelPath)) {
        $env:CITYSENSE_LOCAL_PLANNER = '1'
    }
    if ($env:CITYSENSE_LOCAL_PLANNER -eq '1') {
        $plannerPort = if ($env:CITYSENSE_PLANNER_PORT) { [int]$env:CITYSENSE_PLANNER_PORT } else { 8092 }
        $listener = Get-NetTCPConnection -LocalAddress 127.0.0.1 -LocalPort $plannerPort -State Listen -ErrorAction SilentlyContinue
        if (-not $listener) {
            $plannerPath = Join-Path $PSScriptRoot 'planner_runtime.py'
            $plannerLog = Join-Path $env:TEMP ("citysense-planner-" + [guid]::NewGuid().ToString('N'))
            $planner = Start-Process -FilePath $Executable -ArgumentList '-u', ('"{0}"' -f $plannerPath), '--port', $plannerPort `
                -WindowStyle Hidden -RedirectStandardOutput "$plannerLog.out" -RedirectStandardError "$plannerLog.err" -PassThru
            Write-Host "Local planner log: $plannerLog.err"
        }
    }
    Push-Location -LiteralPath $PSScriptRoot
    try {
        & $Executable $serverPath
        $script:citySenseExitCode = $LASTEXITCODE
    } finally {
        Pop-Location
        if ($planner -and -not $planner.HasExited) { Stop-Process -InputObject $planner }
    }
}

$launcher = Get-Command py -ErrorAction SilentlyContinue
if ($launcher) {
    $cityPythonPath = & $launcher.Source -3 -c 'import sys; print(sys.executable) if sys.version_info >= (3, 10) else sys.exit(1)' 2>$null
    if ($LASTEXITCODE -eq 0) {
        Start-CitySenseApp $cityPythonPath
        exit $script:citySenseExitCode
    }
}

foreach ($name in @('python3', 'python')) {
    $python = Get-Command $name -ErrorAction SilentlyContinue
    if (-not $python) { continue }
    & $python.Source -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)' 2>$null
    if ($LASTEXITCODE -eq 0) {
        Start-CitySenseApp $python.Source
        exit $script:citySenseExitCode
    }
}

$pythonPaths = @(
    (Join-Path $env:USERPROFILE 'anaconda3\python.exe'),
    (Join-Path $env:USERPROFILE 'miniconda3\python.exe'),
    (Join-Path $env:LOCALAPPDATA 'Programs\Python\Python313\python.exe'),
    (Join-Path $env:LOCALAPPDATA 'Programs\Python\Python312\python.exe'),
    (Join-Path $env:LOCALAPPDATA 'Programs\Python\Python311\python.exe'),
    (Join-Path $env:LOCALAPPDATA 'Programs\Python\Python310\python.exe'),
    'C:\ProgramData\anaconda3\python.exe',
    'C:\ProgramData\miniconda3\python.exe'
) | Select-Object -Unique

foreach ($pythonPath in $pythonPaths) {
    if (-not (Test-Path -LiteralPath $pythonPath)) { continue }
    & $pythonPath -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)' 2>$null
    if ($LASTEXITCODE -eq 0) {
        Start-CitySenseApp $pythonPath
        exit $script:citySenseExitCode
    }
}

throw 'CitySense requires Python 3.10 or newer. Install Python 3 or add it to PATH, then run this script again.'
