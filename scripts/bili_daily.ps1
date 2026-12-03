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
    $codex = (Get-Command codex -ErrorAction Stop).Source
    $prompt = Get-Content -LiteralPath (Join-Path $root 'scripts/bili_daily_prompt.md') -Raw -Encoding utf8
    $log = Join-Path $local 'daily-run.log'
    $started = Get-Date -Format 'yyyy-MM-dd HH:mm:ss zzz'
    Add-Content -LiteralPath $log -Value "Started $started" -Encoding utf8
    & $codex exec --ignore-user-config --ephemeral --sandbox workspace-write -C $root $prompt *>> $log
    $code = $LASTEXITCODE
    Add-Content -LiteralPath $log -Value "Exit $code" -Encoding utf8
    exit $code
} finally {
    $lock.Dispose()
}
