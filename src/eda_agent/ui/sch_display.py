# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
# Copyright (c) 2026 Vincent Himpe <vincent.himpe@gmail.com>
"""A dark schematic editor ON THIS SCREEN ONLY.

Altium draws the schematic canvas light whatever its UI theme: the sheet's
own colour, every object's colour and the grey-to-white area round the
sheet. Object colours live in the document, so recolouring them changes
the file for everyone who opens it, and the area round the sheet has no
setting at all. This changes none of it. It changes what reaches the
screen.

A click-through, never-activated window sits exactly over the visible
schematic canvas (Altium's child window of class ``SchView``: a sheet, or
a schematic library's symbol view) and shows that area through the
Windows magnification interface with a colour transform: invert, then
turn the hue half way round. Brightness flips and the hue stays: a white
sheet goes black, black lines and text go light, navy goes light blue,
a pastel fill becomes a dark tint of its own colour. Nothing in Altium,
its preferences or any document changes, so every save is safe.

The window shows only while Altium is the foreground application and a
schematic canvas is visible, and it follows the canvas when it moves,
resizes or another document comes in front. It runs as its own process,
one at a time, found by its window class::

    python -m eda_agent.ui.sch_display

``running`` / ``start`` / ``stop`` drive it; ``app_sch_display`` is the
tool. Windows only.

What it cannot help: selection and highlight colours invert with the
rest, and a menu or dialog that opens over the canvas shows inverted
while it is there (the window is topmost over the canvas).
"""
from __future__ import annotations

import os
import subprocess
import sys
import time
from typing import Any, Callable, Optional, Sequence

#: The overlay's window class: how a second start, ``running`` and
#: ``stop`` find the one that runs.
HOST_CLASS = "EdaAgentSchematicDarkDisplay"

#: Altium's schematic canvas, for a sheet and for a library's symbol view.
CANVAS_CLASS = "SchView"

#: Altium's executable: the overlay shows only over its windows.
ALTIUM_EXE = "x2.exe"

#: How often the canvas is followed and redrawn, in milliseconds.
TICK_MS = 25

#: [r g b a 1] x M, row vectors as the magnification interface applies
#: them: invert (1 - x), then turn the hue 180 degrees. On grey the two
#: cancel to a plain inversion; on a colour the hue survives.
SMART_INVERT = (
    0.3333333, -0.6666667, -0.6666667, 0.0, 0.0,
    -0.6666667, 0.3333333, -0.6666667, 0.0, 0.0,
    -0.6666667, -0.6666667, 0.3333333, 0.0, 0.0,
    0.0, 0.0, 0.0, 1.0, 0.0,
    1.0, 1.0, 1.0, 0.0, 1.0,
)

#: The smallest canvas worth covering, in pixels each way (a collapsed
#: view reports a sliver).
MIN_SIDE = 50

WM_CLOSE = 0x0010


def transform(rgb: Sequence[float],
              matrix: Sequence[float] = SMART_INVERT) -> tuple[float, float, float]:
    """One colour (0..1 per channel) through the colour matrix, clamped as
    the screen would show it."""
    row = (rgb[0], rgb[1], rgb[2], 1.0, 1.0)
    out = []
    for col in range(3):
        v = sum(row[i] * matrix[i * 5 + col] for i in range(5))
        out.append(min(1.0, max(0.0, v)))
    return out[0], out[1], out[2]


def pick_canvas(candidates: Sequence[tuple[Any, str, bool, tuple[int, int, int, int]]]):
    """The canvas to cover: of ``(handle, class, visible, (left, top,
    right, bottom))``, the visible ``SchView`` with the largest area, or
    None."""
    best, area = None, 0
    for handle, cls, visible, (left, top, right, bottom) in candidates:
        if not visible or cls != CANVAS_CLASS:
            continue
        a = max(0, right - left) * max(0, bottom - top)
        if a > area:
            best, area = handle, a
    return best


def placement(altium_in_front: bool,
              rect: Optional[tuple[int, int, int, int]]) -> Optional[tuple[int, int, int, int]]:
    """Where the overlay goes this tick, as (left, top, width, height), or
    None to hide it: hidden unless Altium is in front and shows a canvas
    of at least ``MIN_SIDE`` pixels each way."""
    if not altium_in_front or rect is None:
        return None
    left, top, right, bottom = rect
    w, h = right - left, bottom - top
    if w < MIN_SIDE or h < MIN_SIDE:
        return None
    return left, top, w, h


# ---------------------------------------------------------------- control
def _user32():
    import ctypes
    from ctypes import wintypes as W
    u = ctypes.WinDLL("user32", use_last_error=True)
    u.FindWindowW.restype = W.HWND
    u.FindWindowW.argtypes = [W.LPCWSTR, W.LPCWSTR]
    u.PostMessageW.argtypes = [W.HWND, W.UINT, W.WPARAM, W.LPARAM]
    return u


def supported() -> bool:
    """Windows only: the overlay is a Windows window."""
    return sys.platform == "win32"


def running() -> bool:
    """Whether the dark display runs (its window exists)."""
    if not supported():
        return False
    return bool(_user32().FindWindowW(HOST_CLASS, None))


def _python() -> str:
    """The interpreter to start it with: pythonw beside this one when there
    is one, so no console window opens."""
    exe = sys.executable
    quiet = os.path.join(os.path.dirname(exe), "pythonw.exe")
    return quiet if os.path.isfile(quiet) else exe


def start(wait: float = 5.0, launch: Optional[Callable[[list], Any]] = None,
          is_running: Callable[[], bool] = running) -> bool:
    """Start the dark display unless it runs. True once it runs.

    ``launch`` (default: a detached process with no window) and
    ``is_running`` are for tests."""
    if is_running():
        return True
    if launch is None:
        def launch(argv):
            flags = 0x00000008 | 0x00000200 | 0x08000000   # detached, own group, no window
            return subprocess.Popen(argv, close_fds=True, creationflags=flags)
    launch([_python(), "-m", "eda_agent.ui.sch_display"])
    end = time.monotonic() + wait
    while time.monotonic() < end:
        if is_running():
            return True
        time.sleep(0.05)
    return is_running()


def stop(wait: float = 3.0, is_running: Callable[[], bool] = running,
         close: Optional[Callable[[], None]] = None) -> bool:
    """Stop the dark display. True once it is gone (or was not running)."""
    if not is_running():
        return True
    if close is None:
        def close():
            u = _user32()
            handle = u.FindWindowW(HOST_CLASS, None)
            if handle:
                u.PostMessageW(handle, WM_CLOSE, 0, 0)
    close()
    end = time.monotonic() + wait
    while time.monotonic() < end:
        if not is_running():
            return True
        time.sleep(0.05)
    return not is_running()


# ---------------------------------------------------------------- the overlay
def main() -> int:     # pragma: no cover - a window on the desktop
    """Run the overlay until its window is closed. 0 at once when one runs."""
    import ctypes
    from ctypes import wintypes as W

    if not supported() or running():
        return 0
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    mag = ctypes.WinDLL("Magnification", use_last_error=True)
    try:
        user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))   # per monitor v2
    except AttributeError:
        pass

    LRESULT = ctypes.c_ssize_t
    WNDPROC = ctypes.WINFUNCTYPE(LRESULT, W.HWND, W.UINT, W.WPARAM, W.LPARAM)
    ENUMPROC = ctypes.WINFUNCTYPE(W.BOOL, W.HWND, W.LPARAM)

    class WNDCLASSEX(ctypes.Structure):
        _fields_ = [("cbSize", W.UINT), ("style", W.UINT), ("lpfnWndProc", WNDPROC),
                    ("cbClsExtra", ctypes.c_int), ("cbWndExtra", ctypes.c_int),
                    ("hInstance", W.HINSTANCE), ("hIcon", W.HICON),
                    ("hCursor", W.HANDLE), ("hbrBackground", W.HBRUSH),
                    ("lpszMenuName", W.LPCWSTR), ("lpszClassName", W.LPCWSTR),
                    ("hIconSm", W.HICON)]

    class MAGTRANSFORM(ctypes.Structure):
        _fields_ = [("v", ctypes.c_float * 9)]

    class MAGCOLOREFFECT(ctypes.Structure):
        _fields_ = [("t", ctypes.c_float * 25)]

    user32.DefWindowProcW.restype = LRESULT
    user32.DefWindowProcW.argtypes = [W.HWND, W.UINT, W.WPARAM, W.LPARAM]
    user32.CreateWindowExW.restype = W.HWND
    user32.CreateWindowExW.argtypes = [W.DWORD, W.LPCWSTR, W.LPCWSTR, W.DWORD,
                                       ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                       ctypes.c_int, W.HWND, W.HMENU, W.HINSTANCE,
                                       W.LPVOID]
    user32.GetClassNameW.argtypes = [W.HWND, W.LPWSTR, ctypes.c_int]
    user32.SetWindowPos.argtypes = [W.HWND, W.HWND, ctypes.c_int, ctypes.c_int,
                                    ctypes.c_int, ctypes.c_int, W.UINT]
    user32.GetAncestor.restype = W.HWND
    user32.GetAncestor.argtypes = [W.HWND, W.UINT]
    user32.GetForegroundWindow.restype = W.HWND
    mag.MagSetWindowSource.argtypes = [W.HWND, W.RECT]
    mag.MagSetWindowTransform.argtypes = [W.HWND, ctypes.POINTER(MAGTRANSFORM)]
    mag.MagSetColorEffect.argtypes = [W.HWND, ctypes.POINTER(MAGCOLOREFFECT)]
    mag.MagSetWindowFilterList.argtypes = [W.HWND, W.DWORD, ctypes.c_int,
                                           ctypes.POINTER(W.HWND)]

    WS_POPUP, WS_CHILD, WS_VISIBLE = 0x80000000, 0x40000000, 0x10000000
    # topmost, layered, click-through, tool window, never activated
    EX_STYLE = 0x8 | 0x80000 | 0x20 | 0x80 | 0x08000000
    SWP_NOSIZE, SWP_NOMOVE, SWP_NOZORDER, SWP_NOACTIVATE = 0x1, 0x2, 0x4, 0x10
    SWP_SHOWWINDOW, SWP_HIDEWINDOW = 0x40, 0x80
    HWND_TOPMOST = W.HWND(-1)
    WM_TIMER, WM_DESTROY = 0x113, 0x2
    GA_ROOTOWNER = 3

    def class_of(handle):
        buf = ctypes.create_unicode_buffer(128)
        user32.GetClassNameW(handle, buf, 128)
        return buf.value

    def rect_of(handle):
        r = W.RECT()
        user32.GetWindowRect(handle, ctypes.byref(r))
        return r.left, r.top, r.right, r.bottom

    exe_names: dict = {}

    def is_altium(handle):
        pid = W.DWORD()
        user32.GetWindowThreadProcessId(handle, ctypes.byref(pid))
        if pid.value not in exe_names:
            name = ""
            proc = kernel32.OpenProcess(0x1000, False, pid.value)   # limited query
            if proc:
                buf = ctypes.create_unicode_buffer(520)
                size = W.DWORD(520)
                if kernel32.QueryFullProcessImageNameW(proc, 0, buf, ctypes.byref(size)):
                    name = os.path.basename(buf.value).lower()
                kernel32.CloseHandle(proc)
            if len(exe_names) > 64:
                exe_names.clear()
            exe_names[pid.value] = name
        return exe_names[pid.value] == ALTIUM_EXE

    def canvas_of(top):
        seen = []

        def each(handle, _):
            cls = class_of(handle)
            if cls == CANVAS_CLASS:
                seen.append((handle, cls, bool(user32.IsWindowVisible(handle)),
                             rect_of(handle)))
            return True
        user32.EnumChildWindows(top, ENUMPROC(each), 0)
        return pick_canvas(seen)

    if not mag.MagInitialize():
        return 1
    state = {"shown": False, "last": None}

    def tick():
        front = user32.GetForegroundWindow()
        top = user32.GetAncestor(front, GA_ROOTOWNER) if front else None
        in_front = bool(top) and is_altium(top)
        canvas = canvas_of(top) if in_front else None
        rect = rect_of(canvas) if canvas else None
        place = placement(in_front, rect)
        if place is None:
            if state["shown"]:
                user32.SetWindowPos(host, None, 0, 0, 0, 0, SWP_HIDEWINDOW
                                    | SWP_NOACTIVATE | SWP_NOSIZE | SWP_NOMOVE
                                    | SWP_NOZORDER)
                state["shown"] = False
            return
        if place != state["last"] or not state["shown"]:
            left, top_px, w, h = place
            user32.SetWindowPos(host, HWND_TOPMOST, left, top_px, w, h,
                                SWP_NOACTIVATE | SWP_SHOWWINDOW)
            user32.SetWindowPos(lens, None, 0, 0, w, h, SWP_NOACTIVATE | SWP_NOZORDER)
            state["last"], state["shown"] = place, True
        mag.MagSetWindowSource(lens, W.RECT(*rect))
        user32.InvalidateRect(lens, None, True)

    def wndproc(handle, msg, wp, lp):
        if msg == WM_TIMER:
            try:
                tick()
            except Exception:   # noqa: BLE001 - one bad tick must not end the display
                pass
            return 0
        if msg == WM_DESTROY:
            user32.PostQuitMessage(0)
            return 0
        return user32.DefWindowProcW(handle, msg, wp, lp)

    proc = WNDPROC(wndproc)
    instance = kernel32.GetModuleHandleW(None)
    cls = WNDCLASSEX(ctypes.sizeof(WNDCLASSEX), 0, proc, 0, 0, instance, None, None,
                     None, None, HOST_CLASS, None)
    user32.RegisterClassExW(ctypes.byref(cls))
    host = user32.CreateWindowExW(EX_STYLE, HOST_CLASS, "Dark schematic display",
                                  WS_POPUP, 0, 0, 10, 10, None, None, instance, None)
    lens = user32.CreateWindowExW(0, "Magnifier", "", WS_CHILD | WS_VISIBLE,
                                  0, 0, 10, 10, host, None, instance, None)
    if not host or not lens:
        mag.MagUninitialize()
        return 1
    user32.SetLayeredWindowAttributes(host, 0, 255, 2)       # opaque
    same_size = MAGTRANSFORM((ctypes.c_float * 9)(1, 0, 0, 0, 1, 0, 0, 0, 1))
    mag.MagSetWindowTransform(lens, ctypes.byref(same_size))
    effect = MAGCOLOREFFECT((ctypes.c_float * 25)(*SMART_INVERT))
    mag.MagSetColorEffect(lens, ctypes.byref(effect))
    # The lens must never see itself, or it shows its own picture again.
    mag.MagSetWindowFilterList(lens, 0, 1, (W.HWND * 1)(host))
    user32.SetTimer(host, 1, TICK_MS, None)
    msg = W.MSG()
    while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
        user32.TranslateMessage(ctypes.byref(msg))
        user32.DispatchMessageW(ctypes.byref(msg))
    mag.MagUninitialize()
    return 0


if __name__ == "__main__":     # pragma: no cover
    sys.exit(main())
