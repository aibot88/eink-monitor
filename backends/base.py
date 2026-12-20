"""Platform-neutral display capture & 90% whole-page-turn interface."""

from dataclasses import dataclass, asdict
from typing import Callable, List, Optional, Tuple
import numpy as np


@dataclass
class DisplayInfo:
    id: str
    name: str
    x: int
    y: int
    width: int
    height: int
    primary: bool = False
    is_virtual: bool = False

    def to_dict(self) -> dict:
        return asdict(self)

    def contains(self, gx: int, gy: int) -> bool:
        return self.x <= gx < (self.x + self.width) and self.y <= gy < (self.y + self.height)


class DisplayBackend:
    """Thin OS adapter implemented separately for Windows, macOS, and generic fallback."""

    platform_name: str = "generic"

    def start(self, virtual_display: bool = False, width: int = 824, height: int = 1200) -> None:
        raise NotImplementedError

    def stop(self) -> None:
        pass

    def list_displays(self) -> List[DisplayInfo]:
        raise NotImplementedError

    def select_display(self, display_id: Optional[str] = None) -> DisplayInfo:
        raise NotImplementedError

    def get_active_display(self) -> DisplayInfo:
        raise NotImplementedError

    def set_virtual_resolution(self, width: int, height: int) -> bool:
        return False

    def grab_gray(self) -> Tuple[np.ndarray, Optional[Tuple[int, int]]]:
        """Return (gray_uint8_2d[H, W], local_cursor_xy_or_None)."""
        raise NotImplementedError

    def get_initial_wheel_notches(self) -> float:
        return 3.2

    def is_injecting_input(self) -> bool:
        return False

    def page_turn(
        self,
        direction: str,
        method: str = "wheel",
        target_ratio: float = 0.90,
        wheel_notches: float = 3.2,
    ) -> None:
        """Send a discrete ~90% whole-page turn to the window on the active E-ink display."""
        raise NotImplementedError

    def touch_click(
        self,
        x: int,
        y: int,
        button: str = "left",
        count: int = 1,
        restore_cursor: bool = True,
    ) -> None:
        pass

    def touch_drag_down(self, x: int, y: int) -> None:
        pass

    def touch_drag_move(self, x: int, y: int) -> None:
        pass

    def touch_drag_up(self, x: int, y: int, restore_cursor: bool = True) -> None:
        pass

    def send_text(self, text: str, press_enter: bool = False) -> None:
        pass

    def send_key(self, name: str) -> None:
        pass

    def start_wheel_hook(
        self,
        on_page_turn: Callable[[str], None],
        is_enabled: Callable[[], bool],
    ) -> bool:
        """Intercept mouse wheel ONLY inside the E-ink display and convert to 90% whole-page turn."""
        return False

    def stop_wheel_hook(self) -> None:
        pass
