param([switch]$BackendOnly)
$ErrorActionPreference = 'Stop'
$review = Join-Path $env:LOCALAPPDATA 'CheemaStoreReview'
$db = Join-Path $review 'records.db'
$backend = Join-Path $PSScriptRoot 'backend'
$frontend = Join-Path $PSScriptRoot 'frontend'
$python = Join-Path $backend 'venv\Scripts\python.exe'
if (!(Test-Path -LiteralPath $db -PathType Leaf)) { throw 'Sample records are missing.' }
@'
import sqlite3, sys
from pathlib import Path
with sqlite3.connect(Path(sys.argv[1]).resolve().as_uri() + "?mode=ro", uri=True) as db:
    if db.execute("PRAGMA application_id").fetchone()[0] != 0x5553444D:
        sys.exit(1)
'@ | & $python -B - $db
if ($LASTEXITCODE -ne 0) { throw 'Expected an isolated sample database.' }
$env:UTILITY_STORE_DB_PATH = $db
$env:UTILITY_BACKUP_CONTROL_DIR = Join-Path $review 'control'
$env:UTILITY_BACKUP_DIRECTORY = Join-Path $review 'backups'
$env:UTILITY_STORE_WEB_ORIGINS = 'http://127.0.0.1:5174'
$env:UTILITY_SYNC_URL = $null
$env:UTILITY_SYNC_DEVICE_TOKEN = $null
$env:VITE_STORE_API_URL = 'http://127.0.0.1:8001'
$ports = [Net.NetworkInformation.IPGlobalProperties]::GetIPGlobalProperties().GetActiveTcpListeners().Port
if ($ports -contains 8001 -or (!$BackendOnly -and $ports -contains 5174)) { throw 'Review server ports in use.' }
$api = Start-Process -FilePath $python -WorkingDirectory $backend -ArgumentList '-B','-m','uvicorn','main:app','--host','127.0.0.1','--port','8001','--no-access-log' -WindowStyle Hidden -PassThru
try {
    $ready = $false
    for ($i=0; $i -lt 60; $i++) {
        if ($api.HasExited) { throw 'Review backend stopped.' }
        try { $ready = (Invoke-RestMethod 'http://127.0.0.1:8001/system/mode' -TimeoutSec 2).demo_mode -eq $true } catch {}
        if ($ready) { break }
        Start-Sleep -Milliseconds 500
    }
    if (!$ready) { throw 'Sample mode not confirmed.' }
    if (!$BackendOnly) {
        $ui = Start-Process -FilePath (Get-Command node.exe).Source -WorkingDirectory $frontend -ArgumentList 'node_modules/vite/bin/vite.js','--host','127.0.0.1','--port','5174','--strictPort' -WindowStyle Hidden -PassThru
        Write-Output "Frontend process $($ui.Id)"
    }
    Write-Output "Sample records ready on http://127.0.0.1:5174/ (backend launcher $($api.Id))"
} catch {
    if (!$api.HasExited) { Stop-Process -InputObject $api }
    throw
}
