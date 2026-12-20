$BaseDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$LogDir = Join-Path $BaseDir "logs"

Write-Host "Stopping Wireless E-ink Monitor & unplugging virtual displays cleanly..." -ForegroundColor Yellow
$procs = Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -like "*eink-monitor*server.py*" }
foreach ($p in $procs) {
    Stop-Process -Id $p.ProcessId -Force -ErrorAction SilentlyContinue
}
Remove-Item "$LogDir\server.pid" -Force -ErrorAction SilentlyContinue

# Unplug any lingering Parsec virtual displays via IOCTL_REMOVE (indices 0..7) so zero ghost monitors remain
$py = (Get-Command python -ErrorAction SilentlyContinue).Source
if ($py) {
    & $py -c "
import sys
sys.path.insert(0, r'$BaseDir')
from backends.win_backend import ParsecVddManager
m = ParsecVddManager()
fh = m._open_handle()
if fh:
    m.handle = fh
    for idx in range(8):
        rem = bytes([(idx >> 8) & 0xFF, idx & 0xFF])
        m._ioctl(m.IOCTL_REMOVE, rem)
    m._ioctl(m.IOCTL_UPDATE)
    import ctypes
    ctypes.WinDLL('kernel32').CloseHandle(ctypes.c_void_p(fh))
" 2>$null
}
Start-Sleep -Milliseconds 500
Write-Host "Stopped cleanly." -ForegroundColor Green
