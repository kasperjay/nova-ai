$ErrorActionPreference = 'Stop'
$env:PYTHONUTF8 = '1'
$novaRoot = $PSScriptRoot
$novaPython = Join-Path $novaRoot '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $novaPython)) { throw 'Nova Python environment is missing.' }
$novaLogs = Join-Path $novaRoot 'logs'
New-Item -ItemType Directory -Path $novaLogs -Force | Out-Null
$novaStamp = Get-Date -Format 'yyyyMMdd-HHmmss-fff'
Start-Process -FilePath $novaPython -ArgumentList @('-u', ('"' + (Join-Path $novaRoot 'main.py') + '"')) -WorkingDirectory $novaRoot -WindowStyle Hidden -RedirectStandardOutput (Join-Path $novaLogs "$novaStamp-output.log") -RedirectStandardError (Join-Path $novaLogs "$novaStamp-error.log")
