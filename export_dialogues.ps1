param(
    [ValidatePattern('^[a-zA-Z0-9_][a-zA-Z0-9_.@-]*$')][string]$Server,
    [ValidatePattern('^/[a-zA-Z0-9_./-]+$')][string]$RemoteDir,
    [switch]$Docker
)
$ErrorActionPreference = 'Stop'
Push-Location $PSScriptRoot
try {
    $command = 'docker compose exec -T app python -m backend.export_dialogues'
    if ($Server) {
        if (!$RemoteDir) { throw 'Specify -RemoteDir /path/to/project' }
        $lines = & ssh -T $Server "cd '$RemoteDir' && $command"
    } elseif ($Docker -or (!$env:HISTORY_DIR -and !(Test-Path data/sessions.db))) {
        $lines = & docker compose exec -T app python -m backend.export_dialogues
    } else {
        $python = if (Test-Path .venv/Scripts/python.exe) { '.\.venv\Scripts\python.exe' } else { 'python' }
        $lines = & $python -m backend.export_dialogues
    }
    if ($LASTEXITCODE -ne 0) { throw 'Export failed. Check database and app status.' }
    $data = ($lines -join "`n") | ConvertFrom-Json
    if ($null -eq $data.sessions) { throw 'Invalid export' }
    $downloads = (New-Object -ComObject Shell.Application).NameSpace('shell:Downloads').Self.Path
    $file = Join-Path $downloads 'dialogue.json'
    [IO.File]::WriteAllText($file, ($data | ConvertTo-Json -Depth 8), [Text.UTF8Encoding]::new($false))
    Write-Output $file
} finally {
    Pop-Location
}
