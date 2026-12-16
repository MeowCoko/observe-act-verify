#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""screenshot.py - WGC 截图平台库（不对外暴露 CLI）。

- capture_once()：建立 WGC 会话并获取一帧（BGRA ndarray），可捕获后台或遮挡窗口
- list_monitors() / list_windows()：枚举捕获目标
- crop_frame()：在原始帧上裁剪（先裁剪后编码，避免二次解码）

平台：Windows 10 1903+ 与 Windows 11；依赖 windows-capture（自动引入 numpy 与 opencv）。
最小化窗口无 DWM 合成帧，无法捕获。
"""
from __future__ import annotations

import logging
import os
import threading

logger = logging.getLogger("screenshot")
IS_WINDOWS = os.name == "nt"
DEFAULT_TIMEOUT = 10.0


class SkillError(Exception):
    """平台层可预期错误；上层 perception 会转换为带错误码的 GuiError。"""


def list_monitors() -> list:
    """枚举显示器；顺序与 windows-capture 的 monitor_index（从 1 开始）一致。"""
    if not IS_WINDOWS:
        raise SkillError("监视器枚举仅支持 Windows")
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.windll.user32

    class RECT(ctypes.Structure):
        _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long),
                    ("right", ctypes.c_long), ("bottom", ctypes.c_long)]

    class MONITORINFOEXW(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", RECT),
                    ("rcWork", RECT), ("dwFlags", wintypes.DWORD),
                    ("szDevice", wintypes.WCHAR * 32)]

    proto = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HMONITOR, wintypes.HDC,
                               ctypes.POINTER(RECT), wintypes.LPARAM)
    monitors = []

    def _cb(hmon, _hdc, _rect, _data):
        mi = MONITORINFOEXW()
        mi.cbSize = ctypes.sizeof(MONITORINFOEXW)
        if user32.GetMonitorInfoW(hmon, ctypes.byref(mi)):
            r = mi.rcMonitor
            monitors.append({
                "device": mi.szDevice,
                "x": r.left, "y": r.top,
                "w": r.right - r.left, "h": r.bottom - r.top,
                "primary": bool(mi.dwFlags & 1),
            })
        return True

    if not user32.EnumDisplayMonitors(None, None, proto(_cb), 0):
        raise SkillError("EnumDisplayMonitors 调用失败")
    return monitors


def list_windows() -> list:
    """枚举可见顶层窗口（含被遮挡或后台窗口）；最小化窗口会列出并标记 minimized。"""
    if not IS_WINDOWS:
        raise SkillError("窗口枚举仅支持 Windows")
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.windll.user32
    dwmapi = ctypes.windll.dwmapi
    GWL_EXSTYLE, WS_EX_TOOLWINDOW, DWMWA_CLOAKED = -20, 0x00000080, 14

    proto = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    hwnds = []

    def _cb(hwnd, _lparam):
        hwnds.append(hwnd)
        return True

    if not user32.EnumWindows(proto(_cb), 0):
        raise SkillError("EnumWindows 调用失败")

    out = []
    for hwnd in hwnds:
        if not user32.IsWindowVisible(hwnd):
            continue
        length = user32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            continue
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buf, length + 1)
        title = buf.value.strip()
        if not title:
            continue
        exstyle = user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
        if exstyle & WS_EX_TOOLWINDOW:
            continue
        cloaked = wintypes.DWORD(0)
        if dwmapi.DwmGetWindowAttribute(hwnd, DWMWA_CLOAKED,
                                        ctypes.byref(cloaked),
                                        ctypes.sizeof(cloaked)) == 0 and cloaked.value:
            continue
        pid = wintypes.DWORD(0)
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        out.append({"hwnd": hwnd, "pid": pid.value, "title": title,
                    "minimized": bool(user32.IsIconic(hwnd))})
    return out


def crop_frame(arr, x: int, y: int, w: int, h: int) -> tuple:
    """在原始帧上裁剪，越界时自动收缩；返回 (数组, 实际区域)。"""
    import numpy as np
    fh, fw = arr.shape[:2]
    x0, y0 = max(0, min(x, fw)), max(0, min(y, fh))
    x1, y1 = max(x0, min(x + w, fw)), max(y0, min(y + h, fh))
    if x1 - x0 <= 0 or y1 - y0 <= 0:
        raise SkillError(f"裁剪区域 ({x},{y},{w},{h}) 与帧 {fw}x{fh} 无交集")
    applied = (x0, y0, x1 - x0, y1 - y0)
    if applied != (x, y, w, h):
        logger.warning("裁剪区域越界，已收缩为: (%s,%s,%s,%s) -> %s",
                       x, y, w, h, applied)
    return np.ascontiguousarray(arr[y0:y1, x0:x1]), applied


def capture_once(monitor_index=None, window_name=None, window_hwnd=None,
                 cursor: bool = False, border: bool = False,
                 timeout: float = DEFAULT_TIMEOUT):
    """建立 WGC 会话并获取第一帧（BGRA ndarray），返回后立即停止。"""
    try:
        from windows_capture import WindowsCapture
    except ImportError:
        raise SkillError("缺少依赖: pip install windows-capture")

    import numpy as np

    kwargs = dict(cursor_capture=bool(cursor), draw_border=bool(border),
                  secondary_window=None, minimum_update_interval=None,
                  dirty_region=None)
    if window_hwnd is not None:
        kwargs["window_hwnd"] = int(window_hwnd)
    elif window_name:
        kwargs["window_name"] = window_name
    else:
        kwargs["monitor_index"] = int(monitor_index or 1)

    try:
        capture = WindowsCapture(**kwargs)
    except Exception as e:
        raise SkillError(
            f"创建捕获会话失败: {e}（窗口须存在且未最小化；需 Win10 1903+）")

    holder = {"frame": None, "err": None, "ev": threading.Event()}

    # event() 按函数名分发，回调名称必须为 on_frame_arrived / on_closed
    def on_frame_arrived(frame, capture_control):
        try:
            # 必须复制：frame_buffer 是零拷贝视图，会话停止后可能成为悬垂内存
            holder["frame"] = np.array(frame.frame_buffer)
        except Exception as e:
            holder["err"] = e
        finally:
            holder["ev"].set()
            try:
                capture_control.stop()
            except Exception:
                pass

    def on_closed():
        holder["ev"].set()

    capture.event(on_frame_arrived)
    capture.event(on_closed)

    try:
        control = capture.start_free_threaded()
    except Exception as e:
        raise SkillError(f"启动捕获会话失败: {e}")

    if not holder["ev"].wait(timeout):
        try:
            control.stop()
        except Exception:
            pass
        raise SkillError(f"捕获超时（{timeout:g}s 未收到帧），目标可能不可捕获")
    if holder["err"] is not None:
        raise SkillError(f"处理捕获帧失败: {holder['err']}")
    if holder["frame"] is None:
        raise SkillError("捕获会话已关闭但未收到帧，窗口可能已关闭、最小化或受保护")
    return holder["frame"]
