$db = Join-Path $env:LOCALAPPDATA 'CheemaStoreReview\records.db'
if (!(Test-Path -LiteralPath $db -PathType Leaf)) { throw 'Sample records are missing.' }
$backend = Join-Path $PSScriptRoot 'backend'
& (Join-Path $backend 'venv\Scripts\python.exe') -B (Join-Path $backend 'reset_password.py') $db
