param([Parameter(Mandatory=$true)][string]$Build)
$ErrorActionPreference = 'Stop'
$taskRoot = Split-Path $PSScriptRoot -Parent
$taskPython = Join-Path $taskRoot '.venv\Scripts\python.exe'
& $taskPython -B (Join-Path $PSScriptRoot 'portable.py') install $Build
if ($LASTEXITCODE -ne 0) { throw 'Installation did not complete. See the error above; old files are retained.' }
