param([switch]$AllowDirty)
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
$env:PYTHONIOENCODING = 'utf-8'
$python = Join-Path (Split-Path $PSScriptRoot) '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $python)) {
    throw 'Run tools/setup.ps1 first to create the project environment.'
}
$arguments = @('-B', (Join-Path $PSScriptRoot 'maintenance.py'), 'build')
if ($AllowDirty) { $arguments += '--allow-dirty' }
& $python @arguments
if ($LASTEXITCODE -ne 0) { throw 'Build failed. The existing release was preserved.' }
