$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$local = Join-Path $root '仅本机/bilibili'
New-Item -ItemType Directory -Path $local -Force | Out-Null
$guard = Join-Path $local 'daily.lock'
try {
    $lock = [IO.File]::Open($guard, [IO.FileMode]::OpenOrCreate, [IO.FileAccess]::ReadWrite, [IO.FileShare]::None)
} catch {
    exit 2
}
try {
    $env:PYTHONIOENCODING = 'utf-8'
    $env:THIRD_BRAIN_BILI_HOME = $local
    $log = Join-Path $local 'daily-run.log'
    $started = Get-Date -Format 'yyyy-MM-dd HH:mm:ss zzz'
    Add-Content -LiteralPath $log -Value "Started $started" -Encoding utf8
    $python = Join-Path $env:LOCALAPPDATA 'Programs/Python/Python312/python.exe'
    $collection = & $python -B -X utf8 (Join-Path $root 'scripts/bili_collect.py') refresh 3546810354239903 --max-pages 200 --daily 2>&1
    $collectCode = $LASTEXITCODE
    $collection | Out-String | Add-Content -LiteralPath $log -Encoding utf8
    Add-Content -LiteralPath $log -Value "Collection exit $collectCode" -Encoding utf8
    if ($collectCode -notin @(0, 2)) { exit $collectCode }
    $command = Get-Command codex -ErrorAction SilentlyContinue
    $codex = if ($command) { $command.Source } else {
        $app = Get-AppxPackage -Name OpenAI.Codex -ErrorAction SilentlyContinue | Select-Object -First 1
        if ($app) { Join-Path $app.InstallLocation 'app/resources/codex.exe' }
    }
    if (-not $codex -or -not (Test-Path -LiteralPath $codex -PathType Leaf)) {
        Add-Content -LiteralPath $log -Value "Codex executable unavailable" -Encoding utf8
        exit 1
    }
    $queueScript = Join-Path $root 'scripts/bili_daily_queue.py'
    $discover = & $python -B -X utf8 $queueScript discover 2>&1
    $discoverCode = $LASTEXITCODE
    $discover | Out-String | Add-Content -LiteralPath $log -Encoding utf8
    if ($discoverCode -ne 0) { exit 1 }
    $process = & $python -B -X utf8 $queueScript process --codex $codex 2>&1
    $processCode = $LASTEXITCODE
    $process | Out-String | Add-Content -LiteralPath $log -Encoding utf8
    if ($processCode -ne 0) { exit 1 }
    $queue = Get-Content -LiteralPath (Join-Path $local 'daily-queue.json') -Raw -Encoding utf8 | ConvertFrom-Json
    $pending = @($queue.queue.PSObject.Properties | Where-Object {
        $_.Value.status -in @('pending_screen', 'transcribing', 'digesting', 'reviewing', 'ready', 'pending_sync')
    }).Count
    Add-Content -LiteralPath $log -Value "Pending queue $pending" -Encoding utf8
    if ($collectCode -eq 2 -or $pending -gt 0 -or @($queue.undated_discoveries).Count -gt 0) { exit 2 }
    exit 0
} catch {
    $description = $_.Exception.GetType().Name
    if ($log) {
        Add-Content -LiteralPath $log -Value ("Daily run failed: " + $description) -Encoding utf8
    }
    exit 1
} finally {
    $lock.Dispose()
}
