#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""action.py - 动作原语：UIA 模式、SendInput 物理输入、重定位与证据采集。

每个动作仅选择一条执行路径，不会自动降级；能力不足时返回错误及可选项。
"""
from __future__ import annotations

import ctypes
import sys
import time

import perception as pc
from contract import GuiError

# Win32 SendInput
_INPUT_MOUSE, _INPUT_KEYBOARD = 0, 1
_MOUSEEVENTF_MOVE, _MOUSEEVENTF_LEFTDOWN, _MOUSEEVENTF_LEFTUP = 0x0001, 0x0002, 0x0004
_MOUSEEVENTF_RIGHTDOWN, _MOUSEEVENTF_RIGHTUP = 0x0008, 0x0010
_MOUSEEVENTF_WHEEL, _MOUSEEVENTF_VIRTUALDESK, _MOUSEEVENTF_ABSOLUTE = 0x0800, 0x4000, 0x8000
_KEYEVENTF_KEYUP, _KEYEVENTF_UNICODE = 0x0002, 0x0004
_SM_XVIRTUALSCREEN, _SM_YVIRTUALSCREEN, _SM_CXVIRTUALSCREEN, _SM_CYVIRTUALSCREEN = 76, 77, 78, 79

# 后台窗口消息：不移动系统指针，不改变前台焦点。
_WM_MOUSEMOVE = 0x0200
_WM_LBUTTONDOWN, _WM_LBUTTONUP, _WM_LBUTTONDBLCLK = 0x0201, 0x0202, 0x0203
_WM_RBUTTONDOWN, _WM_RBUTTONUP = 0x0204, 0x0205
_MK_LBUTTON, _MK_RBUTTON = 0x0001, 0x0002

# 输入通道：auto 在可用时优先使用后台窗口消息；background 与 system 为显式通道。
INPUT_MODES = ("auto", "background", "system")
BACKGROUND_POINTER_OPS = ("click", "rightclick", "doubleclick", "drag")
DEFAULT_QUIET_MS = 500
DEFAULT_MAX_WAIT_MS = 1000


def last_input_idle_ms():
    """距最近一次桌面键盘/鼠标输入的毫秒数；非 Windows 或查询失败返回 None。"""
    if sys.platform != "win32":
        return None
    from ctypes import wintypes

    class LASTINPUTINFO(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.UINT), ("dwTime", wintypes.DWORD)]

    info = LASTINPUTINFO()
    info.cbSize = ctypes.sizeof(info)
    try:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.GetTickCount64.restype = ctypes.c_ulonglong
        if not user32.GetLastInputInfo(ctypes.byref(info)):
            return None
        now32 = int(kernel32.GetTickCount64()) & 0xFFFFFFFF
        return int((now32 - int(info.dwTime)) & 0xFFFFFFFF)
    except Exception:
        return None


def wait_for_user_idle(quiet_ms=None, max_wait_ms=None, *, idle_source=None,
                       now=None, sleep=None):
    """等待桌面输入静默并返回等待毫秒数；超时抛 E_USER_ACTIVE，尚未发送输入。

    idle_source / now / sleep 可注入，离线测试不依赖 Win32 或真实等待。
    """
    quiet_ms = DEFAULT_QUIET_MS if quiet_ms is None else max(0, int(quiet_ms))
    max_wait_ms = DEFAULT_MAX_WAIT_MS if max_wait_ms is None else max(0, int(max_wait_ms))
    if quiet_ms == 0:
        return 0
    idle_source = idle_source or last_input_idle_ms
    now = now or time.monotonic
    sleep = sleep or time.sleep
    started = now()
    deadline = started + max_wait_ms / 1000.0
    while True:
        idle = idle_source()
        if idle is None:
            return 0  # 无法读取输入状态时跳过等待。
        if idle >= quiet_ms:
            return int(round((now() - started) * 1000))
        current = now()
        if current >= deadline:
            raise GuiError("E_USER_ACTIVE",
                           f"桌面输入未静默（最近输入 {int(idle)} ms 前，要求静默 {quiet_ms} ms）",
                           hint="尚未发送输入；请稍后重试，或显式 --quiet-ms 0 关闭保护",
                           idleMs=int(idle), quietMs=quiet_ms)
        sleep(min(0.025, max(0.0, deadline - current)))


class _MOUSEINPUT(ctypes.Structure):
    _fields_ = [("dx", ctypes.c_long), ("dy", ctypes.c_long),
                ("mouseData", ctypes.c_ulong), ("dwFlags", ctypes.c_ulong),
                ("time", ctypes.c_ulong), ("dwExtraInfo", ctypes.c_void_p)]


class _POINT(ctypes.Structure):
    _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]


class _KEYBDINPUT(ctypes.Structure):
    _fields_ = [("wVk", ctypes.c_ushort), ("wScan", ctypes.c_ushort),
                ("dwFlags", ctypes.c_ulong), ("time", ctypes.c_ulong),
                ("dwExtraInfo", ctypes.c_void_p)]


class _INPUTUNION(ctypes.Union):
    _fields_ = [("mi", _MOUSEINPUT), ("ki", _KEYBDINPUT)]


class _INPUT(ctypes.Structure):
    _anonymous_ = ("iu",)
    _fields_ = [("type", ctypes.c_ulong), ("iu", _INPUTUNION)]


def _key_input(vk, scan=0, flags=0):
    inp = _INPUT(type=_INPUT_KEYBOARD)
    inp.ki = _KEYBDINPUT(wVk=vk, wScan=scan, dwFlags=flags,
                         time=0, dwExtraInfo=None)
    return inp


def _mouse_input(flags, mouse_data=0):
    inp = _INPUT(type=_INPUT_MOUSE)
    inp.mi = _MOUSEINPUT(dx=0, dy=0, mouseData=mouse_data, dwFlags=flags,
                         time=0, dwExtraInfo=None)
    return inp


_VK_NAMED = {
    "CTRL": 0x11, "CONTROL": 0x11, "ALT": 0x12, "MENU": 0x12, "SHIFT": 0x10,
    "WIN": 0x5B, "LWIN": 0x5B, "RWIN": 0x5C,
    "ENTER": 0x0D, "RETURN": 0x0D, "TAB": 0x09, "ESC": 0x1B, "ESCAPE": 0x1B,
    "SPACE": 0x20, "BACKSPACE": 0x08, "BACK": 0x08,
    "DELETE": 0x2E, "DEL": 0x2E, "INSERT": 0x2D, "INS": 0x2D,
    "HOME": 0x24, "END": 0x23, "PGUP": 0x21, "PAGEUP": 0x21,
    "PGDN": 0x22, "PAGEDOWN": 0x22, "LEFT": 0x25, "UP": 0x26,
    "RIGHT": 0x27, "DOWN": 0x28, "PRINTSCREEN": 0x2C, "APPS": 0x5D,
    "CAPSLOCK": 0x14, "NUMLOCK": 0x90, "SCROLLLOCK": 0x91, "PAUSE": 0x13,
}
_VK_FKEYS = {f"F{i}": 0x70 + i - 1 for i in range(1, 25)}


def _vk_for(token: str):
    t = token.strip().upper()
    if t in _VK_NAMED:
        return _VK_NAMED[t]
    if t in _VK_FKEYS:
        return _VK_FKEYS[t]
    if len(t) == 1:
        if "A" <= t <= "Z":
            return 0x41 + ord(t) - ord("A")
        if "0" <= t <= "9":
            return 0x30 + ord(t) - ord("0")
    return None


def parse_combo(combo: str):
    tokens = [t.strip() for t in str(combo).split("+") if t.strip()]
    if not tokens:
        raise GuiError("E_INVALID_ARG", f"空组合键: {combo!r}", hint='如 "Ctrl+S"')
    vks = []
    for t in tokens:
        vk = _vk_for(t)
        if vk is None:
            raise GuiError("E_INVALID_ARG", f"未知按键 {t!r}",
                           hint="Ctrl/Alt/Shift/Win、F1-F24、字母数字、Enter/Tab/Esc/方向键")
        vks.append(vk)
    return [(vk, True) for vk in vks] + [(vk, False) for vk in reversed(vks)]


class WindowsBackend:
    name = "windows"

    def __init__(self):
        if sys.platform != "win32":
            raise GuiError("E_UNSUPPORTED_PLATFORM", "动作执行需要 Windows",
                           hint="离线测试可注入 FakeBackend")
        self._held_buttons = set()
        self._held_keys = set()

    def _send(self, inputs):
        user32 = ctypes.windll.user32
        arr = (_INPUT * len(inputs))(*inputs)
        sent = user32.SendInput(len(inputs), arr, ctypes.sizeof(_INPUT))
        if sent != len(inputs):
            raise GuiError("E_EXEC_FAILED", f"SendInput 发送失败（{sent}/{len(inputs)}）",
                           hint="目标进程可能以管理员运行（UIPI）；以管理员重跑")

    def _abs_move_input(self, x, y):
        user32 = ctypes.windll.user32
        vx = user32.GetSystemMetrics(_SM_XVIRTUALSCREEN)
        vy = user32.GetSystemMetrics(_SM_YVIRTUALSCREEN)
        vw = max(2, user32.GetSystemMetrics(_SM_CXVIRTUALSCREEN))
        vh = max(2, user32.GetSystemMetrics(_SM_CYVIRTUALSCREEN))
        nx = int(max(0, min(65535, (int(x) - vx) * 65535 // (vw - 1))))
        ny = int(max(0, min(65535, (int(y) - vy) * 65535 // (vh - 1))))
        inp = _INPUT(type=_INPUT_MOUSE)
        inp.mi = _MOUSEINPUT(dx=nx, dy=ny, mouseData=0,
                             dwFlags=_MOUSEEVENTF_MOVE | _MOUSEEVENTF_ABSOLUTE
                             | _MOUSEEVENTF_VIRTUALDESK, time=0, dwExtraInfo=None)
        return inp

    @staticmethod
    def _button_flags(button):
        if button == "right":
            return _MOUSEEVENTF_RIGHTDOWN, _MOUSEEVENTF_RIGHTUP
        return _MOUSEEVENTF_LEFTDOWN, _MOUSEEVENTF_LEFTUP

    def _release_button(self, button):
        if button not in self._held_buttons:
            return
        self._send([_mouse_input(self._button_flags(button)[1])])
        self._held_buttons.discard(button)

    def _release_key(self, vk):
        if vk not in self._held_keys:
            return
        self._send([_key_input(vk, flags=_KEYEVENTF_KEYUP)])
        self._held_keys.discard(vk)

    def release_held(self):
        """异常或取消时释放当前后端仍按住的按键与鼠标按钮；失败时保留记录并抛出错误。"""
        errors = []
        for button in list(self._held_buttons):
            try:
                self._release_button(button)
            except Exception as e:
                errors.append(f"mouse:{button}:{e}")
        for vk in list(reversed(list(self._held_keys))):
            try:
                self._release_key(vk)
            except Exception as e:
                errors.append(f"key:{vk}:{e}")
        if errors:
            raise GuiError("E_EXEC_FAILED", "释放仍按住的输入失败: " + "; ".join(errors),
                           hint="请检查桌面状态；必要时手动释放按键或鼠标按钮，再开始新任务")

    def _click_at(self, x, y, button="left"):
        self._send([self._abs_move_input(x, y)])
        time.sleep(0.02)
        down = self._button_flags(button)[0]
        self._send([_mouse_input(down)])
        self._held_buttons.add(button)
        try:
            time.sleep(0.02)
        finally:
            # 成功与异常路径均释放本次按下的按钮。
            self.release_held()

    def send_click(self, x, y, button="left"):
        self._click_at(x, y, button)

    def send_double_click(self, x, y):
        self._click_at(x, y)
        time.sleep(0.06)
        self._click_at(x, y)

    def send_drag(self, x0, y0, x1, y1, steps=12):
        steps = max(1, int(steps))
        self._send([self._abs_move_input(x0, y0)])
        time.sleep(0.05)
        self._send([_mouse_input(_MOUSEEVENTF_LEFTDOWN)])
        self._held_buttons.add("left")
        try:
            time.sleep(0.02)
            for i in range(1, steps + 1):
                x = int(round(x0 + (x1 - x0) * i / steps))
                y = int(round(y0 + (y1 - y0) * i / steps))
                self._send([self._abs_move_input(x, y)])
                time.sleep(0.015)
        finally:
            self.release_held()

    def send_wheel(self, x, y, notches):
        self._send([self._abs_move_input(x, y)])
        time.sleep(0.02)
        delta = int(-float(notches) * 120)
        inp = _INPUT(type=_INPUT_MOUSE)
        inp.mi = _MOUSEINPUT(dx=0, dy=0, mouseData=(delta & 0xFFFFFFFF),
                             dwFlags=_MOUSEEVENTF_WHEEL, time=0, dwExtraInfo=None)
        self._send([inp])

    def _key_tap(self, vk):
        self._held_keys.add(vk)
        try:
            self._send([_key_input(vk, flags=0)])
            time.sleep(0.01)
        finally:
            if vk in self._held_keys:
                self._release_key(vk)

    def send_keys(self, combo):
        pairs = parse_combo(combo)
        held = {vk for vk, _down in pairs}
        self._held_keys.update(held)
        try:
            self._send([_key_input(vk, flags=0 if down else _KEYEVENTF_KEYUP)
                        for vk, down in pairs])
            self._held_keys.difference_update(held)
        except BaseException:
            # SendInput 可能只插入部分事件；尽力释放刚按下的键。
            try:
                self.release_held()
            except Exception:
                pass
            raise

    def send_unicode(self, text):
        if not text:
            raise GuiError("E_INVALID_ARG", "type 文本为空")
        for ch in str(text):
            if ch == "\n":
                self._key_tap(0x0D)
                continue
            if ch == "\t":
                self._key_tap(0x09)
                continue
            cp = ord(ch)
            units = ([cp] if cp <= 0xFFFF else
                     [0xD800 + ((cp - 0x10000) >> 10),
                      0xDC00 + ((cp - 0x10000) & 0x3FF)])
            for u in units:
                try:
                    self._send([
                        _key_input(0, u, _KEYEVENTF_UNICODE),
                        _key_input(0, u, _KEYEVENTF_UNICODE | _KEYEVENTF_KEYUP),
                    ])
                except BaseException:
                    try:
                        self._send([_key_input(0, u, _KEYEVENTF_UNICODE | _KEYEVENTF_KEYUP)])
                    except Exception:
                        pass
                    raise

    # 后台鼠标：向目标 HWND 投递窗口消息，不移动系统指针，也不要求窗口位于前台。
    def _background_hwnd(self, hwnd, x, y):
        """在指定窗口子树中查找坐标处最深的可见、可用子窗口；不依赖顶层命中。"""
        from ctypes import wintypes

        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.ScreenToClient.argtypes = [wintypes.HWND, ctypes.POINTER(_POINT)]
        user32.ChildWindowFromPointEx.argtypes = [wintypes.HWND, _POINT, wintypes.UINT]
        user32.ChildWindowFromPointEx.restype = wintypes.HWND
        current = int(hwnd)
        try:
            # CWP_SKIPINVISIBLE | CWP_SKIPDISABLED | CWP_SKIPTRANSPARENT
            for _ in range(16):
                pt = _POINT(int(x), int(y))
                if not user32.ScreenToClient(wintypes.HWND(current), ctypes.byref(pt)):
                    break
                child = user32.ChildWindowFromPointEx(wintypes.HWND(current), pt, 0x7)
                if not child or int(child) == current:
                    break
                current = int(child)
        except Exception:
            pass
        return current

    def _post_mouse(self, hwnd, x, y, msg, wparam=0):
        from ctypes import wintypes

        user32 = ctypes.WinDLL("user32", use_last_error=True)
        point = _POINT(int(x), int(y))
        if not user32.ScreenToClient(wintypes.HWND(int(hwnd)), ctypes.byref(point)):
            raise GuiError("E_EXEC_FAILED", "后台鼠标：屏幕坐标转窗口坐标失败",
                           hint="重新 look；或使用 --input system")
        lparam = (point.x & 0xFFFF) | ((point.y & 0xFFFF) << 16)
        user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        user32.PostMessageW.restype = wintypes.BOOL
        if not user32.PostMessageW(wintypes.HWND(int(hwnd)), msg, wparam, lparam):
            raise GuiError("E_EXEC_FAILED", f"后台鼠标消息 0x{msg:04X} 投递失败",
                           hint="窗口可能已关闭；重新 look，或使用 --input system")

    def send_background_click(self, hwnd, x, y, button="left", double=False):
        target = self._background_hwnd(hwnd, x, y)
        if button == "right":
            down, up, dbl = _WM_RBUTTONDOWN, _WM_RBUTTONUP, None
            down_wp = _MK_RBUTTON
        else:
            down, up, dbl = _WM_LBUTTONDOWN, _WM_LBUTTONUP, _WM_LBUTTONDBLCLK
            down_wp = _MK_LBUTTON
        self._post_mouse(target, x, y, _WM_MOUSEMOVE, 0)
        self._post_mouse(target, x, y, down, down_wp)
        held = True
        try:
            self._post_mouse(target, x, y, up, 0)
            held = False
            if double and dbl is not None:
                time.sleep(0.06)
                self._post_mouse(target, x, y, dbl, down_wp)
                held = True
                self._post_mouse(target, x, y, up, 0)
                held = False
        finally:
            if held:
                try:
                    self._post_mouse(target, x, y, up, 0)
                except Exception:
                    pass

    def send_background_drag(self, hwnd, x0, y0, x1, y1, steps=12):
        steps = max(1, int(steps))
        target = self._background_hwnd(hwnd, x0, y0)
        self._post_mouse(target, x0, y0, _WM_MOUSEMOVE, 0)
        self._post_mouse(target, x0, y0, _WM_LBUTTONDOWN, _MK_LBUTTON)
        try:
            for i in range(1, steps + 1):
                x = int(round(x0 + (x1 - x0) * i / steps))
                y = int(round(y0 + (y1 - y0) * i / steps))
                self._post_mouse(target, x, y, _WM_MOUSEMOVE, _MK_LBUTTON)
                time.sleep(0.005)
        finally:
            self._post_mouse(target, x1, y1, _WM_LBUTTONUP, 0)

    # UIA 模式
    def uia_invoke(self, ctrl):
        pat = _pattern(ctrl, "GetInvokePattern", "InvokePattern")
        if pat is None:
            raise GuiError("E_PATTERN_UNAVAILABLE", "控件不支持 Invoke",
                           available=available_patterns(ctrl))
        try:
            pat.Invoke()
        except Exception as e:
            raise GuiError("E_EXEC_FAILED", f"Invoke 失败: {e}", hint="改用 click")

    def uia_toggle(self, ctrl):
        pat = _pattern(ctrl, "GetTogglePattern", "TogglePattern")
        if pat is None:
            raise GuiError("E_PATTERN_UNAVAILABLE", "控件不支持 Toggle",
                           available=available_patterns(ctrl))
        try:
            pat.Toggle()
        except Exception as e:
            raise GuiError("E_EXEC_FAILED", f"Toggle 失败: {e}", hint="改用 click")

    def uia_select(self, ctrl):
        pat = _pattern(ctrl, "GetSelectionItemPattern", "SelectionItemPattern")
        if pat is None:
            raise GuiError("E_PATTERN_UNAVAILABLE", "控件不支持 SelectionItem",
                           available=available_patterns(ctrl))
        try:
            pat.Select()
        except Exception as e:
            raise GuiError("E_EXEC_FAILED", f"Select 失败: {e}", hint="改用 click")

    def uia_set_value(self, ctrl, value):
        pat = _pattern(ctrl, "GetValuePattern", "ValuePattern")
        if pat is None:
            raise GuiError("E_PATTERN_UNAVAILABLE", "控件不支持 Value",
                           available=available_patterns(ctrl), hint="改用 type")
        try:
            pat.SetValue(str(value))
        except Exception as e:
            raise GuiError("E_EXEC_FAILED", f"SetValue 失败: {e}", hint="改用 type")

    def uia_focus(self, ctrl):
        try:
            ctrl.SetFocus()
        except Exception as e:
            raise GuiError("E_EXEC_FAILED", f"SetFocus 失败: {e}", hint="可改用 click 后再执行 type")

    def uia_expand(self, ctrl, expand=True):
        pat = _pattern(ctrl, "GetExpandCollapsePattern", "ExpandCollapsePattern")
        if pat is None:
            raise GuiError("E_PATTERN_UNAVAILABLE", "控件不支持 ExpandCollapse",
                           available=available_patterns(ctrl))
        try:
            (pat.Expand if expand else pat.Collapse)()
        except Exception as e:
            raise GuiError("E_EXEC_FAILED", f"Expand/Collapse 失败: {e}", hint="改用 click")


class FakeBackend:
    name = "fake"

    def __init__(self):
        self.calls = []
        self.held = []

    def send_click(self, x, y, button="left"):
        self.calls.append(("send_click", x, y, button))

    def send_double_click(self, x, y):
        self.calls.append(("send_double_click", x, y))

    def send_drag(self, x0, y0, x1, y1):
        self.calls.append(("send_drag", x0, y0, x1, y1))

    def send_background_click(self, hwnd, x, y, button="left", double=False):
        self.calls.append(("send_background_click", hwnd, x, y, button, double))

    def send_background_drag(self, hwnd, x0, y0, x1, y1, steps=12):
        self.calls.append(("send_background_drag", hwnd, x0, y0, x1, y1))

    def release_held(self):
        self.calls.append(("release_held",))
        self.held.clear()

    def send_wheel(self, x, y, notches):
        self.calls.append(("send_wheel", x, y, notches))

    def send_keys(self, combo):
        self.calls.append(("send_keys", combo))

    def send_unicode(self, text):
        self.calls.append(("send_unicode", text))

    def uia_invoke(self, ctrl):
        self.calls.append(("uia_invoke", getattr(ctrl, "Name", None)))

    def uia_toggle(self, ctrl):
        self.calls.append(("uia_toggle", getattr(ctrl, "Name", None)))

    def uia_select(self, ctrl):
        self.calls.append(("uia_select", getattr(ctrl, "Name", None)))

    def uia_set_value(self, ctrl, value):
        self.calls.append(("uia_set_value", getattr(ctrl, "Name", None), value))

    def uia_focus(self, ctrl):
        self.calls.append(("uia_focus", getattr(ctrl, "Name", None)))

    def uia_expand(self, ctrl, expand=True):
        self.calls.append(("uia_expand", getattr(ctrl, "Name", None), expand))


def build_backend():
    return WindowsBackend()


# ---------------------------- UIA 状态 ----------------------------

def _ctrl_prop(ctrl, attr, default=None):
    try:
        v = getattr(ctrl, attr)
        return v() if callable(v) else v
    except Exception:
        return default


def _pattern(ctrl, getter, pattern_id):
    g = getattr(ctrl, getter, None)
    if g is not None:
        try:
            return g()
        except Exception:
            return None
    try:
        import uiautomation as uia
        return ctrl.GetPattern(getattr(uia.PatternId, pattern_id))
    except Exception:
        return None


def _state_field(ctrl, attr, getter, pattern_id):
    v = _ctrl_prop(ctrl, attr)
    if v is not None:
        return v
    pat = _pattern(ctrl, getter, pattern_id)
    try:
        return getattr(pat, attr, None) if pat is not None else None
    except Exception:
        return None


def ctrl_state(ctrl):
    r = _ctrl_prop(ctrl, "BoundingRectangle")
    center = None
    if r is not None and getattr(r, "right", None) is not None:
        try:
            center = [int((r.left + r.right) / 2), int((r.top + r.bottom) / 2)]
        except Exception:
            center = None
    return {"label": _ctrl_prop(ctrl, "Name"), "enabled": _ctrl_prop(ctrl, "IsEnabled"),
            "center": center, "automation_id": _ctrl_prop(ctrl, "AutomationId"),
            "toggle": _state_field(ctrl, "ToggleState", "GetTogglePattern", "TogglePattern"),
            "value": _state_field(ctrl, "Value", "GetValuePattern", "ValuePattern"),
            "expand": _state_field(ctrl, "ExpandCollapseState",
                                   "GetExpandCollapsePattern", "ExpandCollapsePattern")}


def ctrl_state_safe(ctrl):
    try:
        st = ctrl_state(ctrl)
    except Exception:
        return None
    if st.get("label") is None and st.get("center") is None:
        return None
    return st


def available_patterns(ctrl) -> list:
    return [p for p in pc.PATTERN_ORDER
            if ctrl is not None and pc._pattern_avail(ctrl, f"Is{p}PatternAvailable")]


# ---------------------------- 原语 ----------------------------

UIA_OPS = ("invoke", "toggle", "select", "set", "expand", "collapse", "focus")
INPUT_OPS = ("click", "rightclick", "doubleclick", "drag", "wheel", "type", "key")
OPS = UIA_OPS + INPUT_OPS
OP_PATTERN = {"invoke": "Invoke", "toggle": "Toggle", "select": "SelectionItem",
              "set": "Value", "expand": "ExpandCollapse",
              "collapse": "ExpandCollapse", "focus": None}


def parse_ref(ref):
    s = str(ref).strip()
    if s.startswith("@"):
        return "xy", pc.parse_xy(s[1:])
    try:
        return "id", int(s)
    except ValueError:
        raise GuiError("E_INVALID_ARG", f"无效元素引用: {ref!r}",
                       hint="元素 id（如 5）或屏幕坐标 @710,420")


def _find_element(elements, rid):
    return next((e for e in elements or [] if e.get("id") == rid), None)


def _diff_state(before, after):
    if before is None or after is None:
        return {}
    d = {}
    for k in ("label", "enabled", "toggle", "value", "expand", "center"):
        if before.get(k) != after.get(k):
            d[k] = [before.get(k), after.get(k)]
    return d


def _target_hwnd(target):
    if target and target.get("kind") == "hwnd":
        return pc.parse_hwnd(target["hwnd"])
    return None


def _local_search_rect(element, frame_rect, margin=160):
    """先按元素旧矩形与边距进行局部 UIA 遍历，未命中时回退到全窗遍历。"""
    r = element.get("rect_screen") or element.get("rect_frame")
    if not r or len(r) < 4:
        return frame_rect
    fx, fy, fw, fh = [int(v) for v in frame_rect[:4]]
    x, y, w, h = [int(v) for v in r[:4]]
    x0, y0 = max(fx, x - margin), max(fy, y - margin)
    x1, y1 = min(fx + fw, x + w + margin), min(fy + fh, y + h + margin)
    if x1 <= x0 or y1 <= y0:
        return frame_rect
    local = (x0, y0, x1 - x0, y1 - y0)
    if local[2] * local[3] >= fw * fh * 0.75:
        return frame_rect
    return local


def run_act(args, backend=None, from_doc=None, target=None, *,
            extract=None, capture=None) -> dict:
    """执行一个原语。args: ref/op/value/keys/type_text/settle/timeout/from_json。

    from_doc: (doc, elements)（serve 的 last 或 --from 文件）
    extract/capture: 测试注入点
    """
    backend = backend or build_backend()
    op = getattr(args, "op", None)
    ref = getattr(args, "ref", None)
    value = getattr(args, "value", None)
    keys = getattr(args, "keys", None)
    type_text = getattr(args, "type_text", None)

    if keys:
        if op or ref:
            raise GuiError("E_INVALID_ARG", "--keys 不能与 ref/op 同时使用")
        op, value, ref = "key", keys, None
    elif type_text is not None:
        if op or ref:
            raise GuiError("E_INVALID_ARG", "--type 不能与 ref/op 同时使用")
        op, value, ref = "type", type_text, None
    if not op:
        raise GuiError("E_INVALID_ARG", "缺少动作",
                       hint="act <id> invoke|toggle|select|set|expand|collapse|focus|"
                            "click|rightclick|doubleclick|drag|wheel|type")
    if op not in OPS:
        raise GuiError("E_INVALID_ARG", f"未知动作 {op!r}", hint="可用: " + ", ".join(OPS))
    input_mode = str(getattr(args, "input", "auto") or "auto").lower()
    if input_mode not in INPUT_MODES:
        raise GuiError("E_INVALID_ARG", f"未知输入路线 {input_mode!r}",
                       hint="可用: auto, background, system")
    drag_to = None
    if op in ("set", "type", "drag") and value is None:
        raise GuiError("E_INVALID_ARG", f"{op} 需要值参数")
    if op == "type" and not str(value):
        raise GuiError("E_INVALID_ARG", "type 文本为空")
    if op == "wheel":
        try:
            value = int(value if value is not None else 3)
        except (TypeError, ValueError):
            raise GuiError("E_INVALID_ARG", f"wheel 需要整数格数，收到 {value!r}")
    if op == "drag":
        drag_to = pc.parse_xy(str(value))
    if op not in ("set", "type", "wheel", "key", "drag") and value is not None:
        raise GuiError("E_INVALID_ARG", f"{op} 不接受值参数")

    # 元素表
    doc, elements = from_doc if from_doc else (None, None)
    if elements is None and getattr(args, "from_json", None):
        doc, elements = pc.load_elements_file(args.from_json)
    if target is None and doc:
        target = doc.get("target")
    if isinstance(target, str):
        target = pc.parse_target(target)
    hwnd = _target_hwnd(target)

    # auto 对指针类动作优先使用后台窗口消息；显式 background 必须能够确定 HWND。
    use_background = (op in BACKGROUND_POINTER_OPS and input_mode != "system"
                      and hwnd is not None)
    if input_mode == "background":
        if op not in BACKGROUND_POINTER_OPS:
            raise GuiError("E_INVALID_ARG", f"{op} 不支持后台窗口消息路线",
                           hint="background 仅支持 click/rightclick/doubleclick/drag；其余用 auto 或 system")
        if hwnd is None:
            raise GuiError("E_INVALID_ARG", "background 需要目标 HWND",
                           hint="请先执行 look --target，或为 act 指定目标窗口")

    ref_kind = None
    element, ctrl, center = None, None, None
    resolved_tier = None
    if ref is not None:
        ref_kind, ref_val = parse_ref(ref)
        if ref_kind == "xy":
            center = list(ref_val)
        else:
            if not elements:
                raise GuiError("E_INVALID_ARG", "按 id 执行需要元素表",
                               hint="请先 look --json 再 act --from，或在 serve 中先执行 look")
            element = _find_element(elements, ref_val)
            if element is None:
                ids = [e.get("id") for e in elements][:20]
                raise GuiError("E_ELEMENT_NOT_FOUND", f"元素表中无 id={ref_val}",
                               ids=ids)
            center = element.get("center_screen") or pc._center_of(element)
            if hwnd and element.get("source") != "ocr":
                current = None
                try:
                    current = pc.get_window_origin(hwnd)[0]
                except Exception:
                    current = None
                if current:
                    frame_rect = tuple(int(v) for v in current[:4])
                else:
                    origin = doc.get("frame_rect") if doc else None
                    if not origin:
                        origin = doc.get("origin") if doc else None
                    if not origin:
                        raise GuiError("E_ELEMENT_GONE", "无法确定窗口当前位置",
                                       hint="请重新执行 look 后再 act")
                    frame_rect = (int(origin[0]), int(origin[1]),
                                  int(origin[2]), int(origin[3]))
                ext = extract or pc.extract_uia
                kw = dict(hwnd=hwnd,
                          max_depth=getattr(args, "depth", 8),
                          max_visit=getattr(args, "max_visit", 4000),
                          min_size=getattr(args, "min_size", 8),
                          keep_ctrl=True)
                local = _local_search_rect(element, frame_rect)
                fresh, _info = ext(local, **kw)
                resolved, tier = pc.relocate_element(element, fresh)
                if resolved is None and local != frame_rect:
                    fresh, _info = ext(frame_rect, **kw)
                    resolved, tier = pc.relocate_element(element, fresh)
                if resolved is None:
                    raise GuiError("E_ELEMENT_GONE",
                                   f"目标元素（id={element.get('id')}）已不在 UIA 树中",
                                   hint="请重新执行 look 后再 act", nearest=tier)
                resolved["id"] = element.get("id")
                element = resolved
                resolved_tier = tier
                ctrl = resolved.get("_ctrl")
                if ctrl is not None:
                    c = ctrl_state_safe(ctrl)
                    if c and c.get("center"):
                        center = c["center"]
            elif (hwnd and element.get("source") == "ocr"
                  and op in ("click", "rightclick", "doubleclick", "drag",
                             "wheel", "type")):
                expected = doc.get("origin") if doc else None
                if expected:
                    try:
                        actual, _warn = pc.get_window_origin(hwnd)
                    except Exception:
                        actual = None
                    if actual and ([int(v) for v in expected[:4]] !=
                                   [int(v) for v in actual[:4]]):
                        raise GuiError(
                            "E_ELEMENT_GONE",
                            "窗口位置或尺寸已变化，OCR 元素坐标已失效",
                            hint="请重新执行 look 后再 act",
                            expected=[int(v) for v in expected[:4]],
                            actual=[int(v) for v in actual[:4]])
    elif op not in ("key",):
        # 全局 type 无需元素；其余需 ref
        if op != "type":
            raise GuiError("E_INVALID_ARG", f"{op} 需要元素引用",
                           hint="act <id|@x,y> " + op)

    # 能力校验（不降级）
    if op in UIA_OPS:
        if ctrl is None:
            raise GuiError("E_PATTERN_UNAVAILABLE",
                           f"{op} 需要 UIA 控件；当前只有坐标",
                           available=[], hint="可改用 click，或先执行 look 获取 UIA 元素")
        pat = OP_PATTERN.get(op)
        if pat and not pc._pattern_avail(ctrl, f"Is{pat}PatternAvailable"):
            raise GuiError("E_PATTERN_UNAVAILABLE",
                           f"元素不支持 {pat} 模式",
                           available=available_patterns(ctrl),
                           hint="从 available 中另选，或改用 click")
    else:
        if op in ("click", "rightclick", "doubleclick", "drag", "wheel") \
                and center is None:
            raise GuiError("E_INVALID_ARG", "无法确定物理坐标",
                           hint="元素缺 center_screen；重新 look 或传 @x,y")
        if op == "type" and ref is not None and center is None:
            raise GuiError("E_INVALID_ARG", "无法确定输入位置",
                           hint="请重新 look，或先 click 后再使用 --type")

    # 证据：动作前（取证失败不阻止动作）
    pre_state = ctrl_state_safe(ctrl) if ctrl is not None else None
    pre_hash = None
    target_for_capture = target if op != "key" else None
    cap = capture or (lambda t, timeout: pc.capture_frame(pc.load_capture(), t, timeout))
    if target_for_capture is not None:
        try:
            pre_hash = pc.state_hash(cap(target_for_capture,
                                         getattr(args, "timeout", 10.0)))
        except Exception:
            pre_hash = None

    # 系统输入前等待用户停止操作；后台 UIA / PostMessage 不需要。
    waited_ms = None
    needs_guard = (not use_background) and (op in INPUT_OPS or op == "focus")
    if needs_guard:
        quiet_ms = getattr(args, "quiet_ms", None)
        max_wait_ms = getattr(args, "max_wait_ms", None)
        waited_ms = wait_for_user_idle(quiet_ms, max_wait_ms)
        if waited_ms > 0:
            # 等待后重新取证，确保变更判定只覆盖动作前后。
            if ctrl is not None:
                pre_state = ctrl_state_safe(ctrl)
            if pre_hash is not None:
                try:
                    pre_hash = pc.state_hash(cap(target_for_capture,
                                                 getattr(args, "timeout", 10.0)))
                except Exception:
                    pre_hash = None

    # 执行；异常或取消时再次调用后端清理接口。
    try:
        if op == "invoke":
            backend.uia_invoke(ctrl)
        elif op == "toggle":
            backend.uia_toggle(ctrl)
        elif op == "select":
            backend.uia_select(ctrl)
        elif op == "set":
            backend.uia_set_value(ctrl, value)
        elif op == "expand":
            backend.uia_expand(ctrl, expand=True)
        elif op == "collapse":
            backend.uia_expand(ctrl, expand=False)
        elif op == "focus":
            backend.uia_focus(ctrl)
        elif use_background:
            if op == "click":
                backend.send_background_click(hwnd, center[0], center[1], button="left")
            elif op == "rightclick":
                backend.send_background_click(hwnd, center[0], center[1], button="right")
            elif op == "doubleclick":
                backend.send_background_click(hwnd, center[0], center[1], button="left", double=True)
            elif op == "drag":
                backend.send_background_drag(hwnd, center[0], center[1], drag_to[0], drag_to[1])
        elif op == "click":
            backend.send_click(center[0], center[1])
        elif op == "rightclick":
            backend.send_click(center[0], center[1], button="right")
        elif op == "doubleclick":
            backend.send_double_click(center[0], center[1])
        elif op == "drag":
            backend.send_drag(center[0], center[1], drag_to[0], drag_to[1])
        elif op == "wheel":
            backend.send_wheel(center[0], center[1], value)
        elif op == "type":
            if ctrl is not None:
                backend.uia_focus(ctrl)
            elif center is not None:
                backend.send_click(center[0], center[1])
            backend.send_unicode(str(value))
        elif op == "key":
            backend.send_keys(str(value))
    except BaseException:
        release = getattr(backend, "release_held", None)
        if callable(release):
            try:
                release()
            except Exception:
                pass
        raise

    settle = float(getattr(args, "settle", 0.2) or 0)
    if settle > 0:
        time.sleep(settle)

    # 证据：动作后
    after_state = ctrl_state_safe(ctrl) if ctrl is not None else None
    post_hash = None
    if target_for_capture is not None:
        try:
            post_hash = pc.state_hash(cap(target_for_capture,
                                          getattr(args, "timeout", 10.0)))
        except Exception:
            post_hash = None
    props_diff = _diff_state(pre_state, after_state)
    props_changed = (bool(props_diff) if after_state is not None else None)
    frame_changed = ((pre_hash != post_hash)
                     if (pre_hash is not None and post_hash is not None) else None)
    changed = None
    if props_changed is not None or frame_changed is not None:
        changed = bool(props_changed) or bool(frame_changed)

    doc_out = {"ok": True, "op": op,
               "via": "uia" if op in UIA_OPS else "input"}
    if op not in UIA_OPS:
        doc_out["input"] = "background" if use_background else "system"
    if waited_ms is not None:
        doc_out["waitedMs"] = waited_ms
    if element is not None:
        doc_out["id"] = element.get("id")
    if ref_kind == "xy":
        doc_out["at"] = center
    if resolved_tier:
        doc_out["tier"] = resolved_tier
    if changed is not None:
        doc_out["changed"] = changed
    doc_out["frame"] = frame_changed
    if props_diff:
        doc_out["diff"] = props_diff
    if after_state is not None:
        doc_out["after"] = {k: after_state.get(k)
                            for k in ("label", "enabled", "toggle",
                                      "value", "expand")}
    doc_out["settle"] = settle
    return doc_out
