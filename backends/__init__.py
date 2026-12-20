"""Auto-select the optimal OS backend (Windows / macOS / generic fallback)."""

import platform
from .base import DisplayBackend


def create_backend() -> DisplayBackend:
    sys_name = platform.system().lower()
    if sys_name == "windows":
        from .win_backend import WindowsBackend
        return WindowsBackend()
    if sys_name == "darwin":
        from .mac_backend import MacBackend
        return MacBackend()
    from .fallback_mss import FallbackMssBackend
    return FallbackMssBackend()
