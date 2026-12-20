# EinkMonitor — 跨平台无线墨水副屏（Windows + macOS → 老旧安卓墨水屏平板）

将老旧低配的 Android 4.0.4+ 墨水屏平板（如海尔 TopSir H9 / 文石 Onyx i.MX6 等）变成 **Windows 与 Apple Silicon Mac 通用的无线触控墨水副屏**。

专为电子墨水屏特性从底层重写，解决普通无线副屏（spacedesk / VNC / Deskreen）在老旧墨水屏上**装不上、滚动残影重、鼠标拖尾糊、文字缩放发虚**四大痛点。

---

## 核心特性

- **跨平台通用架构（Windows 11 / 10 + Apple Silicon M1/M2/M3/M4 macOS）**
  - 一套 Python 核心引擎 + 极薄的平台捕获插件（`backends/win_backend.py` & `backends/mac_backend.py`）
  - **零配置局域网自动发现（UDP 18771）**：Windows 与 Mac 局域网广播自身主机名与副屏尺寸，平板端一键切换主机，无需手动输 IP
  - **随启随挂虚拟扩展屏**：Windows 支持调用 Parsec Virtual Display Adapter 自动挂载 `824×1200` / `1200×824` 虚拟副屏、退出自动卸载；macOS 支持内置 `CGVirtualDisplay`（HiDPI 2×）或配合 BetterDisplay
- **90% 整页翻页（告别滚动残影）**
  - **翻页静默锁帧（Freeze & Snap）**：触发翻页后 240ms 静默丢弃应用平滑滚动动画帧，停稳后一次性下发 16 级高清帧（并下发 `X-Wave: regal` 硬件无闪波形）
  - **视觉闭环 90% 自动校准**：比对翻页前后帧行特征自动测算不同软件滚轮步长，动态收敛至 **90%**（顶部保留约 10% / 2~3 行上下文重叠，并可选绘制右侧接续参考线；支持 80% / 85% / 90% / 95% 调节）
  - **四重翻页触发**：平板物理翻页/音量键、手指上下/左右划屏、鼠标在副屏区域轻拨滚轮（仅拦截副屏，主屏零影响）、电脑全局快捷键 `Ctrl+Alt+PageUp/Down`
- **零轨迹鼠标防残影（默认：移动隐身 · 停稳瞬显）**
  - 抓屏层原生不含系统指针；鼠标在副屏内移动时 **0 帧发送、0 拖尾残影**，停稳 0.28s 后单次 32×32 小补丁精确定位，离开副屏自动擦除（也支持「完全隐藏」与「实时跟随」）
- **双平台触控 + 汉王电磁笔 + 中文输入**
  - 手指轻点 = 左键单击（点完自动还原电脑主屏光标），长按 0.5s = 右键菜单，划屏 = 90% 整页翻页
  - 精准识别 `hanvon_tp` 汉王电磁笔：默认「手指划屏翻页 + 电磁笔直通拖拽划词/批注」并行不冲突，支持防手掌误触开关；笔尾键（214）一键触发硬件全刷
  - 持久化 `POST /input_stream`（NDJSON + `TCP_NODELAY`）降低拖拽延迟；支持调用平板拼音/手写键盘向电脑直接粘贴 UTF-8 中文（Windows `Ctrl+V` / macOS `Cmd+V`）
- **TopSir H9 / Onyx i.MX6 硬件级 EPDC 驱动（41KB 原生 Android 4.0.4 APK）**
  - 反射接管硬件 `REAGL(3)`、`setWaveformAndScheme(4)` 真 A2 锁、`addUpdateRegion`、`onDraw` 落帧后 `GC16(98)` 真全刷
  - 调用官方 `hide_status_bar / show_status_bar` 隐藏 48px 黑底系统顶栏（切后台/退出自动恢复），配合 `drawBitmap(0, 0)` 实现 **1:1 物理像素点对点零缩放直贴**
  - 全局坐标对齐 Bayer 4×4 矩阵 + `np.packbits` 1-bit 极速 PNG 编码 + 边缘保留文字加黑算法

---

## 快速开始

### 1. macOS（M1 / M2 / M3 / M4）端

```bash
git clone https://github.com/aibot88/eink-monitor.git
cd eink-monitor
chmod +x start_mac.sh
./start_mac.sh              # 默认 824x1200 竖屏（HiDPI 2×）
# ./start_mac.sh 1200 824   # 横屏模式
```

- 如果偏好用 **BetterDisplay** 手动管理虚拟屏，运行：
  ```bash
  NO_VIRTUAL=1 ./start_mac.sh
  ```
- 首次运行请在「系统设置 → 隐私与安全性」为终端授予 **录屏权限**（如需副屏滚轮自动转 90% 翻页和触控注入，再授予 **辅助功能** 权限）。
- 网页控制台：`http://<Mac局域网IP>:18770/`；无线下载平板 APK：`http://<Mac局域网IP>:18770/apk`。

### 2. Windows 11 / 10 端

```powershell
git clone https://github.com/aibot88/eink-monitor.git
cd eink-monitor
pip install -r requirements-win.txt
```

- 双击 **`启动无线墨水副屏(竖屏).bat`**（`824×1200`）或 **`启动无线墨水副屏(横屏).bat`**（`1200×824`）即可自动挂载虚拟副屏并启动服务；
- 双击 **`停止无线墨水副屏.bat`** 干净退出并自动卸载虚拟屏（不留幽灵显示器）；
- *(虚拟副屏可选依赖：若本机已安装 Parsec Virtual Display Adapter，会自动即插即用；如未安装，也可先在系统自带副屏上加 `-NoVirtualDisplay` 直接使用，或安装开源 [Virtual-Display-Driver](https://github.com/VirtualDrivers/Virtual-Display-Driver)。)*

### 3. 平板端安装（Android 4.0.4 / API 15+）

- **方式 A（免插线）**：电脑启动服务端后，在平板浏览器访问 `http://<电脑IP>:18770/apk` 下载安装 `EinkMonitor.apk`。
- **方式 B（USB 安装）**：连接 USB 调试后运行 `adb install -r EinkMonitor.apk`（Windows 可直接双击 `安装平板端APK.bat`）。
- 打开平板上的 **「无线墨水副屏」**，局域网会自动发现并连接 Windows / Mac 主机；**双指轻点屏幕 / 按机身菜单键 / 点右下角 `≡`** 可随时呼出控制中心切换主机、旋转横竖屏、调整 90% 翻页比例与墨水屏刷新模式。

---

## 目录结构

```text
eink-monitor/
├── server.py                   # 跨平台主服务（HTTP/1.1 增量流 :18770 + UDP 自动发现 :18771 + /input_stream + /apk）
├── eink_pipeline.py            # 跨平台墨水屏渲染引擎（全局对齐 Bayer、边缘加黑、90% 静默锁帧与视觉校准、零轨迹光标）
├── backends/
│   ├── base.py                 # 平台无关统一接口
│   ├── win_backend.py          # Windows 适配（Parsec VDD 虚拟屏、SendInput、WH_MOUSE_LL 副屏滚轮拦截）
│   ├── mac_backend.py          # macOS 适配（CGVirtualDisplay HiDPI、CoreGraphics 像素滚轮/触控、CGEventTap）
│   └── fallback_mss.py         # 通用纯 mss 兜底后端
├── android_client/
│   ├── AndroidManifest.xml     # Android 4.0.4 (API 15) 清单
│   ├── build_apk.sh            # 一键编译打包脚本（aapt + javac 1.7 + dalvik-exchange + apksigner v1）
│   └── src/com/eink/monitor/
│       ├── TopSirHardware.java # TopSir H9 / Onyx i.MX6 硬件 EPDC / 隐藏顶栏 / 汉王笔驱动层
│       └── MainActivity.java   # 原生 1:1 渲染视图、UDP 自动发现、手势状态机与 InputStreamClient
├── EinkMonitor.apk             # 预编译 41KB Android 4.0.4+ 原生安装包
├── start_mac.sh                # macOS 一键启动脚本
├── start_monitor.ps1           # Windows 启动脚本
├── stop_monitor.ps1            # Windows 停止脚本
└── requirements-{win,mac}.txt  # Python 依赖清单
```

## 从源码重新编译平板 APK（Ubuntu / WSL2）

```bash
sudo apt-get install -y openjdk-11-jdk-headless aapt dalvik-exchange apksigner zipalign libandroid-23-java python3-pil
chmod +x android_client/build_apk.sh
./android_client/build_apk.sh
```

## License

MIT License
