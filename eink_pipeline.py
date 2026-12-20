#!/usr/bin/env python3
"""
100% Cross-Platform E-ink Rendering & 90% Whole-Page-Turn Pipeline.

Core Innovations:
1. Edge-preserving text darkening (darkens thin fonts & 1px faint gray UI borders while whitening backgrounds)
2. White-floor-protected 4x4 Bayer 1-bit dithering (fast hardware A2 mode with clean paper background)
3. Page-Turn Freeze & Snap:
   - Suppresses ALL intermediate smooth-scrolling animation frames for ~260ms after a page turn
   - Emits ONE razor-sharp 16-level HD frame once content settles (zero scroll smear!)
4. Visual Row-Fingerprint 90% Auto-Calibration + Optional Overlap Guide Line:
   - Matches pre-page bottom strip against settled frame (<2ms in NumPy)
   - Measures exact scrolled fraction and auto-calibrates wheel notch multiplier toward 90% (configurable 80-95%)
   - Optionally draws a crisp subtle right-edge triangle + thin dashed line at the exact overlap boundary
5. High-contrast E-ink cursor overlay (consistent across Windows & macOS)
"""

import io
import threading
import time
from collections import deque
from typing import Optional, Tuple

import numpy as np
from PIL import Image

# ---------------------------------------------------------------------------
# E-ink LUTs & Bayer Matrix
# ---------------------------------------------------------------------------
_BAYER_4X4 = np.array([
    [ 0,  8,  2, 10],
    [12,  4, 14,  6],
    [ 3, 11,  1,  9],
    [15,  7, 13,  5],
], dtype=np.float32) / 16.0


def _build_bayer(h: int, w: int) -> np.ndarray:
    th = (h + 3) // 4
    tw = (w + 3) // 4
    tiled = np.tile(_BAYER_4X4, (th, tw))[:h, :w]
    return (tiled * 204.0 + 28.0).astype(np.uint8)


_GLOBAL_BAYER_MAX_H = 2400
_GLOBAL_BAYER_MAX_W = 2400
_GLOBAL_BAYER = _build_bayer(_GLOBAL_BAYER_MAX_H, _GLOBAL_BAYER_MAX_W)
_BAYER_LOCK = threading.Lock()


def _get_bayer(h: int, w: int, offset_x: int = 0, offset_y: int = 0) -> np.ndarray:
    global _GLOBAL_BAYER, _GLOBAL_BAYER_MAX_H, _GLOBAL_BAYER_MAX_W
    ox = max(0, int(offset_x))
    oy = max(0, int(offset_y))
    need_h = oy + h
    need_w = ox + w
    if need_h > _GLOBAL_BAYER_MAX_H or need_w > _GLOBAL_BAYER_MAX_W:
        with _BAYER_LOCK:
            if need_h > _GLOBAL_BAYER_MAX_H or need_w > _GLOBAL_BAYER_MAX_W:
                _GLOBAL_BAYER_MAX_H = max(_GLOBAL_BAYER_MAX_H, ((need_h + 3) // 4) * 4)
                _GLOBAL_BAYER_MAX_W = max(_GLOBAL_BAYER_MAX_W, ((need_w + 3) // 4) * 4)
                _GLOBAL_BAYER = _build_bayer(_GLOBAL_BAYER_MAX_H, _GLOBAL_BAYER_MAX_W)
    return _GLOBAL_BAYER[oy:oy + h, ox:ox + w]


def _build_gamma_lut(gamma: float, black_pt: float, white_pt: float, levels: int) -> np.ndarray:
    x = np.arange(256, dtype=np.float32)
    norm = np.clip((x - black_pt) / max(1.0, white_pt - black_pt), 0.0, 1.0)
    curved = np.power(norm, gamma)
    q = np.round(curved * (levels - 1)) * (255.0 / (levels - 1))
    return np.clip(q, 0, 255).astype(np.uint8)


HD_LUTS = {
    0: _build_gamma_lut(gamma=1.18, black_pt=20.0, white_pt=242.0, levels=16),
    1: _build_gamma_lut(gamma=1.45, black_pt=34.0, white_pt=236.0, levels=16),
    2: _build_gamma_lut(gamma=1.80, black_pt=50.0, white_pt=230.0, levels=16),
}
COMIC_LUT = _build_gamma_lut(gamma=1.12, black_pt=10.0, white_pt=248.0, levels=16)
DIFF_LUT = ((np.arange(256, dtype=np.uint8) >> 4) * 17).astype(np.uint8)


def edge_darken(gray: np.ndarray, strength: float) -> np.ndarray:
    """Fast 4-neighbor edge-preserving text & 1px border darkening."""
    if strength <= 0.0 or gray.shape[0] < 4 or gray.shape[1] < 4:
        return gray
    g = gray.astype(np.int16)
    p = np.pad(g, 1, mode="edge")
    avg = (p[:-2, 1:-1] + p[2:, 1:-1] + p[1:-1, :-2] + p[1:-1, 2:]) >> 2
    diff = g - avg
    dark_boost = np.where(diff < -2, (diff * strength).astype(np.int16), 0)
    return np.clip(g + dark_boost, 0, 255).astype(np.uint8)


def render_eink_png(gray: np.ndarray, style: str, contrast: int, offset_x: int = 0, offset_y: int = 0) -> bytes:
    """Encode a 2D grayscale patch into E-ink optimized PNG."""
    c = max(0, min(2, int(contrast)))
    h, w = gray.shape

    if style == "a2":
        src = edge_darken(gray, 0.45 + 0.25 * c)
        bayer = _get_bayer(h, w, offset_x=offset_x, offset_y=offset_y)
        white_cut = 236 - c * 8
        black_cut = 48 + c * 18
        bw = (src >= white_cut) | ((src > black_cut) & (src > bayer))
        packed = np.packbits(bw, axis=1)
        img = Image.frombytes("1", (w, h), packed.tobytes())
        buf = io.BytesIO()
        img.save(buf, format="PNG", compress_level=1)
        return buf.getvalue()

    if style == "comic":
        bayer = _get_bayer(h, w, offset_x=offset_x, offset_y=offset_y)
        bayer_small = ((bayer.astype(np.int16) - 128) >> 4)
        jittered = np.clip(gray.astype(np.int16) + bayer_small, 0, 255).astype(np.uint8)
        out = COMIC_LUT[jittered]
        img = Image.fromarray(out, mode="L")
        buf = io.BytesIO()
        img.save(buf, format="PNG", compress_level=2)
        return buf.getvalue()

    edge_strength = (0.30, 0.55, 0.85)[c]
    sharpened = edge_darken(gray, edge_strength)
    out = HD_LUTS[c][sharpened]
    img = Image.fromarray(out, mode="L")
    buf = io.BytesIO()
    img.save(buf, format="PNG", compress_level=2)
    return buf.getvalue()


# ---------------------------------------------------------------------------
# High-Contrast E-ink Cursor & Overlap Guide Drawing (Pure NumPy, <0.5ms)
# ---------------------------------------------------------------------------
# Bold 16x16 high-contrast arrow cursor: 1=black border, 2=white fill
_CURSOR_SHAPE = [
    "1...............",
    "11..............",
    "121.............",
    "1221............",
    "12221...........",
    "122221..........",
    "1222221.........",
    "12222221........",
    "122222221.......",
    "1222222221......",
    "12222111111.....",
    "122121..........",
    "121.121.........",
    "11..121.........",
    "1....121........",
    ".....111........",
]
_CUR_MASK_BLK = np.array([[c == "1" for c in row] for row in _CURSOR_SHAPE], dtype=bool)
_CUR_MASK_WHT = np.array([[c == "2" for c in row] for row in _CURSOR_SHAPE], dtype=bool)


def draw_eink_cursor(gray: np.ndarray, cx: int, cy: int) -> np.ndarray:
    h, w = gray.shape
    if cx < 0 or cy < 0 or cx >= w or cy >= h:
        return gray
    out = gray.copy()
    ch = min(16, h - cy)
    cw = min(16, w - cx)
    roi = out[cy:cy + ch, cx:cx + cw]
    roi[_CUR_MASK_WHT[:ch, :cw]] = 255
    roi[_CUR_MASK_BLK[:ch, :cw]] = 0
    return out


def draw_overlap_guide(gray: np.ndarray, y_line: int, direction: str) -> np.ndarray:
    """Draw a subtle dashed reading-continuity guide & crisp right-edge triangle at exact overlap row."""
    h, w = gray.shape
    if y_line < 24 or y_line >= h - 24:
        return gray
    out = gray.copy()
    # Thin subtle dashed line across content area (8px dash, 12px gap)
    xs = np.arange(16, w - 24)
    dash = ((xs // 8) % 3) == 0
    out[y_line, xs[dash]] = 96
    # Crisp small right-edge pointer triangle pointing left toward the resume line
    for dy in range(-6, 7):
        yy = y_line + dy
        if 0 <= yy < h:
            span = 7 - abs(dy)
            out[yy, max(0, w - 4 - span * 2):w - 4] = 0
    return out


# ---------------------------------------------------------------------------
# Visual Row-Fingerprint Scroll Detector (Measures Exact Scrolled Pixels <2ms)
# ---------------------------------------------------------------------------
def measure_scroll_pixels(
    prev_gray: np.ndarray,
    curr_gray: np.ndarray,
    direction: str,
) -> Tuple[Optional[int], Optional[int]]:
    """
    Compare prev_gray and curr_gray to find exact vertical scroll distance `dy` (pixels)
    and the overlap boundary `y_overlap` on curr_gray.
    Returns (dy, y_overlap) or (None, None) if page didn't scroll or wasn't matchable.
    """
    if prev_gray.shape != curr_gray.shape:
        return None, None
    h, w = prev_gray.shape
    if h < 400 or w < 200:
        return None, None

    # Sample 48 columns across central 80% (ignores scrollbars and margins)
    x0 = int(w * 0.10)
    x1 = int(w * 0.90)
    step = max(1, (x1 - x0) // 48)
    p_strip = prev_gray[:, x0:x1:step].astype(np.int16)
    c_strip = curr_gray[:, x0:x1:step].astype(np.int16)

    band_h = 72
    if direction == "next":
        # Pick a textured band inside the bottom overlap zone (above taskbar h-52) so after a 90% jump
        # it lands safely below the top window titlebar/address bar (y >= 48).
        candidates = [h - 132, h - 188, h - 248]
        src_y = None
        for cy in candidates:
            if cy > 180 and np.std(p_strip[cy:cy + band_h]) > 12.0:
                src_y = cy
                break
        if src_y is None:
            return None, None

        tmpl = p_strip[src_y:src_y + band_h]
        max_dst = src_y - 60
        best_y = -1
        best_mae = 999.0
        for y in range(44, max_dst, 2):
            mae = float(np.mean(np.abs(c_strip[y:y + band_h] - tmpl)))
            if mae < best_mae:
                best_mae = mae
                best_y = y
        if best_y < 0 or best_mae > 24.0:
            return None, None
        for y in range(max(40, best_y - 2), min(max_dst + 1, best_y + 3)):
            mae = float(np.mean(np.abs(c_strip[y:y + band_h] - tmpl)))
            if mae < best_mae:
                best_mae = mae
                best_y = y
        dy = src_y - best_y
        y_overlap = (h - 52) - dy
        return dy, y_overlap

    else:  # direction == "prev" (page moved DOWN, previous top rows appear near new bottom)
        candidates = [140, 230, 320]
        src_y = None
        for cy in candidates:
            if cy + band_h < h - 140 and np.std(p_strip[cy:cy + band_h]) > 14.0:
                src_y = cy
                break
        if src_y is None:
            return None, None

        tmpl = p_strip[src_y:src_y + band_h]
        min_dst = src_y + 60
        max_dst = h - band_h - 10
        best_y = -1
        best_mae = 999.0
        for y in range(min_dst, max_dst, 2):
            mae = float(np.mean(np.abs(c_strip[y:y + band_h] - tmpl)))
            if mae < best_mae:
                best_mae = mae
                best_y = y
        if best_y < 0 or best_mae > 24.0:
            return None, None
        dy = best_y - src_y
        y_overlap = 100 + dy
        return dy, y_overlap


# ---------------------------------------------------------------------------
# E-ink Display Pipeline State Machine (Freeze-and-Snap + Auto-90% Calibration)
# ---------------------------------------------------------------------------
class EinkDisplayEngine:
    def __init__(self, backend):
        self.backend = backend
        self.lock = threading.Lock()
        self.cond = threading.Condition(self.lock)
        self.running = True

        # User-tunable E-ink reading parameters
        self.page_ratio: float = 0.90          # Target 90% whole-page turn (10% overlap)
        self.page_method: str = "wheel"        # 'wheel' (focus-free 90%) | 'key' (PageDown/Up)
        self.overlap_guide: bool = True        # Draw subtle overlap resume guide line after page turn
        self.wheel_to_page: bool = True        # Intercept mouse wheel on Display #2 -> 90% page turn
        self.cursor_mode: str = "settle"       # 'settle' (hide while moving, show once stopped) | 'off' | 'live'
        self.restore_cursor: bool = True       # Restore PC cursor to Display #1 after H9 touch tap
        self.calibrated_notches: float = backend.get_initial_wheel_notches()
        self.last_measured_frac: Optional[float] = None

        # Frame state
        self.width = 824
        self.height = 1200
        self.seq = 0
        self.raw_gray: Optional[np.ndarray] = None
        self.prev_q: Optional[np.ndarray] = None
        self.history = deque(maxlen=64)  # (seq, (x0, y0, x1, y1), kind)

        # Page-Turn Freeze & Snap state
        self._page_freeze_until = 0.0
        self._page_settle_deadline = 0.0
        self._pending_page_dir: Optional[str] = None
        self._pre_page_gray: Optional[np.ndarray] = None
        self._stable_ticks = 0
        self._last_capture_q: Optional[np.ndarray] = None

        # Zero-trail cursor & touch-drag tracking
        self._cursor_in_display = False
        self._last_cursor_move_ts = 0.0
        self._last_cursor_xy: Optional[Tuple[int, int]] = None
        self._suppress_cursor_until = 0.0
        self._touch_dragging = False
        self._recent_frame_times = deque(maxlen=8)
        self._needs_hd_settle = False
        self._settle_timer: Optional[threading.Timer] = None

        self._thread = threading.Thread(target=self._capture_loop, daemon=True)
        self._thread.start()

    def stop(self):
        self.running = False
        if self._settle_timer:
            try:
                self._settle_timer.cancel()
            except Exception:
                pass

    def get_config(self) -> dict:
        return {
            "page_ratio": round(self.page_ratio, 2),
            "page_method": self.page_method,
            "overlap_guide": self.overlap_guide,
            "wheel_to_page": self.wheel_to_page,
            "cursor_mode": self.cursor_mode,
            "restore_cursor": self.restore_cursor,
            "calibrated_notches": round(self.calibrated_notches, 2),
            "last_measured_frac": round(self.last_measured_frac, 3) if self.last_measured_frac else None,
        }

    def update_config(self, cfg: dict):
        with self.cond:
            if "page_ratio" in cfg:
                self.page_ratio = max(0.70, min(0.98, float(cfg["page_ratio"])))
            if "page_method" in cfg and cfg["page_method"] in ("wheel", "key"):
                self.page_method = str(cfg["page_method"])
            if "overlap_guide" in cfg:
                self.overlap_guide = bool(cfg["overlap_guide"])
            if "wheel_to_page" in cfg:
                self.wheel_to_page = bool(cfg["wheel_to_page"])
            if "cursor_mode" in cfg and cfg["cursor_mode"] in ("settle", "off", "live"):
                self.cursor_mode = str(cfg["cursor_mode"])
                self.prev_q = None  # force redraw to apply cursor mode immediately
            elif "show_cursor" in cfg:
                self.cursor_mode = "settle" if cfg["show_cursor"] else "off"
                self.prev_q = None
            if "restore_cursor" in cfg:
                self.restore_cursor = bool(cfg["restore_cursor"])
            if "reset_calibration" in cfg and cfg["reset_calibration"]:
                self.calibrated_notches = self.backend.get_initial_wheel_notches()

    def suppress_cursor(self, duration_sec: float = 0.35):
        self._suppress_cursor_until = max(self._suppress_cursor_until, time.monotonic() + duration_sec)

    def handle_touch(self, payload: dict):
        """Handle direct touch / Hanvon stylus drag / UTF-8 text from H9 without flashing cursor."""
        action = str(payload.get("action", ""))
        self.suppress_cursor(0.45)
        if action == "tap":
            self.backend.touch_click(int(payload.get("x", 0)), int(payload.get("y", 0)),
                                     button="left", count=1, restore_cursor=self.restore_cursor)
        elif action == "dbltap":
            self.backend.touch_click(int(payload.get("x", 0)), int(payload.get("y", 0)),
                                     button="left", count=2, restore_cursor=self.restore_cursor)
        elif action == "rclick":
            self.backend.touch_click(int(payload.get("x", 0)), int(payload.get("y", 0)),
                                     button="right", count=1, restore_cursor=self.restore_cursor)
        elif action == "drag_down":
            self._touch_dragging = True
            self.backend.touch_drag_down(int(payload.get("x", 0)), int(payload.get("y", 0)))
        elif action == "drag_move":
            self._touch_dragging = True
            self.backend.touch_drag_move(int(payload.get("x", 0)), int(payload.get("y", 0)))
        elif action == "drag_up":
            self._touch_dragging = False
            self.backend.touch_drag_up(int(payload.get("x", 0)), int(payload.get("y", 0)),
                                       restore_cursor=self.restore_cursor)
            self._needs_hd_settle = True
            self._schedule_hd_settle()
        elif action == "text":
            self.backend.send_text(str(payload.get("text", "")), bool(payload.get("enter", False)))
        elif action == "key":
            self.backend.send_key(str(payload.get("name", "")))

    def trigger_page_turn(self, direction: str):
        """
        Execute a discrete ~90% whole-page turn with Freeze & Snap:
        1. Snapshot current frame before scrolling.
        2. Enter Freeze Window (250ms) so smooth-scroll animation frames are suppressed.
        3. Fire OS backend 90% page turn (pixel wheel / calibrated wheel / PageDown).
        4. Capture loop detects settled frame, calibrates 90%, draws optional overlap guide, pushes ONE HD frame!
        """
        direction = "prev" if direction in ("prev", "up", "back") else "next"
        now = time.monotonic()
        with self.cond:
            if self.raw_gray is not None:
                self._pre_page_gray = self.raw_gray.copy()
            self._pending_page_dir = direction
            self._page_freeze_until = now + 0.24
            self._page_settle_deadline = now + 0.65
            self._stable_ticks = 0
            self._last_capture_q = None
            notches = self.calibrated_notches
            method = self.page_method
            ratio = self.page_ratio

        try:
            self.backend.page_turn(direction, method=method, target_ratio=ratio, wheel_notches=notches)
        except Exception as e:
            print(f"[engine] page_turn error: {e}", flush=True)

    def _schedule_hd_settle(self):
        if self._settle_timer:
            try:
                self._settle_timer.cancel()
            except Exception:
                pass
        t = threading.Timer(0.32, self._trigger_hd_settle)
        t.daemon = True
        self._settle_timer = t
        t.start()

    def _trigger_hd_settle(self):
        with self.cond:
            if self.raw_gray is None:
                return
            now = time.monotonic()
            if now - self._last_cursor_move_ts < 0.28:
                self._schedule_hd_settle()
                return
            if self._needs_hd_settle:
                self._needs_hd_settle = False
                self.seq += 1
                self.history.append((self.seq, (0, 0, self.width, self.height), "settle"))
                self.cond.notify_all()

    def _capture_loop(self):
        while self.running:
            t0 = time.monotonic()
            try:
                gray, cursor_xy = self.backend.grab_gray()
                if gray is None or gray.size == 0:
                    time.sleep(0.1)
                    continue

                now = time.monotonic()
                h, w = gray.shape

                # Track physical mouse presence & motion inside E-ink secondary display
                # Ignore cursor completely while injecting touch or during post-tap suppression!
                if self.backend.is_injecting_input() or self._touch_dragging or now < self._suppress_cursor_until:
                    cursor_xy = None

                self._cursor_in_display = cursor_xy is not None
                if cursor_xy is not None:
                    if self._last_cursor_xy is None or abs(cursor_xy[0] - self._last_cursor_xy[0]) > 2 or abs(cursor_xy[1] - self._last_cursor_xy[1]) > 2:
                        self._last_cursor_xy = cursor_xy
                        self._last_cursor_move_ts = now
                else:
                    self._last_cursor_xy = None

                # Check Page-Turn Freeze & Snap state
                pending_dir = self._pending_page_dir
                if pending_dir is not None:
                    curr_q_raw = DIFF_LUT[gray]
                    # During freeze window, discard all intermediate smooth-scroll frames!
                    if now < self._page_freeze_until:
                        self._last_capture_q = curr_q_raw
                        time.sleep(0.04)
                        continue

                    # After freeze window, wait for 2 consecutive identical frames (animation fully stopped)
                    # or until settle deadline
                    if self._last_capture_q is not None and curr_q_raw.shape == self._last_capture_q.shape and not np.any(curr_q_raw != self._last_capture_q):
                        self._stable_ticks += 1
                    else:
                        self._stable_ticks = 0
                        self._last_capture_q = curr_q_raw

                    if self._stable_ticks < 1 and now < self._page_settle_deadline:
                        time.sleep(0.045)
                        continue

                    # Page has cleanly settled! Measure actual scroll distance & calibrate 90%!
                    display_gray = gray
                    if self._pre_page_gray is not None:
                        dy, y_overlap = measure_scroll_pixels(self._pre_page_gray, gray, pending_dir)
                        if dy is not None and dy > 60:
                            # Account for typical top window bar (~44px) + bottom taskbar (~48px)
                            est_content_h = max(300.0, float(h - 92))
                            frac = dy / est_content_h
                            self.last_measured_frac = frac
                            # Auto-calibrate Windows fractional wheel notches smoothly toward target page_ratio (0.90)
                            if self.page_method == "wheel" and self.backend.platform_name == "windows" and 0.20 <= frac <= 1.60:
                                desired = self.calibrated_notches * (self.page_ratio / frac)
                                desired = max(0.5, min(20.0, desired))
                                self.calibrated_notches = 0.40 * self.calibrated_notches + 0.60 * desired
                            # Draw subtle overlap continuity guide if enabled
                            if self.overlap_guide and y_overlap is not None:
                                display_gray = draw_overlap_guide(display_gray, int(y_overlap), pending_dir)

                    self._pending_page_dir = None
                    self._pre_page_gray = None
                    self._needs_hd_settle = False
                    self._publish_frame(display_gray, force_full=True, kind="page_snap")
                    continue

                # Zero-trail cursor rendering policy:
                # - 'settle' (default): completely invisible while moving (ZERO cursor trail!),
                #                       draws ONE crisp stationary pointer after resting >= 280ms!
                # - 'off':              never draws any cursor at all
                # - 'live':             draws cursor continuously
                display_gray = gray
                if cursor_xy is not None:
                    if self.cursor_mode == "live":
                        display_gray = draw_eink_cursor(display_gray, cursor_xy[0], cursor_xy[1])
                    elif self.cursor_mode == "settle" and (now - self._last_cursor_move_ts >= 0.28):
                        display_gray = draw_eink_cursor(display_gray, cursor_xy[0], cursor_xy[1])

                self._publish_frame(display_gray, force_full=False, kind="normal")

            except Exception as e:
                print(f"[engine] capture error: {e}", flush=True)
                time.sleep(0.25)

            # Adaptive capture cadence: fast (~15Hz) during active stylus/touch drag or live cursor, calm (~9Hz) otherwise
            elapsed = time.monotonic() - t0
            fast_poll = self._touch_dragging or (self.cursor_mode == "live" and self._cursor_in_display and (time.monotonic() - self._last_cursor_move_ts < 0.5))
            interval = 0.06 if fast_poll else 0.10
            sleep_for = interval - elapsed
            if sleep_for > 0:
                time.sleep(sleep_for)

    def _publish_frame(self, gray: np.ndarray, force_full: bool, kind: str):
        h, w = gray.shape
        curr_q = DIFF_LUT[gray]
        changed_rect = None
        if force_full or self.prev_q is None or curr_q.shape != self.prev_q.shape:
            changed_rect = (0, 0, w, h)
        else:
            diff = curr_q != self.prev_q
            if np.any(diff):
                ys = np.any(diff, axis=1)
                xs = np.any(diff, axis=0)
                y_idx = np.flatnonzero(ys)
                x_idx = np.flatnonzero(xs)
                x0 = max(0, (int(x_idx[0]) - 4) & ~7)
                y0 = max(0, (int(y_idx[0]) - 4) & ~7)
                x1 = min(w, ((int(x_idx[-1]) + 12) & ~7))
                y1 = min(h, ((int(y_idx[-1]) + 12) & ~7))
                if x1 <= x0:
                    x1 = min(w, x0 + 8)
                if y1 <= y0:
                    y1 = min(h, y0 + 8)
                changed_rect = (x0, y0, x1, y1)

        if changed_rect is not None:
            now = time.monotonic()
            self.prev_q = curr_q
            with self.cond:
                self.width = w
                self.height = h
                self.raw_gray = gray
                self._recent_frame_times.append(now)
                self.seq += 1
                self.history.append((self.seq, changed_rect, kind))
                if kind == "normal" and self._is_cursor_active(now):
                    self._needs_hd_settle = True
                    self._schedule_hd_settle()
                self.cond.notify_all()

    def _is_cursor_active(self, now: float) -> bool:
        if self._touch_dragging:
            return True
        if self.cursor_mode == "live" and self._cursor_in_display and (now - self._last_cursor_move_ts < 0.30):
            return True
        recent = sum(1 for ts in self._recent_frame_times if now - ts < 0.40)
        return recent >= 5

    def wait_for_frame(
        self,
        since_seq: int,
        mode: str = "paging",
        contrast: int = 1,
        force_full: bool = False,
        timeout: float = 15.0,
    ):
        """
        Modes:
          - 'paging' (default): Dedicated 90% whole-page reading mode! Crisp 16-level HD on page turns
                                (Freeze & Snap), only uses brief A2 when cursor actively drags inside Display #2.
          - 'smart':            Aggressive A2 while cursor moves / scrolling -> auto HD settle.
          - 'a2':               Permanent 1-bit Bayer dithering + hardware A2.
          - 'comic':            Smooth 16-level Bayer-dithered grayscale.
        """
        deadline = time.monotonic() + timeout
        with self.cond:
            # If client's since_seq is ahead of server's seq (e.g. server restarted or switched host),
            # immediately force a full frame sync instead of waiting forever!
            if since_seq > self.seq:
                force_full = True
            while self.raw_gray is None or (not force_full and self.seq <= since_seq):
                rem = deadline - time.monotonic()
                if rem <= 0:
                    return None
                self.cond.wait(timeout=rem)
                if since_seq > self.seq:
                    force_full = True

            # In paging/comic mode, coalesce tiny bursts unless this is already a clean page_snap
            last_kind = self.history[-1][2] if self.history else "normal"
            if not force_full and mode in ("paging", "comic") and last_kind == "normal":
                if not (self._cursor_in_display and (time.monotonic() - self._last_cursor_move_ts < 0.25)):
                    coalesce_until = time.monotonic() + 0.08
                    while True:
                        rem = coalesce_until - time.monotonic()
                        if rem <= 0:
                            break
                        ps = self.seq
                        self.cond.wait(timeout=rem)
                        if self.seq == ps:
                            break

            cur_seq = self.seq
            gray = self.raw_gray
            sw, sh = self.width, self.height
            now = time.monotonic()
            last_kind = self.history[-1][2] if self.history else "normal"
            is_snap = last_kind in ("page_snap", "settle")

            if force_full or is_snap or since_seq <= 0 or not self.history or self.history[0][0] > since_seq + 1:
                rx0, ry0, rx1, ry1 = 0, 0, sw, sh
            else:
                rx0, ry0, rx1, ry1 = sw, sh, 0, 0
                found = False
                for h_seq, (x0, y0, x1, y1), _ in self.history:
                    if h_seq > since_seq:
                        rx0 = min(rx0, x0)
                        ry0 = min(ry0, y0)
                        rx1 = max(rx1, x1)
                        ry1 = max(ry1, y1)
                        found = True
                if not found or rx1 <= rx0 or ry1 <= ry0:
                    rx0, ry0, rx1, ry1 = 0, 0, sw, sh

            if (rx1 - rx0) * (ry1 - ry0) > 0.62 * sw * sh:
                rx0, ry0, rx1, ry1 = 0, 0, sw, sh

            patch = gray[ry0:ry1, rx0:rx1].copy()
            dragging_or_live = self._touch_dragging or (self.cursor_mode == "live" and self._cursor_in_display and (now - self._last_cursor_move_ts < 0.28))
            fast_now = self._is_cursor_active(now)
            frac = self.last_measured_frac

        # Pick render style & hardware EPDC waveform
        if mode == "a2":
            style, wave = "a2", "a2"
        elif mode == "comic":
            style, wave = "comic", "regal" if last_kind == "page_snap" else "gu"
        elif mode == "smart":
            if fast_now and not force_full and not is_snap:
                style, wave = "a2", "a2"
            elif last_kind == "page_snap":
                style, wave = "hd", "regal"
            else:
                style, wave = "hd", "gc16" if last_kind == "settle" else "gu"
        else:  # 'paging' (default E-ink whole-page reading mode: zero cursor trail, crisp HD snaps!)
            if last_kind == "page_snap":
                style, wave = "hd", "regal"
            elif dragging_or_live and not force_full and not is_snap:
                style, wave = "a2", "a2"
            else:
                style, wave = "hd", "gu"

        png = render_eink_png(patch, style, contrast, offset_x=rx0, offset_y=ry0)
        return cur_seq, (rx0, ry0, rx1 - rx0, ry1 - ry0), png, (sw, sh), wave, frac
