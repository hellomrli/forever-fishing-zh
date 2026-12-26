"""Read a window's own pixels rather than the screen area it sits on, so the game is still seen
while another window covers it on Windows (PrintWindow)."""

from __future__ import annotations

from collections.abc import Callable

import numpy as np

from wowfish.capture import Box, WindowRef

MINIMIZED = "无法读取窗口 {title} 的画面；请确认游戏未最小化"


class WindowPixelsCapturer:
    def __init__(
        self, snapshot: Callable[[WindowRef], np.ndarray | None], missing: str = MINIMIZED
    ) -> None:
        self._snapshot = snapshot
        self._missing = missing
        self._window: WindowRef | None = None

    def open(self, window: WindowRef) -> None:
        self._window = window

    def update_window(self, window: WindowRef) -> None:
        self._window = window

    def grab(self, box: Box | None = None) -> np.ndarray:
        if self._window is None:
            raise RuntimeError("capturer is not open")
        frame = self._snapshot(self._window)
        if frame is None:
            raise RuntimeError(self._missing.format(title=repr(self._window.title)))
        if box is None:
            return frame
        x, y, w, h = box
        return frame[y : y + h, x : x + w].copy()

    def close(self) -> None:
        self._window = None
