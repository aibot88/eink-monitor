"""Generic pure-mss fallback backend (works on Windows, macOS, Linux with zero OS hooks)."""

from typing import List, Optional, Tuple
import mss
import numpy as np

from .base import DisplayBackend, DisplayInfo


class FallbackMssBackend(DisplayBackend):
    platform_name = "generic"

    def __init__(self):
        self._sct = None
        self._displays: List[DisplayInfo] = []
        self._active: Optional[DisplayInfo] = None

    def start(self, virtual_display: bool = False, width: int = 824, height: int = 1200) -> None:
        self._sct = mss.MSS()
        self.list_displays()
        self.select_display(None)

    def stop(self) -> None:
        if self._sct:
            try:
                self._sct.close()
            except Exception:
                pass
            self._sct = None

    def list_displays(self) -> List[DisplayInfo]:
        if not self._sct:
            self._sct = mss.MSS()
        out: List[DisplayInfo] = []
        for idx, m in enumerate(self._sct.monitors[1:], start=1):
            out.append(DisplayInfo(
                id=str(idx),
                name=f"Display {idx} ({m['width']}x{m['height']})",
                x=int(m["left"]),
                y=int(m["top"]),
                width=int(m["width"]),
                height=int(m["height"]),
                primary=(idx == 1),
                is_virtual=(idx > 1),
            ))
        self._displays = out
        return out

    def select_display(self, display_id: Optional[str] = None) -> DisplayInfo:
        displays = self.list_displays()
        if not displays:
            raise RuntimeError("No displays detected")
        if display_id:
            for d in displays:
                if d.id == str(display_id):
                    self._active = d
                    return d
        # Prefer secondary display if present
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

    def grab_gray(self) -> Tuple[np.ndarray, Optional[Tuple[int, int]]]:
        d = self.get_active_display()
        mon = {"left": d.x, "top": d.y, "width": d.width, "height": d.height}
        shot = self._sct.grab(mon)
        bgra = np.frombuffer(shot.bgra, dtype=np.uint8).reshape((shot.height, shot.width, 4))
        b = bgra[:, :, 0].astype(np.uint16)
        g = bgra[:, :, 1].astype(np.uint16)
        r = bgra[:, :, 2].astype(np.uint16)
        gray = ((77 * r + 150 * g + 29 * b) >> 8).astype(np.uint8)
        return gray, None

    def page_turn(self, direction: str, method: str = "wheel", target_ratio: float = 0.90, wheel_notches: float = 8.0) -> None:
        pass
