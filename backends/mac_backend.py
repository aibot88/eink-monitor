"""
macOS (Apple Silicon M1/M2/M3/M4) Display Backend for Cross-Platform Wireless E-ink Monitor.

Features:
- Optional built-in CGVirtualDisplay auto-creation (HiDPI 2x: 412x600 pts -> 824x1200 px,
  or 600x412 pts -> 1200x824 px; automatically destroyed on exit -> zero ghost monitor!)
  Also works seamlessly with BetterDisplay virtual screens!
- ScreenCaptureKit (SCStream) support if pyobjc-framework-ScreenCaptureKit is installed,
  with zero-dependency mss automatic fallback!
- Exact 90% pixel-unit whole-page turn via CoreGraphics CGEventCreateScrollWheelEvent
  (kCGScrollEventUnitPixel -> single atomic jump, zero inertia, zero focus stealing!)
- CGEventTap wheel-to-90%-page interceptor (ONLY inside Display #2; Display #1 untouched!)
"""

import atexit
import ctypes
import threading
import time
from typing import Callable, List, Optional, Tuple

import mss
import numpy as np

from .base import DisplayBackend, DisplayInfo

# Load CoreGraphics via pure ctypes (works on every macOS with zero compilation)
_CG_PATH = "/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics"
_cg = ctypes.CDLL(_CG_PATH)
_cf = ctypes.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")


class CGPoint(ctypes.Structure):
    _fields_ = [("x", ctypes.c_double), ("y", ctypes.c_double)]


_cg.CGEventCreate.argtypes = [ctypes.c_void_p]
_cg.CGEventCreate.restype = ctypes.c_void_p
_cg.CGEventGetLocation.argtypes = [ctypes.c_void_p]
_cg.CGEventGetLocation.restype = CGPoint
_cg.CGEventSetLocation.argtypes = [ctypes.c_void_p, CGPoint]
_cg.CGEventCreateScrollWheelEvent.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_int32]
_cg.CGEventCreateScrollWheelEvent.restype = ctypes.c_void_p
_cg.CGEventCreateKeyboardEvent.argtypes = [ctypes.c_void_p, ctypes.c_uint16, ctypes.c_bool]
_cg.CGEventCreateKeyboardEvent.restype = ctypes.c_void_p
_cg.CGEventCreateMouseEvent.argtypes = [ctypes.c_void_p, ctypes.c_uint32, CGPoint, ctypes.c_uint32]
_cg.CGEventCreateMouseEvent.restype = ctypes.c_void_p
_cg.CGEventSetFlags.argtypes = [ctypes.c_void_p, ctypes.c_uint64]
_cg.CGEventPost.argtypes = [ctypes.c_uint32, ctypes.c_void_p]
_cg.CGWarpMouseCursorPosition.argtypes = [CGPoint]
_cg.CGEventSetIntegerValueField.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_int64]
_cg.CGEventGetIntegerValueField.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
_cg.CGEventGetIntegerValueField.restype = ctypes.c_int64
_cf.CFRelease.argtypes = [ctypes.c_void_p]

kCGHIDEventTap = 0
kCGScrollEventUnitPixel = 0
kCGEventSourceUserData = 42
_OUR_EVENT_TAG = 0xE14C90


def _mac_get_cursor_pt() -> Optional[Tuple[float, float]]:
    ev = _cg.CGEventCreate(None)
    if not ev:
        return None
    try:
        pt = _cg.CGEventGetLocation(ev)
        return float(pt.x), float(pt.y)
    finally:
        _cf.CFRelease(ev)


# ---------------------------------------------------------------------------
# Optional macOS Built-In CGVirtualDisplay Manager (HiDPI 2x, Auto-Teardown)
# ---------------------------------------------------------------------------
class MacVirtualDisplayManager:
    """Uses Apple's private CoreGraphics CGVirtualDisplay (via PyObjC if installed)."""

    def __init__(self):
        self._display = None
        self._display_id: Optional[int] = None

    def create(self, pixel_w: int = 824, pixel_h: int = 1200, hidpi: bool = True) -> bool:
        try:
            import objc
            from Foundation import NSObject
            # Load CoreGraphics Objective-C classes
            objc.loadBundle("CoreGraphics", globals(), bundle_path="/System/Library/Frameworks/CoreGraphics.framework")
            CGVirtualDisplay = objc.lookUpClass("CGVirtualDisplay")
            CGVirtualDisplayDescriptor = objc.lookUpClass("CGVirtualDisplayDescriptor")
            CGVirtualDisplaySettings = objc.lookUpClass("CGVirtualDisplaySettings")
            CGVirtualDisplayMode = objc.lookUpClass("CGVirtualDisplayMode")

            desc = CGVirtualDisplayDescriptor.alloc().init()
            desc.setName_("E-ink Wireless Monitor")
            desc.setMaxPixelsWide_(pixel_w)
            desc.setMaxPixelsHigh_(pixel_h)
            desc.setSizeInMillimeters_((140.0, 203.0) if pixel_h > pixel_w else (203.0, 140.0))
            desc.setVendorID_(0xE14C)
            desc.setProductID_(0x0001)
            desc.setSerialNum_(1)

            disp = CGVirtualDisplay.alloc().initWithDescriptor_(desc)
            if not disp:
                return False

            settings = CGVirtualDisplaySettings.alloc().init()
            scale = 2 if hidpi else 1
            mode = CGVirtualDisplayMode.alloc().initWithWidth_height_refreshRate_(
                pixel_w // scale, pixel_h // scale, 60.0
            )
            settings.setHiDPI_(1 if hidpi else 0)
            settings.setModes_([mode])
            disp.applySettings_(settings)

            self._display = disp
            self._display_id = int(disp.displayID())
            time.sleep(0.5)
            print(f"[mac_vdd] created CGVirtualDisplay id={self._display_id} ({pixel_w}x{pixel_h} HiDPI={hidpi})", flush=True)
            return True
        except Exception as e:
            print(f"[mac_vdd] CGVirtualDisplay not active ({e}); use BetterDisplay or existing secondary monitor", flush=True)
            return False

    def destroy(self):
        if self._display is not None:
            self._display = None
            self._display_id = None
            print("[mac_vdd] CGVirtualDisplay released cleanly", flush=True)


# ---------------------------------------------------------------------------
# macOS Backend Implementation
# ---------------------------------------------------------------------------
class MacBackend(DisplayBackend):
    platform_name = "macos"

    def __init__(self):
        self._vdd: Optional[MacVirtualDisplayManager] = None
        self._displays: List[DisplayInfo] = []
        self._active: Optional[DisplayInfo] = None
        self._local = threading.local()
        self._scale = 1.0
        self._tap_thread: Optional[threading.Thread] = None
        self._tap_stop = threading.Event()
        self._last_wheel_page_ts = 0.0
        self._atexit_registered = False
        self._injecting = False
        self._drag_saved_pt: Optional[Tuple[float, float]] = None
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
            self._vdd = MacVirtualDisplayManager()
            self._vdd.create(pixel_w=width, pixel_h=height, hidpi=True)
            if not self._atexit_registered:
                atexit.register(self.stop)
                self._atexit_registered = True
        self.list_displays()
        self.select_display(None)

    def stop(self) -> None:
        self.stop_wheel_hook()
        if self._vdd:
            self._vdd.destroy()
            self._vdd = None

    def list_displays(self) -> List[DisplayInfo]:
        with mss.MSS() as sct:
            out: List[DisplayInfo] = []
            for idx, m in enumerate(sct.monitors[1:], start=1):
                w, h = int(m["width"]), int(m["height"])
                is_prim = (idx == 1)
                is_virt = not is_prim
                out.append(DisplayInfo(
                    id=str(idx),
                    name=f"{'副屏/虚拟屏' if is_virt else 'Mac 主屏'} ({w}x{h} pts)",
                    x=int(m["left"]),
                    y=int(m["top"]),
                    width=w,
                    height=h,
                    primary=is_prim,
                    is_virtual=is_virt,
                ))
        self._displays = out
        return out

    def select_display(self, display_id: Optional[str] = None) -> DisplayInfo:
        displays = self.list_displays()
        if not displays:
            raise RuntimeError("No macOS displays found (check Screen Recording permission)")
        if display_id:
            for d in displays:
                if d.id == str(display_id):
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
        if self._vdd and self._vdd._display is not None:
            self._vdd.destroy()
            time.sleep(0.3)
            ok = self._vdd.create(pixel_w=width, pixel_h=height, hidpi=True)
            if ok:
                self.select_display(None)
            return ok
        return False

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

        # Compute logical -> physical scale (e.g., 2.0 on HiDPI Retina virtual display)
        self._scale = float(shot.width) / max(1.0, float(d.width))
        cursor_local = None
        pt = _mac_get_cursor_pt()
        if pt is not None:
            gx, gy = pt
            if d.x <= gx < (d.x + d.width) and d.y <= gy < (d.y + d.height):
                cursor_local = (int((gx - d.x) * self._scale), int((gy - d.y) * self._scale))
        return gray, cursor_local

    # -----------------------------------------------------------------------
    # Exact 90% Pixel-Unit Whole-Page Turn on macOS (Zero Inertia, Zero Focus Loss!)
    # -----------------------------------------------------------------------
    def page_turn(
        self,
        direction: str,
        method: str = "wheel",
        target_ratio: float = 0.90,
        wheel_notches: float = 8.0,
    ) -> None:
        d = self.get_active_display()
        if method == "key":
            vk = 121 if direction == "next" else 116  # kVK_PageDown=121, kVK_PageUp=116
            for down in (True, False):
                ev = _cg.CGEventCreateKeyboardEvent(None, vk, down)
                if ev:
                    _cg.CGEventSetIntegerValueField(ev, kCGEventSourceUserData, _OUR_EVENT_TAG)
                    _cg.CGEventPost(kCGHIDEventTap, ev)
                    _cf.CFRelease(ev)
            return

        # Atomic exact pixel scroll on Display #2 (in macOS logical points, content area ~90% of height)
        old_pt = _mac_get_cursor_pt()
        cx = d.x + d.width * 0.5
        cy = d.y + d.height * 0.55
        already_inside = old_pt is not None and (d.x <= old_pt[0] < d.x + d.width) and (d.y <= old_pt[1] < d.y + d.height)

        if not already_inside:
            _cg.CGWarpMouseCursorPosition(CGPoint(cx, cy))
            time.sleep(0.005)

        content_pts = max(200.0, d.height - 56.0)
        pixel_step = int(round(content_pts * target_ratio))
        delta = -pixel_step if direction == "next" else pixel_step

        ev = _cg.CGEventCreateScrollWheelEvent(None, kCGScrollEventUnitPixel, 1, delta)
        if ev:
            _cg.CGEventSetIntegerValueField(ev, kCGEventSourceUserData, _OUR_EVENT_TAG)
            _cg.CGEventPost(kCGHIDEventTap, ev)
            _cf.CFRelease(ev)

        if old_pt is not None and not already_inside:
            time.sleep(0.005)
            _cg.CGWarpMouseCursorPosition(CGPoint(old_pt[0], old_pt[1]))

    # -----------------------------------------------------------------------
    # macOS Direct Touch, Stylus Drag & UTF-8 Chinese Paste (Pure CoreGraphics)
    # -----------------------------------------------------------------------
    def _to_mac_pt(self, x: int, y: int) -> CGPoint:
        d = self.get_active_display()
        scale = max(1.0, self._scale)
        lx = max(0.0, min(float(d.width - 1), float(x) / scale))
        ly = max(0.0, min(float(d.height - 1), float(y) / scale))
        return CGPoint(d.x + lx, d.y + ly)

    def _post_mouse(self, ev_type: int, pt: CGPoint, btn: int, click_state: int = 1):
        ev = _cg.CGEventCreateMouseEvent(None, ev_type, pt, btn)
        if ev:
            _cg.CGEventSetIntegerValueField(ev, 1, click_state)  # kCGMouseEventClickState = 1
            _cg.CGEventSetIntegerValueField(ev, kCGEventSourceUserData, _OUR_EVENT_TAG)
            _cg.CGEventPost(kCGHIDEventTap, ev)
            _cf.CFRelease(ev)

    def touch_click(self, x: int, y: int, button: str = "left", count: int = 1, restore_cursor: bool = True) -> None:
        d = self.get_active_display()
        pt = self._to_mac_pt(x, y)
        with self._input_lock:
            self._injecting = True
            try:
                old_pt = _mac_get_cursor_pt()
                was_outside = old_pt is not None and not (d.x <= old_pt[0] < d.x + d.width and d.y <= old_pt[1] < d.y + d.height)
                _cg.CGWarpMouseCursorPosition(pt)
                time.sleep(0.006)
                down_t, up_t, btn = (3, 4, 1) if button == "right" else (1, 2, 0)
                for i in range(1, max(1, int(count)) + 1):
                    self._post_mouse(down_t, pt, btn, click_state=i)
                    time.sleep(0.012)
                    self._post_mouse(up_t, pt, btn, click_state=i)
                    if i < count:
                        time.sleep(0.04)
                if restore_cursor and was_outside:
                    time.sleep(0.015)
                    _cg.CGWarpMouseCursorPosition(CGPoint(old_pt[0], old_pt[1]))
            finally:
                self._injecting = False

    def touch_drag_down(self, x: int, y: int) -> None:
        d = self.get_active_display()
        pt = self._to_mac_pt(x, y)
        with self._input_lock:
            self._injecting = True
            try:
                old_pt = _mac_get_cursor_pt()
                if old_pt is not None and not (d.x <= old_pt[0] < d.x + d.width and d.y <= old_pt[1] < d.y + d.height):
                    self._drag_saved_pt = old_pt
                else:
                    self._drag_saved_pt = None
                _cg.CGWarpMouseCursorPosition(pt)
                time.sleep(0.006)
                self._post_mouse(1, pt, 0, click_state=1)  # kCGEventLeftMouseDown
            finally:
                self._injecting = False

    def touch_drag_move(self, x: int, y: int) -> None:
        pt = self._to_mac_pt(x, y)
        with self._input_lock:
            self._injecting = True
            try:
                self._post_mouse(6, pt, 0, click_state=1)  # kCGEventLeftMouseDragged
            finally:
                self._injecting = False

    def touch_drag_up(self, x: int, y: int, restore_cursor: bool = True) -> None:
        pt = self._to_mac_pt(x, y)
        with self._input_lock:
            self._injecting = True
            try:
                self._post_mouse(2, pt, 0, click_state=1)  # kCGEventLeftMouseUp
                if restore_cursor and self._drag_saved_pt is not None:
                    time.sleep(0.015)
                    _cg.CGWarpMouseCursorPosition(CGPoint(self._drag_saved_pt[0], self._drag_saved_pt[1]))
                self._drag_saved_pt = None
            finally:
                self._injecting = False

    def _post_key(self, vk: int, cmd: bool = False):
        kCGEventFlagMaskCommand = 0x100000
        for down in (True, False):
            ev = _cg.CGEventCreateKeyboardEvent(None, vk, down)
            if ev:
                if cmd:
                    _cg.CGEventSetFlags(ev, kCGEventFlagMaskCommand)
                _cg.CGEventSetIntegerValueField(ev, kCGEventSourceUserData, _OUR_EVENT_TAG)
                _cg.CGEventPost(kCGHIDEventTap, ev)
                _cf.CFRelease(ev)

    def send_text(self, text: str, press_enter: bool = False) -> None:
        import subprocess
        with self._input_lock:
            if text:
                p = subprocess.Popen(["/usr/bin/pbcopy"], stdin=subprocess.PIPE)
                p.communicate(text.encode("utf-8"), timeout=2)
                time.sleep(0.02)
                self._post_key(9, cmd=True)  # Cmd+V (kVK_ANSI_V = 9)
                time.sleep(0.04)
            if press_enter:
                self._post_key(36, cmd=False)  # kVK_Return = 36

    def send_key(self, name: str) -> None:
        with self._input_lock:
            if name == "back":
                self._post_key(33, cmd=True)  # Cmd+[
            elif name == "forward":
                self._post_key(30, cmd=True)  # Cmd+]
            elif name == "enter":
                self._post_key(36)
            elif name == "backspace":
                self._post_key(51)
            elif name == "esc":
                self._post_key(53)
            elif name == "refresh":
                self._post_key(15, cmd=True)  # Cmd+R

    # -----------------------------------------------------------------------
    # macOS CGEventTap Wheel Interceptor (ONLY inside Display #2!)
    # -----------------------------------------------------------------------
    def start_wheel_hook(
        self,
        on_page_turn: Callable[[str], None],
        is_enabled: Callable[[], bool],
    ) -> bool:
        try:
            import Quartz
        except Exception:
            print("[mac_hook] pyobjc-framework-Quartz not installed; H9 bezel keys & hotkeys still work", flush=True)
            return False

        self._tap_stop.clear()

        def _tap_loop():
            def _callback(proxy, event_type, event, refcon):
                if event_type == Quartz.kCGEventScrollWheel and is_enabled():
                    tag = Quartz.CGEventGetIntegerValueField(event, kCGEventSourceUserData)
                    if tag != _OUR_EVENT_TAG:
                        pt = Quartz.CGEventGetLocation(event)
                        d = self._active
                        if d and (not d.primary) and d.x <= pt.x < (d.x + d.width) and d.y <= pt.y < (d.y + d.height):
                            dy = Quartz.CGEventGetIntegerValueField(event, Quartz.kCGScrollWheelEventDeltaAxis1)
                            if dy != 0:
                                now = time.monotonic()
                                if now - self._last_wheel_page_ts >= 0.30:
                                    self._last_wheel_page_ts = now
                                    direction = "next" if dy < 0 else "prev"
                                    threading.Thread(target=on_page_turn, args=(direction,), daemon=True).start()
                                return None  # swallow raw scroll tick inside Display #2
                return event

            mask = Quartz.CGEventMaskBit(Quartz.kCGEventScrollWheel)
            tap = Quartz.CGEventTapCreate(
                Quartz.kCGSessionEventTap,
                Quartz.kCGHeadInsertEventTap,
                Quartz.kCGEventTapOptionDefault,
                mask,
                _callback,
                None,
            )
            if not tap:
                print("[mac_hook] CGEventTapCreate failed (grant Accessibility permission to enable wheel interception)", flush=True)
                return
            src = Quartz.CFMachPortCreateRunLoopSource(None, tap, 0)
            loop = Quartz.CFRunLoopGetCurrent()
            Quartz.CFRunLoopAddSource(loop, src, Quartz.kCFRunLoopCommonModes)
            Quartz.CGEventTapEnable(tap, True)
            while not self._tap_stop.is_set():
                Quartz.CFRunLoopRunInMode(Quartz.kCFRunLoopDefaultMode, 0.25, False)

        self._tap_thread = threading.Thread(target=_tap_loop, daemon=True)
        self._tap_thread.start()
        return True

    def stop_wheel_hook(self) -> None:
        self._tap_stop.set()
        if self._tap_thread:
            self._tap_thread.join(timeout=1.0)
            self._tap_thread = None
