$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
$env:PYTHONIOENCODING = 'utf-8'
$python = Join-Path (Split-Path $PSScriptRoot) '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $python)) {
    throw 'Run tools/setup.ps1 first to create the project environment.'
}
& $python -B (Join-Path $PSScriptRoot 'maintenance.py') test
if ($LASTEXITCODE -ne 0) { throw 'Tests failed. See the report path above.' }
