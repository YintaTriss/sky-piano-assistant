# -*- coding: utf-8 -*-
"""Windows 窗口工具：查找 / 置顶光遇窗口。

win32gui、win32process、psutil 全部延迟导入；非 Windows 或缺少依赖时
find_sky_window() 返回 None，focus_sky_window() 返回 False，
get_sky_window_info() 返回未检测到。模块导入本身无任何副作用。
"""
from __future__ import annotations

import os
import sys
import time
from typing import Any


def _load_gui_modules() -> tuple[Any, Any, Any, Any] | None:
    """返回 (win32gui, win32process, win32con, psutil)；不可用时返回 None。"""
    if sys.platform != "win32":
        return None
    try:
        import psutil  # type: ignore[import-not-found]
        import win32con  # type: ignore[import-not-found]
        import win32gui  # type: ignore[import-not-found]
        import win32process  # type: ignore[import-not-found]
    except Exception:
        return None
    return win32gui, win32process, win32con, psutil


def find_sky_window() -> int | None:
    """枚举可见且可用的顶层窗口，查找进程名匹配 Sky* 或包含“光遇”的窗口。

    多个匹配时优先进程名小写恰为 sky.exe 的窗口。
    """
    modules = _load_gui_modules()
    if modules is None:
        return None
    win32gui, win32process, _win32con, psutil = modules

    exact: list[int] = []
    sky_like: list[int] = []
    chinese: list[int] = []

    # 关键：本软件自己的可执行文件叫「Sky弹琴助手.exe」，也以 sky 开头；
    # 光遇窗口检测必须排除自身进程（以及 --worker 子进程），否则没开游戏时
    # 会把本软件自己的窗口当成光遇去置顶、甚至把按键发给自己。
    own_pid = os.getpid()
    own_name = ""
    try:
        own_name = psutil.Process(own_pid).name().lower()
    except Exception:
        own_name = ""

    def _is_self(pid: int, name: str) -> bool:
        if int(pid) == int(own_pid):
            return True
        if "弹琴助手" in name:
            return True
        lowered = name.lower()
        if own_name and lowered == own_name:
            return True
        return False

    def _on_window(hwnd: int, _extra: Any) -> bool:
        try:
            if not win32gui.IsWindowVisible(hwnd) or not win32gui.IsWindowEnabled(hwnd):
                return True
            _thread_id, pid = win32process.GetWindowThreadProcessId(hwnd)
            if not pid:
                return True
            name = psutil.Process(pid).name()
            if not isinstance(name, str) or not name:
                return True
            if _is_self(pid, name):
                return True
            lowered = name.lower()
            if lowered == "sky.exe":
                exact.append(hwnd)
            elif lowered.startswith("sky"):
                sky_like.append(hwnd)
            elif "光遇" in name:
                chinese.append(hwnd)
        except Exception:
            # 单个窗口/进程可能瞬间消失或无权访问，忽略并继续枚举。
            pass
        return True

    try:
        win32gui.EnumWindows(_on_window, None)
    except Exception:
        pass
    for bucket in (exact, sky_like, chinese):
        if bucket:
            return bucket[0]
    return None


def focus_sky_window(hwnd: int | None = None) -> bool:
    """恢复并把光遇窗口切到前台、置顶。

    仅当最终前台窗口确实是目标窗口时返回 True —— 返回 True 后发送的按键才会落到
    游戏里。切换失败时依次尝试：SetForegroundWindow → Alt 键解锁 → AttachThreadInput
    附加到当前前台线程后再切换。
    """
    target = hwnd or find_sky_window()
    if not target:
        return False
    modules = _load_gui_modules()
    if modules is None:
        return False
    win32gui, win32process, win32con, _psutil = modules

    def _is_fg() -> bool:
        try:
            return int(win32gui.GetForegroundWindow() or 0) == int(target)
        except Exception:
            return False

    try:
        win32gui.ShowWindow(target, win32con.SW_RESTORE)
    except Exception:
        pass
    try:
        if not _is_fg():
            win32gui.SetForegroundWindow(target)
            time.sleep(0.06)
    except Exception:
        pass
    if not _is_fg():
        # 模拟一次 Alt 键，解除 Windows 的前台锁定
        try:
            import win32api
            win32api.keybd_event(win32con.VK_MENU, 0, 0, 0)
            win32api.keybd_event(win32con.VK_MENU, 0, win32con.KEYEVENTF_KEYUP, 0)
            win32gui.SetForegroundWindow(target)
            time.sleep(0.08)
        except Exception:
            pass
    if not _is_fg():
        # 附加到当前前台线程的输入队列后再切换（后台进程/被抢焦点时更可靠）
        attached = False
        fg_tid = 0
        cur_tid = 0
        try:
            import win32api
            cur_tid = int(win32api.GetCurrentThreadId())
            fg_hwnd = win32gui.GetForegroundWindow()
            if fg_hwnd:
                fg_tid = int(win32process.GetWindowThreadProcessId(fg_hwnd)[0])
            if fg_tid and fg_tid != cur_tid:
                attached = bool(win32process.AttachThreadInput(cur_tid, fg_tid, True))
            try:
                win32gui.BringWindowToTop(target)
            except Exception:
                pass
            win32gui.SetForegroundWindow(target)
            time.sleep(0.08)
        except Exception:
            pass
        finally:
            if attached:
                try:
                    win32process.AttachThreadInput(cur_tid, fg_tid, False)
                except Exception:
                    pass
    try:
        win32gui.SetWindowPos(
            target,
            win32con.HWND_TOPMOST,
            0,
            0,
            0,
            0,
            win32con.SWP_NOMOVE | win32con.SWP_NOSIZE,
        )
    except Exception:
        pass
    return _is_fg()


def get_foreground_window() -> int | None:
    """返回当前前台窗口句柄；不可用时返回 None。"""
    modules = _load_gui_modules()
    if modules is None:
        return None
    win32gui = modules[0]
    try:
        hwnd = int(win32gui.GetForegroundWindow() or 0)
    except Exception:
        return None
    return hwnd or None


def get_sky_window_info() -> dict[str, Any]:
    """返回 {detected: bool, title: str}，供后端状态查询；任何失败都不抛异常。"""
    try:
        hwnd = find_sky_window()
    except Exception:
        hwnd = None
    if not hwnd:
        return {"detected": False, "title": ""}
    title = ""
    modules = _load_gui_modules()
    if modules is not None:
        win32gui = modules[0]
        try:
            text = win32gui.GetWindowText(hwnd)
            if text is not None:
                title = str(text)
        except Exception:
            title = ""
    return {"detected": True, "title": title}

def clear_topmost(hwnd: int | None = None) -> bool:
    """取消光遇窗口的 HWND_TOPMOST 置顶状态（切换后台模式/停止前台置顶时使用）。"""
    modules = _load_gui_modules()
    if modules is None:
        return False
    win32gui, _win32process, win32con, _psutil = modules
    try:
        target = int(hwnd) if hwnd else find_sky_window()
    except Exception:
        target = None
    if not target:
        return False
    try:
        win32gui.SetWindowPos(int(target), int(win32con.HWND_NOTOPMOST), 0, 0, 0, 0, int(win32con.SWP_NOMOVE) | int(win32con.SWP_NOSIZE))
        return True
    except Exception:
        return False

