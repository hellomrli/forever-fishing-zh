"""Windows window lookup and background PrintWindow capture through user32/gdi32."""

from __future__ import annotations

import contextlib
import ctypes
import sys
from dataclasses import replace
from functools import cache
from typing import Any

from wowfish.capture import Box, WindowRef, title_matches

DWMWA_CLOAKED = 14
GW_OWNER = 4
GWL_EXSTYLE = -20
WS_EX_TOOLWINDOW = 0x80


def client_rect_to_box(left: int, top: int, right: int, bottom: int, sx: int, sy: int) -> Box:
    """GetClientRect (0, 0, right, bottom) plus the client origin on screen (sx, sy) -> a Box."""
    return sx + left, sy + top, right - left, bottom - top


def set_dpi_aware() -> None:
    """Ask for per-monitor DPI awareness so client rectangles are in physical pixels."""
    if sys.platform != "win32":
        return
    try:
        ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))  # PER_MONITOR_V2
    except Exception:
        with contextlib.suppress(Exception):
            ctypes.windll.shcore.SetProcessDpiAwareness(2)


def find_window_win32(title_substring: str) -> WindowRef | None:
    found = list_windows_win32(title_substring)
    exact = [w for w in found if w.title.lower() == title_substring.lower()]
    return max(exact or found, key=lambda r: r.width * r.height, default=None)


def _is_cloaked(hwnd: int) -> bool:
    """True when DWM cloaks the window (e.g. a UWP app on another virtual desktop)."""
    from ctypes import wintypes

    value = wintypes.DWORD(0)
    try:
        ctypes.windll.dwmapi.DwmGetWindowAttribute(
            wintypes.HWND(hwnd), DWMWA_CLOAKED, ctypes.byref(value), ctypes.sizeof(value)
        )
    except Exception:
        return False
    return bool(value.value)


def list_windows_win32(title_substring: str = "") -> list[WindowRef]:
    if sys.platform != "win32":
        return []
    from ctypes import wintypes

    set_dpi_aware()
    user32: Any = ctypes.windll.user32
    user32.IsWindowVisible.argtypes = [wintypes.HWND]
    user32.GetWindow.argtypes = [wintypes.HWND, ctypes.c_uint]
    user32.GetWindow.restype = wintypes.HWND
    user32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
    user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.GetClientRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    user32.ClientToScreen.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.POINT)]
    user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.IsIconic.argtypes = [wintypes.HWND]
    found: list[WindowRef] = []
    proto = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def visit(hwnd: int, _lparam: int) -> bool:
        if not user32.IsWindowVisible(hwnd) or user32.GetWindow(hwnd, GW_OWNER):
            return True
        if user32.GetWindowLongW(hwnd, GWL_EXSTYLE) & WS_EX_TOOLWINDOW or _is_cloaked(hwnd):
            return True
        n = user32.GetWindowTextLengthW(hwnd)
        if n <= 0:
            return True
        buf = ctypes.create_unicode_buffer(n + 1)
        user32.GetWindowTextW(hwnd, buf, n + 1)
        title = buf.value
        if not title_matches(title, title_substring):
            return True
        class_name = ctypes.create_unicode_buffer(256)
        user32.GetClassNameW(hwnd, class_name, 256)
        if class_name.value in ("Chrome_WidgetWin_1", "MozillaWindowClass"):
            return True
        rect = wintypes.RECT()
        if not user32.GetClientRect(hwnd, ctypes.byref(rect)):
            return True
        origin = wintypes.POINT(0, 0)
        user32.ClientToScreen(hwnd, ctypes.byref(origin))
        x, y, w, h = client_rect_to_box(
            rect.left, rect.top, rect.right, rect.bottom, origin.x, origin.y
        )
        pid = wintypes.DWORD(0)
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        found.append(
            WindowRef(
                title,
                int(pid.value) or None,
                x,
                y,
                w,
                h,
                handle=int(hwnd),
                minimized=bool(user32.IsIconic(hwnd)),
            )
        )
        return True

    user32.EnumWindows(proto(visit), 0)
    found = [f for f in found if f.width > 0 and f.height > 0]
    return sorted(found, key=lambda r: r.width * r.height, reverse=True)


def refresh_window_win32(window: WindowRef) -> WindowRef | None:
    """Refresh by HWND and PID; minimizing pauses capture without dropping the binding."""
    if sys.platform != "win32" or window.handle is None:
        return None
    from ctypes import wintypes

    user32 = ctypes.windll.user32
    user32.IsWindow.argtypes = [wintypes.HWND]
    user32.IsIconic.argtypes = [wintypes.HWND]
    user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user32.GetClientRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    user32.ClientToScreen.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.POINT)]
    user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
    user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    handle = window.handle
    if not user32.IsWindow(handle):
        return None
    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(handle, ctypes.byref(pid))
    if int(pid.value) != window.pid:
        return None
    if user32.IsIconic(handle):
        return replace(window, minimized=True)
    rect, origin = wintypes.RECT(), wintypes.POINT(0, 0)
    if not user32.GetClientRect(handle, ctypes.byref(rect)) or not user32.ClientToScreen(
        handle, ctypes.byref(origin)
    ):
        return None
    title = ctypes.create_unicode_buffer(user32.GetWindowTextLengthW(handle) + 1)
    user32.GetWindowTextW(handle, title, len(title))
    x, y, w, h = client_rect_to_box(
        rect.left, rect.top, rect.right, rect.bottom, origin.x, origin.y
    )
    if w <= 0 or h <= 0:
        return replace(window, minimized=True)
    return replace(
        window, title=title.value or window.title, left=x, top=y, width=w, height=h, minimized=False
    )


class _BitmapInfoHeader(ctypes.Structure):
    _fields_ = [
        ("biSize", ctypes.c_uint32),
        ("biWidth", ctypes.c_int32),
        ("biHeight", ctypes.c_int32),
        ("biPlanes", ctypes.c_uint16),
        ("biBitCount", ctypes.c_uint16),
        ("biCompression", ctypes.c_uint32),
        ("biSizeImage", ctypes.c_uint32),
        ("biXPelsPerMeter", ctypes.c_int32),
        ("biYPelsPerMeter", ctypes.c_int32),
        ("biClrUsed", ctypes.c_uint32),
        ("biClrImportant", ctypes.c_uint32),
    ]


def _top_down_header(width: int, height: int) -> _BitmapInfoHeader:
    return _BitmapInfoHeader(ctypes.sizeof(_BitmapInfoHeader), width, -height, 1, 32, 0)


@cache
def _gdi() -> tuple[Any, Any]:
    from ctypes import wintypes

    user32: Any = ctypes.windll.user32
    gdi32: Any = ctypes.windll.gdi32
    vp = ctypes.c_void_p
    for fn, args, res in (
        (user32.GetDC, [wintypes.HWND], vp),
        (user32.ReleaseDC, [wintypes.HWND, vp], ctypes.c_int),
        (user32.PrintWindow, [wintypes.HWND, vp, ctypes.c_uint], wintypes.BOOL),
        (user32.IsIconic, [wintypes.HWND], wintypes.BOOL),
        (user32.GetClientRect, [wintypes.HWND, ctypes.POINTER(wintypes.RECT)], wintypes.BOOL),
        (gdi32.CreateCompatibleDC, [vp], vp),
        (gdi32.CreateCompatibleBitmap, [vp, ctypes.c_int, ctypes.c_int], vp),
        (gdi32.SelectObject, [vp, vp], vp),
        (
            gdi32.GetDIBits,
            [vp, vp, ctypes.c_uint, ctypes.c_uint, vp, vp, ctypes.c_uint],
            ctypes.c_int,
        ),
        (gdi32.DeleteObject, [vp], wintypes.BOOL),
        (gdi32.DeleteDC, [vp], wintypes.BOOL),
    ):
        fn.argtypes, fn.restype = args, res
    return user32, gdi32


def snapshot_win32(hwnd: int) -> Any:
    """The window's client area as BGR, drawn by the window itself (PrintWindow), so it shows
    even when covered; None when minimized or when the window will not draw."""
    if sys.platform != "win32":
        return None
    from ctypes import wintypes

    import numpy as np

    user32, gdi32 = _gdi()
    rect = wintypes.RECT()
    if user32.IsIconic(hwnd) or not user32.GetClientRect(hwnd, ctypes.byref(rect)):
        return None
    w, h = rect.right - rect.left, rect.bottom - rect.top
    if w <= 0 or h <= 0:
        return None
    window_dc = user32.GetDC(hwnd)
    if not window_dc:
        return None
    mem_dc = gdi32.CreateCompatibleDC(window_dc)
    bitmap = gdi32.CreateCompatibleBitmap(window_dc, w, h)
    old = gdi32.SelectObject(mem_dc, bitmap)
    try:
        if not user32.PrintWindow(hwnd, mem_dc, 1 | 2):  # PW_CLIENTONLY | PW_RENDERFULLCONTENT
            return None
        gdi32.SelectObject(mem_dc, old)
        header = _top_down_header(w, h)
        buf = ctypes.create_string_buffer(w * h * 4)
        if not gdi32.GetDIBits(mem_dc, bitmap, 0, h, buf, ctypes.byref(header), 0):
            return None
        return np.frombuffer(buf, dtype=np.uint8).reshape(h, w, 4)[:, :, :3].copy()
    finally:
        gdi32.SelectObject(mem_dc, old)
        gdi32.DeleteObject(bitmap)
        gdi32.DeleteDC(mem_dc)
        user32.ReleaseDC(hwnd, window_dc)
