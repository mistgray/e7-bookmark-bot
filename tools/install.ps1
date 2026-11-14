param([Parameter(Mandatory=$true)][string]$Build)
$ErrorActionPreference = 'Stop'
$taskRoot = Split-Path $PSScriptRoot -Parent
$taskPython = Join-Path $taskRoot '.venv\Scripts\python.exe'
& $taskPython -B (Join-Path $PSScriptRoot 'portable.py') install $Build
if ($LASTEXITCODE -ne 0) { throw '安装未完成，请查看上方原因；旧包和数据不会自动清空。' }
