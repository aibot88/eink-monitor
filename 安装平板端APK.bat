@echo off
chcp 65001 >nul
set ADB=adb
where adb >nul 2>nul || set ADB=C:\platform-tools\adb.exe
echo 正在检测通过 USB 连接的墨水屏平板并安装 EinkMonitor.apk...
for /f "tokens=1,2" %%A in ('"%ADB%" devices') do (
  if "%%B"=="device" (
    echo %%A | findstr /b /c:"emulator-" >nul || (
      echo 找到设备: %%A
      "%ADB%" -s %%A install -r "%~dp0EinkMonitor.apk"
      "%ADB%" -s %%A shell am start -n com.eink.monitor/.MainActivity
    )
  )
)
echo.
pause
