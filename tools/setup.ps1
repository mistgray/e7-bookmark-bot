param([string]$Python = 'python', [string]$Wheelhouse)
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
$env:PYTHONIOENCODING = 'utf-8'
$arguments = @('-B', (Join-Path $PSScriptRoot 'maintenance.py'), 'setup')
if ($Wheelhouse) { $arguments += @('--wheelhouse', $Wheelhouse) }
& $Python @arguments
if ($LASTEXITCODE -ne 0) { throw 'Environment setup failed. See the output above.' }
