$ErrorActionPreference = 'SilentlyContinue'
$proj  = 'C:\Dev\mai_svalka'
$flag  = Join-Path $proj 'scraper\.state\.net_offline'
$stamp = Join-Path $proj 'scraper\.state\.last_auto_restart'
$log   = Join-Path $proj 'scraper\.state\auto_recover.log'

function Write-Log($msg) {
    "$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss') | $msg" | Add-Content -Path $log -Encoding UTF8
}

function Test-TgOnline {
    try {
        $tcp = New-Object System.Net.Sockets.TcpClient
        $ar  = $tcp.BeginConnect('149.154.167.51', 443, $null, $null)
        $ok  = $ar.AsyncWaitHandle.WaitOne(3000, $false)
        if ($ok) { $tcp.EndConnect($ar) }
        $tcp.Close()
        return $ok
    } catch {
        return $false
    }
}

Set-Location $proj
docker info *> $null
if ($LASTEXITCODE -ne 0) { exit 0 }

if (-not (Test-TgOnline)) {
    if (-not (Test-Path $flag)) {
        New-Item -ItemType File -Path $flag -Force | Out-Null
        Write-Log "Нет связи с Telegram — жду восстановления"
    }
    exit 0
}

$needRestart = $false
$reason = ""

if (Test-Path $flag) {
    Remove-Item $flag -Force
    $needRestart = $true
    $reason = "интернет восстановился"
} else {
    $stuck = docker compose logs --since 2m scraper 2>&1 | Select-String -SimpleMatch "Cannot send requests while disconnected"
    if ($stuck) {
        $needRestart = $true
        $reason = "в логах scraper найден обрыв сокета Telethon"
    }
}

if ($needRestart) {
    if (Test-Path $stamp) {
        if (((Get-Date) - (Get-Item $stamp).LastWriteTime).TotalSeconds -lt 180) { exit 0 }
    }
    Start-Sleep -Seconds 10
    if (-not (Test-TgOnline)) { exit 0 }
    Set-Content -Path $stamp -Value (Get-Date -Format o)
    Write-Log "Автоперезапуск scraper и bot ($reason)"
    docker compose restart scraper bot *> $null
}
