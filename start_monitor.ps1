param(
    [int]$Width = 824,
    [int]$Height = 1200,
    [int]$Port = 18770,
    [switch]$NoVirtualDisplay
)

$ErrorActionPreference = "Stop"
$BaseDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$LogDir = Join-Path $BaseDir "logs"
New-Item -ItemType Directory -Force -Path $LogDir | Out-Null

Write-Host "[1/4] Checking LAN firewall rules (TCP $Port, UDP 18771)..." -ForegroundColor Cyan
$ruleName = "EinkWirelessMonitor-LAN"
if (-not (Get-NetFirewallRule -DisplayName $ruleName -ErrorAction SilentlyContinue)) {
    try {
        New-NetFirewallRule -DisplayName $ruleName -Direction Inbound -Action Allow -Protocol TCP -LocalPort $Port -RemoteAddress LocalSubnet -Profile Private,Domain,Public | Out-Null
        New-NetFirewallRule -DisplayName "$ruleName-UDP" -Direction Inbound -Action Allow -Protocol UDP -LocalPort 18771 -RemoteAddress LocalSubnet -Profile Private,Domain,Public | Out-Null
    } catch {
        Write-Warning "Could not add firewall rule automatically: $_"
    }
}

Write-Host "[2/4] Stopping any previous eink-monitor instance..." -ForegroundColor Cyan
Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -like "*eink-monitor*server.py*" } | ForEach-Object {
    Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue
}
Start-Sleep -Milliseconds 500

Write-Host "[3/4] Starting Wireless E-ink Monitor server (${Width}x${Height}, TCP $Port)..." -ForegroundColor Cyan
$py = (Get-Command python -ErrorAction Stop).Source
$pyArgs = @("`"$BaseDir\server.py`"", "--port", "$Port", "--width", "$Width", "--height", "$Height")
if (-not $NoVirtualDisplay) {
    $pyArgs += "--virtual-display"
}
$proc = Start-Process -FilePath $py -ArgumentList $pyArgs -WorkingDirectory $BaseDir -WindowStyle Hidden -RedirectStandardOutput "$LogDir\server.out.log" -RedirectStandardError "$LogDir\server.err.log" -PassThru
$proc.Id | Set-Content "$LogDir\server.pid" -Encoding ASCII

Write-Host "[4/4] Verifying server & virtual display..." -ForegroundColor Cyan
$lanIp = (Get-NetIPAddress -AddressFamily IPv4 | Where-Object { $_.IPAddress -like "192.168.*" -and $_.InterfaceAlias -notlike "*vEthernet*" } | Select-Object -First 1 -ExpandProperty IPAddress)
if (-not $lanIp) { $lanIp = "127.0.0.1" }

$ok = $false
for ($i = 0; $i -lt 25; $i++) {
    try {
        $raw = & curl.exe --noproxy "*" -sS --max-time 2 "http://${lanIp}:${Port}/health" 2>$null
        if ($raw) {
            $resp = $raw | ConvertFrom-Json
            if ($resp.ok) {
                Write-Host "      READY! $($resp.display) ($($resp.width)x$($resp.height)) at http://${lanIp}:${Port}" -ForegroundColor Green
                Write-Host "      Web Control Panel: http://${lanIp}:${Port}/" -ForegroundColor Green
                $ok = $true
                break
            }
        }
    } catch {}
    Start-Sleep -Milliseconds 400
}
if (-not $ok) {
    Write-Warning "Server health check timed out. Inspect $LogDir\server.out.log and $LogDir\server.err.log"
}

$adb = (Get-Command adb -ErrorAction SilentlyContinue).Source
if (-not $adb -and (Test-Path "C:\platform-tools\adb.exe")) { $adb = "C:\platform-tools\adb.exe" }
if ($adb) {
    $usbDev = (& $adb devices | Select-String "\tdevice$" | Where-Object { $_ -notmatch "^emulator-" } | Select-Object -First 1)
    if ($usbDev) {
        $serial = ($usbDev.ToString() -split "\s+")[0]
        Write-Host "      Launching Wireless E-ink Monitor on USB device ($serial)..." -ForegroundColor Cyan
        & $adb -s $serial shell am start -n com.eink.monitor/.MainActivity | Out-Null
    }
}
