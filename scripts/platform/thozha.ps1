$ErrorActionPreference = 'Stop'
$ThozhaRoot = Split-Path (Split-Path $PSScriptRoot -Parent) -Parent
$ThozhaPython = Join-Path $ThozhaRoot 'openjarvis\.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $ThozhaPython)) {
    $ThozhaPython = (Get-Command python -ErrorAction Stop).Source
}
& $ThozhaPython (Join-Path $PSScriptRoot 'thozha.py') @args
exit $LASTEXITCODE
