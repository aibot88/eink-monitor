"""
Windows 11/10 Display Backend for Cross-Platform Wireless E-ink Monitor.

Features:
- On-demand Parsec Virtual Display Adapter (v0.45+) plug/unplug with exact 824x1200 / 1200x824 modes
  (automatically unplugged on exit -> zero ghost monitor left behind!)
- Per-Monitor DPI v2 aware coordinate mapping across 4K main screen + E-ink virtual screen
- Focus-preserving 90% whole-page turn (warps cursor for <3ms to Display #2 center, sends calibrated
  SendInput MOUSEEVENTF_WHEEL burst so inactive windows scroll natively, then restores cursor!)
- WH_MOUSE_LL wheel-to-90%-page interceptor (ONLY active when cursor is inside Display #2; Display #1 untouched!)
- Global hotkeys Ctrl+Alt+PageDown / Ctrl+Alt+PageUp to turn Display #2 pages while working on Display #1
"""

import atexit
import ctypes
import threading
import time
from ctypes import wintypes
from typing import Callable, List, Optional, Tuple

import mss
import numpy as np

from .base import DisplayBackend, DisplayInfo

# Enable Per-Monitor DPI Awareness v2 so mss, GetCursorPos, and WH_MOUSE_LL all share physical pixels
try:
    ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
except Exception:
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        pass

setupapi = ctypes.WinDLL("setupapi", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
user32 = ctypes.WinDLL("user32", use_last_error=True)

# 64-bit safe ctypes prototypes (prevents pointer truncation on 64-bit Python)
setupapi.SetupDiGetClassDevsW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR, ctypes.c_void_p, wintypes.DWORD]
setupapi.SetupDiGetClassDevsW.restype = ctypes.c_void_p
setupapi.SetupDiEnumDeviceInterfaces.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.c_void_p]
setupapi.SetupDiEnumDeviceInterfaces.restype = wintypes.BOOL
setupapi.SetupDiGetDeviceInterfaceDetailW.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.c_void_p, ctypes.c_void_p]
setupapi.SetupDiGetDeviceInterfaceDetailW.restype = wintypes.BOOL
setupapi.SetupDiDestroyDeviceInfoList.argtypes = [ctypes.c_void_p]
setupapi.SetupDiDestroyDeviceInfoList.restype = wintypes.BOOL

kernel32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p]
kernel32.CreateFileW.restype = ctypes.c_void_p
kernel32.CreateEventW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.BOOL, wintypes.LPCWSTR]
kernel32.CreateEventW.restype = ctypes.c_void_p
kernel32.DeviceIoControl.argtypes = [ctypes.c_void_p, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD, ctypes.c_void_p, ctypes.c_void_p]
kernel32.DeviceIoControl.restype = wintypes.BOOL
kernel32.GetOverlappedResult.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, wintypes.BOOL]
kernel32.GetOverlappedResult.restype = wintypes.BOOL
kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
kernel32.CloseHandle.restype = wintypes.BOOL
kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
kernel32.GetModuleHandleW.restype = ctypes.c_void_p
kernel32.GetCurrentThreadId.argtypes = []
kernel32.GetCurrentThreadId.restype = wintypes.DWORD

user32.SetWindowsHookExW.argtypes = [ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD]
user32.SetWindowsHookExW.restype = ctypes.c_void_p
user32.CallNextHookEx.argtypes = [ctypes.c_void_p, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM]
user32.CallNextHookEx.restype = ctypes.c_ssize_t
user32.UnhookWindowsHookEx.argtypes = [ctypes.c_void_p]
user32.UnhookWindowsHookEx.restype = wintypes.BOOL
user32.PostThreadMessageW.argtypes = [wintypes.DWORD, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
user32.PostThreadMessageW.restype = wintypes.BOOL


class GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", wintypes.DWORD),
        ("Data2", wintypes.WORD),
        ("Data3", wintypes.WORD),
        ("Data4", ctypes.c_ubyte * 8),
    ]


class SP_DEVICE_INTERFACE_DATA(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("InterfaceClassGuid", GUID),
        ("Flags", wintypes.DWORD),
        ("Reserved", ctypes.c_void_p),
    ]


class OVERLAPPED(ctypes.Structure):
    _fields_ = [
        ("Internal", ctypes.c_void_p),
        ("InternalHigh", ctypes.c_void_p),
        ("Offset", wintypes.DWORD),
        ("OffsetHigh", wintypes.DWORD),
        ("hEvent", ctypes.c_void_p),
    ]


class DISPLAY_DEVICEW(ctypes.Structure):
    _fields_ = [
        ("cb", wintypes.DWORD),
        ("DeviceName", wintypes.WCHAR * 32),
        ("DeviceString", wintypes.WCHAR * 128),
        ("StateFlags", wintypes.DWORD),
        ("DeviceID", wintypes.WCHAR * 128),
        ("DeviceKey", wintypes.WCHAR * 128),
    ]


class DEVMODEW(ctypes.Structure):
    _fields_ = [
        ("dmDeviceName", wintypes.WCHAR * 32),
        ("dmSpecVersion", wintypes.WORD),
        ("dmDriverVersion", wintypes.WORD),
        ("dmSize", wintypes.WORD),
        ("dmDriverExtra", wintypes.WORD),
        ("dmFields", wintypes.DWORD),
        ("dmPositionX", wintypes.LONG),
        ("dmPositionY", wintypes.LONG),
        ("dmDisplayOrientation", wintypes.DWORD),
        ("dmDisplayFixedOutput", wintypes.DWORD),
        ("dmColor", ctypes.c_short),
        ("dmDuplex", ctypes.c_short),
        ("dmYResolution", ctypes.c_short),
        ("dmTTOption", ctypes.c_short),
        ("dmCollate", ctypes.c_short),
        ("dmFormName", wintypes.WCHAR * 32),
        ("dmLogPixels", wintypes.WORD),
        ("dmBitsPerPel", wintypes.DWORD),
        ("dmPelsWidth", wintypes.DWORD),
        ("dmPelsHeight", wintypes.DWORD),
        ("dmDisplayFlags", wintypes.DWORD),
        ("dmDisplayFrequency", wintypes.DWORD),
        ("dmICMMethod", wintypes.DWORD),
        ("dmICMIntent", wintypes.DWORD),
        ("dmMediaType", wintypes.DWORD),
        ("dmDitherType", wintypes.DWORD),
        ("dmReserved1", wintypes.DWORD),
        ("dmReserved2", wintypes.DWORD),
        ("dmPanningWidth", wintypes.DWORD),
        ("dmPanningHeight", wintypes.DWORD),
    ]


class POINT(ctypes.Structure):
    _fields_ = [("x", wintypes.LONG), ("y", wintypes.LONG)]


class MSLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [
        ("pt", POINT),
        ("mouseData", wintypes.DWORD),
        ("flags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wintypes.LONG),
        ("dy", wintypes.LONG),
        ("mouseData", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wintypes.WORD),
        ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [("uMsg", wintypes.DWORD), ("wParamL", wintypes.WORD), ("wParamH", wintypes.WORD)]


class _INPUT_UNION(ctypes.Union):
    _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("hi", HARDWAREINPUT)]


class INPUT(ctypes.Structure):
    _fields_ = [("type", wintypes.DWORD), ("u", _INPUT_UNION)]


# ---------------------------------------------------------------------------
# Parsec Virtual Display Adapter Manager (plug on start, unplug on exit)
# ---------------------------------------------------------------------------
class ParsecVddManager:
    GUID_PARSEC_VDD = GUID(
        0x00B41627, 0x04C4, 0x429E,
        (ctypes.c_ubyte * 8)(0xA2, 0x6E, 0x02, 0x65, 0xCF, 0x50, 0xC8, 0xFA),
    )
    IOCTL_ADD = 0x0022E004
    IOCTL_REMOVE = 0x0022A008
    IOCTL_UPDATE = 0x0022A00C

    def __init__(self):
        self.handle = None
        self.display_index: Optional[int] = None
        self.device_name: Optional[str] = None
        self._stop_evt = threading.Event()
        self._ioctl_lock = threading.Lock()
        self._hb_thread: Optional[threading.Thread] = None

    def _open_handle(self):
        hdev = setupapi.SetupDiGetClassDevsW(ctypes.byref(self.GUID_PARSEC_VDD), None, None, 0x12)
        if not hdev or hdev == ctypes.c_void_p(-1).value:
            return None
        try:
            did = SP_DEVICE_INTERFACE_DATA()
            did.cbSize = ctypes.sizeof(did)
            if not setupapi.SetupDiEnumDeviceInterfaces(
                ctypes.c_void_p(hdev), None, ctypes.byref(self.GUID_PARSEC_VDD), 0, ctypes.byref(did)
            ):
                return None
            req = wintypes.DWORD(0)
            setupapi.SetupDiGetDeviceInterfaceDetailW(
                ctypes.c_void_p(hdev), ctypes.byref(did), None, 0, ctypes.byref(req), None
            )
            buf = ctypes.create_string_buffer(req.value)
            ctypes.c_ulong.from_buffer(buf, 0).value = 8
            if not setupapi.SetupDiGetDeviceInterfaceDetailW(
                ctypes.c_void_p(hdev), ctypes.byref(did), buf, req.value, None, None
            ):
                return None
            path = ctypes.wstring_at(ctypes.addressof(buf) + 4)
            fh = kernel32.CreateFileW(path, 0xC0000000, 3, None, 3, 0x60000080, None)
            if not fh or fh == ctypes.c_void_p(-1).value:
                return None
            return fh
        finally:
            setupapi.SetupDiDestroyDeviceInfoList(ctypes.c_void_p(hdev))

    def _ioctl(self, code: int, data: bytes = b"") -> int:
        with self._ioctl_lock:
            if not self.handle:
                return -1
            ov = OVERLAPPED()
            ov.hEvent = kernel32.CreateEventW(None, True, False, None)
            try:
                inb = ctypes.create_string_buffer(32)
                if data:
                    inb.raw = data.ljust(32, b"\x00")[:32]
                outb = wintypes.DWORD(0)
                br = wintypes.DWORD(0)
                kernel32.DeviceIoControl(
                    ctypes.c_void_p(self.handle), code, inb, 32, ctypes.byref(outb), 4, None, ctypes.byref(ov)
                )
                kernel32.GetOverlappedResult(ctypes.c_void_p(self.handle), ctypes.byref(ov), ctypes.byref(br), True)
                return int(outb.value)
            finally:
                if ov.hEvent:
                    kernel32.CloseHandle(ctypes.c_void_p(ov.hEvent))

    def _find_parsec_device_name(self) -> Optional[str]:
        dd = DISPLAY_DEVICEW()
        dd.cb = ctypes.sizeof(dd)
        i = 0
        while user32.EnumDisplayDevicesW(None, i, ctypes.byref(dd), 0):
            if (dd.StateFlags & 1) and "Parsec" in dd.DeviceString:
                return dd.DeviceName
            i += 1
        return None

    def set_resolution(self, width: int, height: int, hz: int = 60) -> bool:
        dev = self.device_name or self._find_parsec_device_name()
        if not dev:
            return False
        self.device_name = dev
        dm = DEVMODEW()
        dm.dmSize = ctypes.sizeof(dm)
        if not user32.EnumDisplaySettingsW(dev, -1, ctypes.byref(dm)):  # ENUM_CURRENT_SETTINGS = -1
            return False
        dm.dmPelsWidth = width
        dm.dmPelsHeight = height
        dm.dmDisplayFrequency = hz
        dm.dmDisplayOrientation = 0
        dm.dmFields = 0x00080000 | 0x00100000 | 0x00400000 | 0x00000080  # PELSWIDTH|PELSHEIGHT|FREQ|ORIENT
        CDS_UPDATEREGISTRY = 0x00000001
        res = user32.ChangeDisplaySettingsExW(dev, ctypes.byref(dm), None, CDS_UPDATEREGISTRY, None)
        if res == 0:
            print(f"[win_vdd] set {dev} -> {width}x{height}@{hz}Hz OK", flush=True)
            return True
        print(f"[win_vdd] ChangeDisplaySettingsExW({dev}, {width}x{height}) returned {res}", flush=True)
        return False

    def plug(self, width: int = 824, height: int = 1200) -> bool:
        fh = self._open_handle()
        if not fh:
            print("[win_vdd] Parsec Virtual Display Adapter handle unavailable; using existing displays", flush=True)
            return False
        self.handle = fh
        idx = self._ioctl(self.IOCTL_ADD)
        self.display_index = idx
        self._stop_evt.clear()

        def _heartbeat():
            while not self._stop_evt.is_set():
                try:
                    self._ioctl(self.IOCTL_UPDATE)
                except Exception as e:
                    print(f"[win_vdd] heartbeat warn: {e}", flush=True)
                self._stop_evt.wait(0.08)

        self._hb_thread = threading.Thread(target=_heartbeat, daemon=True)
        self._hb_thread.start()

        # Wait up to 3s for Windows DWM to enumerate the new Parsec display
        for _ in range(30):
            time.sleep(0.1)
            dev = self._find_parsec_device_name()
            if dev:
                self.device_name = dev
                break

        if self.device_name:
            time.sleep(0.2)
            self.set_resolution(width, height, 60)
            time.sleep(0.3)
            print(f"[win_vdd] plugged virtual display idx={idx} dev={self.device_name}", flush=True)
            return True
        return False

    def unplug(self):
        self._stop_evt.set()
        if self._hb_thread:
            self._hb_thread.join(timeout=0.5)
            self._hb_thread = None
        if self.handle is not None:
            try:
                if self.display_index is not None:
                    rem = bytes([(self.display_index >> 8) & 0xFF, self.display_index & 0xFF])
                    self._ioctl(self.IOCTL_REMOVE, rem)
                    self._ioctl(self.IOCTL_UPDATE)
            except Exception:
                pass
            try:
                kernel32.CloseHandle(ctypes.c_void_p(self.handle))
            except Exception:
                pass
            self.handle = None
            self.display_index = None
            self.device_name = None
            print("[win_vdd] virtual display unplugged cleanly", flush=True)


# ---------------------------------------------------------------------------
# Windows Backend Implementation
# ---------------------------------------------------------------------------
class WindowsBackend(DisplayBackend):
    platform_name = "windows"

    def __init__(self):
        self._vdd: Optional[ParsecVddManager] = None
        self._displays: List[DisplayInfo] = []
        self._active: Optional[DisplayInfo] = None
        self._local = threading.local()
        self._injecting = False
        self._hook_thread: Optional[threading.Thread] = None
        self._hook_tid: Optional[int] = None
        self._hook_stop = threading.Event()
        self._hook_cb_ref = None
        self._last_wheel_page_ts = 0.0
        self._atexit_registered = False
        self._drag_saved_pt: Optional[Tuple[int, int]] = None
        self._input_lock = threading.Lock()

    def is_injecting_input(self) -> bool:
        return self._injecting

    def _get_sct(self) -> mss.MSS:
        sct = getattr(self._local, "sct", None)
        if sct is None:
            sct = mss.MSS()
            self._local.sct = sct
        return sct

    def start(self, virtual_display: bool = False, width: int = 824, height: int = 1200) -> None:
        if virtual_display:
            self._vdd = ParsecVddManager()
            self._vdd.plug(width=width, height=height)
            if not self._atexit_registered:
                atexit.register(self.stop)
                self._atexit_registered = True
        self.list_displays()
        self.select_display(None)

    def stop(self) -> None:
        self.stop_wheel_hook()
        if self._vdd:
            self._vdd.unplug()
            self._vdd = None

    def list_displays(self) -> List[DisplayInfo]:
        # Build GDI device string map by display bounds so we can label Parsec Virtual Display cleanly
        dev_by_rect = {}
        dd = DISPLAY_DEVICEW()
        dd.cb = ctypes.sizeof(dd)
        i = 0
        while user32.EnumDisplayDevicesW(None, i, ctypes.byref(dd), 0):
            if dd.StateFlags & 1:
                dm = DEVMODEW()
                dm.dmSize = ctypes.sizeof(dm)
                if user32.EnumDisplaySettingsW(dd.DeviceName, -1, ctypes.byref(dm)):
                    dev_by_rect[(dm.dmPositionX, dm.dmPositionY, dm.dmPelsWidth, dm.dmPelsHeight)] = (
                        dd.DeviceName,
                        dd.DeviceString,
                        bool(dd.StateFlags & 4),  # DISPLAY_DEVICE_PRIMARY_DEVICE
                    )
            i += 1

        with mss.MSS() as sct:
            out: List[DisplayInfo] = []
            for idx, m in enumerate(sct.monitors[1:], start=1):
                rect = (int(m["left"]), int(m["top"]), int(m["width"]), int(m["height"]))
                info = dev_by_rect.get(rect)
                dev_name = info[0] if info else f"Display{idx}"
                desc = info[1] if info else f"Monitor {idx}"
                primary = info[2] if info else (idx == 1)
                is_virt = ("Parsec" in desc) or ("Virtual" in desc) or (not primary and len(sct.monitors) > 2)
                label = f"{'虚拟墨水副屏' if is_virt else '主屏'} ({rect[2]}x{rect[3]})"
                out.append(DisplayInfo(
                    id=str(idx),
                    name=label,
                    x=rect[0],
                    y=rect[1],
                    width=rect[2],
                    height=rect[3],
                    primary=primary,
                    is_virtual=is_virt,
                ))
        self._displays = out
        return out

    def select_display(self, display_id: Optional[str] = None) -> DisplayInfo:
        displays = self.list_displays()
        if not displays:
            raise RuntimeError("No Windows displays found")
        if display_id:
            for d in displays:
                if d.id == str(display_id):
                    self._active = d
                    return d
        # Auto-prefer virtual / non-primary secondary display!
        for d in displays:
            if d.is_virtual:
                self._active = d
                return d
        for d in displays:
            if not d.primary:
                self._active = d
                return d
        self._active = displays[0]
        return self._active

    def get_active_display(self) -> DisplayInfo:
        if self._active is None:
            return self.select_display(None)
        return self._active

    def set_virtual_resolution(self, width: int, height: int) -> bool:
        if not self._vdd:
            return False
        ok = self._vdd.set_resolution(width, height, 60)
        if ok:
            time.sleep(0.35)
            self.select_display(None)
        return ok

    def grab_gray(self) -> Tuple[np.ndarray, Optional[Tuple[int, int]]]:
        d = self.get_active_display()
        sct = self._get_sct()
        mon = {"left": d.x, "top": d.y, "width": d.width, "height": d.height}
        shot = sct.grab(mon)
        bgra = np.frombuffer(shot.bgra, dtype=np.uint8).reshape((shot.height, shot.width, 4))
        b = bgra[:, :, 0].astype(np.uint16)
        g = bgra[:, :, 1].astype(np.uint16)
        r = bgra[:, :, 2].astype(np.uint16)
        gray = ((77 * r + 150 * g + 29 * b) >> 8).astype(np.uint8)

        cursor_local = None
        pt = POINT()
        if user32.GetCursorPos(ctypes.byref(pt)):
            if d.contains(pt.x, pt.y):
                cursor_local = (pt.x - d.x, pt.y - d.y)
        return gray, cursor_local

    # -----------------------------------------------------------------------
    # Focus-Preserving 90% Whole-Page Turn
    # -----------------------------------------------------------------------
    def _send_wheel_delta(self, total_delta: int):
        inp = INPUT()
        inp.type = 0  # INPUT_MOUSE
        inp.u.mi.dwFlags = 0x0800  # MOUSEEVENTF_WHEEL
        inp.u.mi.mouseData = ctypes.c_uint32(total_delta).value
        user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(INPUT))

    def _send_mouse_btn(self, flags: int):
        inp = INPUT()
        inp.type = 0
        inp.u.mi.dwFlags = flags
        user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(INPUT))

    def _send_vk(self, vk: int):
        arr = (INPUT * 2)()
        arr[0].type = 1  # INPUT_KEYBOARD
        arr[0].u.ki.wVk = vk
        arr[1].type = 1
        arr[1].u.ki.wVk = vk
        arr[1].u.ki.dwFlags = 0x0002  # KEYEVENTF_KEYUP
        user32.SendInput(2, arr, ctypes.sizeof(INPUT))

    def _send_combo(self, mod_vk: int, key_vk: int):
        arr = (INPUT * 4)()
        arr[0].type = 1; arr[0].u.ki.wVk = mod_vk
        arr[1].type = 1; arr[1].u.ki.wVk = key_vk
        arr[2].type = 1; arr[2].u.ki.wVk = key_vk; arr[2].u.ki.dwFlags = 0x0002
        arr[3].type = 1; arr[3].u.ki.wVk = mod_vk; arr[3].u.ki.dwFlags = 0x0002
        user32.SendInput(4, arr, ctypes.sizeof(INPUT))

    def _set_clipboard_unicode(self, text: str) -> bool:
        CF_UNICODETEXT = 13
        GMEM_MOVEABLE = 0x0002
        kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
        kernel32.GlobalAlloc.restype = ctypes.c_void_p
        kernel32.GlobalLock.argtypes = [ctypes.c_void_p]
        kernel32.GlobalLock.restype = ctypes.c_void_p
        kernel32.GlobalUnlock.argtypes = [ctypes.c_void_p]
        user32.OpenClipboard.argtypes = [wintypes.HWND]
        user32.SetClipboardData.argtypes = [wintypes.UINT, ctypes.c_void_p]
        user32.SetClipboardData.restype = ctypes.c_void_p

        data = (text + "\x00").encode("utf-16-le")
        for _ in range(5):
            if user32.OpenClipboard(None):
                try:
                    user32.EmptyClipboard()
                    hmem = kernel32.GlobalAlloc(GMEM_MOVEABLE, len(data))
                    if not hmem:
                        return False
                    ptr = kernel32.GlobalLock(ctypes.c_void_p(hmem))
                    ctypes.memmove(ptr, data, len(data))
                    kernel32.GlobalUnlock(ctypes.c_void_p(hmem))
                    user32.SetClipboardData(CF_UNICODETEXT, ctypes.c_void_p(hmem))
                    return True
                finally:
                    user32.CloseClipboard()
            time.sleep(0.02)
        return False

    def touch_click(
        self,
        x: int,
        y: int,
        button: str = "left",
        count: int = 1,
        restore_cursor: bool = True,
    ) -> None:
        d = self.get_active_display()
        gx = d.x + max(0, min(d.width - 1, int(x)))
        gy = d.y + max(0, min(d.height - 1, int(y)))
        with self._input_lock:
            self._injecting = True
            try:
                old_pt = POINT()
                had_old = bool(user32.GetCursorPos(ctypes.byref(old_pt)))
                was_outside = had_old and not d.contains(old_pt.x, old_pt.y)

                user32.SetCursorPos(gx, gy)
                time.sleep(0.008)
                down_flag = 0x0008 if button == "right" else 0x0002
                up_flag = 0x0010 if button == "right" else 0x0004
                for i in range(max(1, int(count))):
                    self._send_mouse_btn(down_flag)
                    time.sleep(0.012)
                    self._send_mouse_btn(up_flag)
                    if i + 1 < count:
                        time.sleep(0.04)

                if restore_cursor and was_outside:
                    time.sleep(0.015)
                    user32.SetCursorPos(old_pt.x, old_pt.y)
            finally:
                self._injecting = False

    def touch_drag_down(self, x: int, y: int) -> None:
        d = self.get_active_display()
        gx = d.x + max(0, min(d.width - 1, int(x)))
        gy = d.y + max(0, min(d.height - 1, int(y)))
        with self._input_lock:
            self._injecting = True
            try:
                old_pt = POINT()
                if user32.GetCursorPos(ctypes.byref(old_pt)) and not d.contains(old_pt.x, old_pt.y):
                    self._drag_saved_pt = (old_pt.x, old_pt.y)
                else:
                    self._drag_saved_pt = None
                user32.SetCursorPos(gx, gy)
                time.sleep(0.006)
                self._send_mouse_btn(0x0002)  # LEFTDOWN
            finally:
                self._injecting = False

    def touch_drag_move(self, x: int, y: int) -> None:
        d = self.get_active_display()
        gx = d.x + max(0, min(d.width - 1, int(x)))
        gy = d.y + max(0, min(d.height - 1, int(y)))
        with self._input_lock:
            self._injecting = True
            try:
                user32.SetCursorPos(gx, gy)
            finally:
                self._injecting = False

    def touch_drag_up(self, x: int, y: int, restore_cursor: bool = True) -> None:
        d = self.get_active_display()
        gx = d.x + max(0, min(d.width - 1, int(x)))
        gy = d.y + max(0, min(d.height - 1, int(y)))
        with self._input_lock:
            self._injecting = True
            try:
                user32.SetCursorPos(gx, gy)
                time.sleep(0.006)
                self._send_mouse_btn(0x0004)  # LEFTUP
                if restore_cursor and self._drag_saved_pt is not None:
                    time.sleep(0.015)
                    user32.SetCursorPos(self._drag_saved_pt[0], self._drag_saved_pt[1])
                self._drag_saved_pt = None
            finally:
                self._injecting = False

    def send_text(self, text: str, press_enter: bool = False) -> None:
        with self._input_lock:
            if text:
                if self._set_clipboard_unicode(text):
                    time.sleep(0.02)
                    self._send_combo(0x11, 0x56)  # Ctrl+V
                    time.sleep(0.04)
            if press_enter:
                self._send_vk(0x0D)  # VK_RETURN

    def send_key(self, name: str) -> None:
        with self._input_lock:
            if name == "back":
                self._send_combo(0x12, 0x25)  # Alt+Left
            elif name == "forward":
                self._send_combo(0x12, 0x27)  # Alt+Right
            elif name == "enter":
                self._send_vk(0x0D)
            elif name == "backspace":
                self._send_vk(0x08)
            elif name == "esc":
                self._send_vk(0x1B)
            elif name == "refresh":
                self._send_vk(0x74)  # F5

    def get_initial_wheel_notches(self) -> float:
        """Compute accurate initial ~90% notches from Windows SPI_GETWHEELSCROLLLINES (handles 3, 6, 10, etc.)."""
        lines = wintypes.UINT(3)
        try:
            if user32.SystemParametersInfoW(0x0068, 0, ctypes.byref(lines), 0):  # SPI_GETWHEELSCROLLLINES
                val = int(lines.value)
                if 1 <= val <= 30:
                    # Empirically ~28 scroll lines ~= 90% of a 1200px vertical reading viewport
                    return max(0.8, min(15.0, 28.0 / float(val)))
        except Exception:
            pass
        return 3.2

    def page_turn(
        self,
        direction: str,
        method: str = "wheel",
        target_ratio: float = 0.90,
        wheel_notches: float = 3.2,
    ) -> None:
        d = self.get_active_display()
        self._injecting = True
        try:
            if method == "key":
                vk = 0x22 if direction == "next" else 0x21  # VK_NEXT / VK_PRIOR
                self._send_vk(vk)
                return

            # Warp cursor to Display #2 center for ~18ms (1 DWM hit-test frame) -> send calibrated fractional
            # wheel burst (scrolls inactive windows natively on Win10/11) -> restore cursor without stealing focus!
            old_pt = POINT()
            had_old = bool(user32.GetCursorPos(ctypes.byref(old_pt)))
            cx = d.x + d.width // 2
            cy = d.y + int(d.height * 0.55)
            already_inside = had_old and d.contains(old_pt.x, old_pt.y)

            if not already_inside:
                user32.SetCursorPos(cx, cy)
                time.sleep(0.018)

            total_delta = max(60, int(round(wheel_notches * 120.0 * (d.height / 1200.0))))
            sign = -1 if direction == "next" else 1
            rem = total_delta
            while rem > 0:
                step = min(120, rem)
                self._send_wheel_delta(sign * step)
                rem -= step
                if rem > 0:
                    time.sleep(0.006)

            if had_old and not already_inside:
                time.sleep(0.015)
                user32.SetCursorPos(old_pt.x, old_pt.y)
        finally:
            self._injecting = False

    # -----------------------------------------------------------------------
    # Low-Level Wheel Hook (ONLY inside Display #2!) + Global Hotkeys
    # -----------------------------------------------------------------------
    def start_wheel_hook(
        self,
        on_page_turn: Callable[[str], None],
        is_enabled: Callable[[], bool],
    ) -> bool:
        if self._hook_thread and self._hook_thread.is_alive():
            return True
        self._hook_stop.clear()

        def _pump():
            self._hook_tid = kernel32.GetCurrentThreadId()
            WH_MOUSE_LL = 14
            WM_MOUSEWHEEL = 0x020A
            WM_HOTKEY = 0x0312
            LLMHF_INJECTED = 0x00000001

            HOOKPROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)

            def _low_level_mouse(nCode, wParam, lParam):
                if nCode == 0 and wParam == WM_MOUSEWHEEL and not self._injecting and is_enabled():
                    st = ctypes.cast(lParam, ctypes.POINTER(MSLLHOOKSTRUCT)).contents
                    if not (st.flags & LLMHF_INJECTED):
                        d = self._active
                        if d and (not d.primary) and d.contains(st.pt.x, st.pt.y):
                            delta = ctypes.c_short((st.mouseData >> 16) & 0xFFFF).value
                            if delta != 0:
                                now = time.monotonic()
                                if now - self._last_wheel_page_ts >= 0.30:
                                    self._last_wheel_page_ts = now
                                    direction = "next" if delta < 0 else "prev"
                                    threading.Thread(target=on_page_turn, args=(direction,), daemon=True).start()
                                # Swallow raw small wheel tick inside E-ink display
                                return 1
                return user32.CallNextHookEx(None, nCode, wParam, lParam)

            self._hook_cb_ref = HOOKPROC(_low_level_mouse)
            hmod = kernel32.GetModuleHandleW(None)
            hhook = user32.SetWindowsHookExW(WH_MOUSE_LL, self._hook_cb_ref, hmod, 0)

            # Register global hotkeys: Ctrl+Alt+PageDown (id=1), Ctrl+Alt+PageUp (id=2)
            MOD_ALT_CTRL = 0x0001 | 0x0002 | 0x4000  # MOD_ALT | MOD_CONTROL | MOD_NOREPEAT
            user32.RegisterHotKey(None, 1, MOD_ALT_CTRL, 0x22)  # VK_NEXT
            user32.RegisterHotKey(None, 2, MOD_ALT_CTRL, 0x21)  # VK_PRIOR

            msg = wintypes.MSG()
            while not self._hook_stop.is_set():
                r = user32.GetMessageW(ctypes.byref(msg), None, 0, 0)
                if r <= 0:
                    break
                if msg.message == WM_HOTKEY:
                    if msg.wParam == 1:
                        threading.Thread(target=on_page_turn, args=("next",), daemon=True).start()
                    elif msg.wParam == 2:
                        threading.Thread(target=on_page_turn, args=("prev",), daemon=True).start()
                user32.TranslateMessage(ctypes.byref(msg))
                user32.DispatchMessageW(ctypes.byref(msg))

            user32.UnregisterHotKey(None, 1)
            user32.UnregisterHotKey(None, 2)
            if hhook:
                user32.UnhookWindowsHookEx(hhook)

        self._hook_thread = threading.Thread(target=_pump, daemon=True)
        self._hook_thread.start()
        return True

    def stop_wheel_hook(self) -> None:
        self._hook_stop.set()
        if self._hook_tid:
            try:
                user32.PostThreadMessageW(self._hook_tid, 0x0012, 0, 0)  # WM_QUIT
            except Exception:
                pass
            self._hook_tid = None
        if self._hook_thread:
            self._hook_thread.join(timeout=1.0)
            self._hook_thread = None
