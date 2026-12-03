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
    $collection = & $python -B -X utf8 (Join-Path $root 'scripts/bili_collect.py') refresh 3546810354239903 --max-pages 40 2>&1
    $collectCode = $LASTEXITCODE
    $collection | Out-String | Add-Content -LiteralPath $log -Encoding utf8
    Add-Content -LiteralPath $log -Value "Collection exit $collectCode" -Encoding utf8
    if ($collectCode -notin @(0, 2)) { exit $collectCode }
    $command = Get-Command codex -ErrorAction SilentlyContinue
    $codex = if ($command) { $command.Source } else {
        'C:/Program Files/WindowsApps/OpenAI.Codex_26.1123.13983.0_x64__2p2nqsd0c76g0/app/resources/codex.exe'
    }
    if (-not (Test-Path -LiteralPath $codex -PathType Leaf)) {
        Add-Content -LiteralPath $log -Value "Codex executable unavailable" -Encoding utf8
        exit 1
    }
    $prompt = Get-Content -LiteralPath (Join-Path $root 'scripts/bili_daily_prompt.md') -Raw -Encoding utf8
    $schema = Join-Path $root 'scripts/bili_daily_schema.json'
    $result = Join-Path $local 'daily-result.json'
    if (Test-Path -LiteralPath $result) { Remove-Item -LiteralPath $result }
    & $codex exec --ignore-user-config --ephemeral --sandbox workspace-write -C $root --output-schema $schema -o $result $prompt *>> $log
    $code = $LASTEXITCODE
    if ($code -eq 0 -and (Test-Path -LiteralPath $result)) {
        $status = Get-Content -LiteralPath $result -Raw -Encoding utf8 | ConvertFrom-Json
        if ($status.status -eq 'success') { exit 0 }
    }
    Add-Content -LiteralPath $log -Value "Knowledge integration incomplete" -Encoding utf8
    exit 1
} finally {
    $lock.Dispose()
}
