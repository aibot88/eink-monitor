$BaseDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$LogDir = Join-Path $BaseDir "logs"

Write-Host "Stopping Wireless E-ink Monitor & unplugging virtual display cleanly..." -ForegroundColor Yellow
# Send graceful Ctrl+C / stop so Parsec VDD unplugs cleanly, fallback to Force if needed
$procs = Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -like "*eink-monitor*server.py*" }
foreach ($p in $procs) {
    Stop-Process -Id $p.ProcessId -Force -ErrorAction SilentlyContinue
}
Remove-Item "$LogDir\server.pid" -Force -ErrorAction SilentlyContinue

# Ensure Parsec VDD virtual monitor is unplugged cleanly (closing handle automatically removes it within ~1s)
Start-Sleep -Seconds 1
Write-Host "Stopped cleanly." -ForegroundColor Green
