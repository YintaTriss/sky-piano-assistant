# -*- coding: utf-8 -*-
"""全局热键管理（F5 开始/继续，F6 暂停/继续，F7 停止）。

两路并行，互相兜底：
1) keyboard 库的低级键盘钩子（add_hotkey）；
2) Windows GetAsyncKeyState 轮询（约 30ms 一次，按下沿触发）：某些全屏/高权限游戏
   或安全软件环境里低级钩子可能收不到按键，而 GetAsyncKeyState 只要本进程权限
   不低于前台窗口即可读到物理按键状态。
两路触发共享 0.45 秒去抖，避免同一按键触发两次；注销时两路都停止。
"""
from __future__ import annotations

import os
import threading
import time
from collections.abc import Callable
from typing import Any

DEFAULT_START_KEY = "F5"
DEFAULT_STOP_KEY = "F7"
DEFAULT_PAUSE_KEY = "F6"


def _vk_for(key: str) -> int | None:
    """把 F1..F12（或单字符）映射为虚拟键码；仅用于轮询兜底。"""
    k = str(key or "").strip().upper()
    if len(k) >= 2 and k[0] == "F" and k[1:].isdigit():
        n = int(k[1:])
        if 1 <= n <= 24:
            return 0x70 + n - 1
    return None


class HotkeyManager:
    """管理开始/停止两个全局热键；重复注册会先清掉旧热键与旧轮询线程。"""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._handles: list[Any] = []
        self._poll_stop: threading.Event | None = None
        self._poll_thread: threading.Thread | None = None
        self._start_cb: Callable[[], Any] | None = None
        self._stop_cb: Callable[[], Any] | None = None
        self._pause_cb: Callable[[], Any] | None = None
        self._last_fire: dict[str, float] = {"start": 0.0, "stop": 0.0, "pause": 0.0}
        self.start_key: str = DEFAULT_START_KEY
        self.stop_key: str = DEFAULT_STOP_KEY
        self.pause_key: str = DEFAULT_PAUSE_KEY

    @property
    def registered(self) -> bool:
        with self._lock:
            alive = bool(self._poll_thread and self._poll_thread.is_alive())
            return bool(self._handles) or alive

    def _trigger(self, kind: str) -> None:
        now = time.monotonic()
        with self._lock:
            if now - self._last_fire.get(kind, 0.0) < 0.45:
                return
            self._last_fire[kind] = now
            cb = self._start_cb if kind == "start" else (self._pause_cb if kind == "pause" else self._stop_cb)
        if cb is None:
            return
        try:
            cb()
        except Exception:
            pass

    def _fire_start(self) -> None:
        self._trigger("start")

    def _fire_stop(self) -> None:
        self._trigger("stop")

    def _fire_pause(self) -> None:
        self._trigger("pause")

    def _stop_poll_locked(self) -> None:
        ev = self._poll_stop
        self._poll_stop = None
        if ev is not None:
            try:
                ev.set()
            except Exception:
                pass
        self._poll_thread = None

    def _poll_loop(self, vk_start: int, vk_stop: int, vk_pause: int | None, stop_ev: threading.Event) -> None:
        try:
            import ctypes
            user32 = ctypes.windll.user32
        except Exception:
            return
        prev_start = False
        prev_stop = False
        prev_pause = False
        # 先读一次当前状态，避免注册瞬间把已按住的键当成新的按下
        try:
            prev_start = bool(user32.GetAsyncKeyState(vk_start) & 0x8000)
            prev_stop = bool(user32.GetAsyncKeyState(vk_stop) & 0x8000)
            if vk_pause is not None:
                prev_pause = bool(user32.GetAsyncKeyState(vk_pause) & 0x8000)
        except Exception:
            pass
        while not stop_ev.wait(0.03):
            try:
                down_start = bool(user32.GetAsyncKeyState(vk_start) & 0x8000)
                down_stop = bool(user32.GetAsyncKeyState(vk_stop) & 0x8000)
                down_pause = bool(user32.GetAsyncKeyState(vk_pause) & 0x8000) if vk_pause is not None else False
            except Exception:
                break
            if down_start and not prev_start:
                self._fire_start()
            if down_stop and not prev_stop:
                self._fire_stop()
            if vk_pause is not None and down_pause and not prev_pause:
                self._fire_pause()
            prev_start = down_start
            prev_stop = down_stop
            prev_pause = down_pause

    def register(
        self,
        start_cb: Callable[[], Any],
        stop_cb: Callable[[], Any],
        start_key: str = DEFAULT_START_KEY,
        stop_key: str = DEFAULT_STOP_KEY,
        pause_cb: Callable[[], Any] | None = None,
        pause_key: str = DEFAULT_PAUSE_KEY,
    ) -> tuple[bool, str | None]:
        """注册热键（钩子 + 轮询兜底）。成功返回 (True, None)，失败返回 (False, 错误文本) 且不抛异常。"""
        with self._lock:
            self._stop_poll_locked()
            self._start_cb = start_cb
            self._stop_cb = stop_cb
            self._pause_cb = pause_cb
            self._last_fire = {"start": 0.0, "stop": 0.0, "pause": 0.0}
            self.start_key = start_key
            self.stop_key = stop_key
            self.pause_key = pause_key
            self._handles = []
            kb_ok = False
            kb_err: str | None = None
            try:
                import keyboard  # type: ignore[import-not-found]
                try:
                    keyboard.unhook_all_hotkeys()
                except Exception:
                    pass
                added: list[Any] = []
                try:
                    added.append(keyboard.add_hotkey(start_key, self._fire_start))
                    added.append(keyboard.add_hotkey(stop_key, self._fire_stop))
                    if pause_cb is not None:
                        added.append(keyboard.add_hotkey(pause_key, self._fire_pause))
                    self._handles = added
                    kb_ok = True
                except Exception as exc:
                    kb_err = f"注册全局热键失败（{start_key} / {pause_key} / {stop_key}）：{exc}"
                    for handle in added:
                        try:
                            keyboard.remove_hotkey(handle)
                        except Exception:
                            pass
                    try:
                        keyboard.unhook_all_hotkeys()
                    except Exception:
                        pass
                    self._handles = []
            except Exception as exc:
                kb_err = f"无法加载 keyboard 库：{exc}"
            # 轮询兜底（Windows）
            poll_ok = False
            if os.name == "nt":
                vk_start = _vk_for(start_key)
                vk_stop = _vk_for(stop_key)
                vk_pause = _vk_for(pause_key) if pause_cb is not None else None
                if vk_start is not None and vk_stop is not None and (pause_cb is None or vk_pause is not None):
                    stop_ev = threading.Event()
                    thread = threading.Thread(target=self._poll_loop, args=(vk_start, vk_stop, vk_pause, stop_ev), name="sky-hotkey-poll", daemon=True)
                    self._poll_stop = stop_ev
                    self._poll_thread = thread
                    thread.start()
                    poll_ok = True
            if kb_ok or poll_ok:
                return True, None
            return False, kb_err or f"注册全局热键失败（{start_key} / {pause_key} / {stop_key}）"

    def unregister(self) -> None:
        """注销本管理器注册的热键（钩子与轮询线程）；未注册或失败时静默返回。"""
        with self._lock:
            handles = self._handles
            self._handles = []
            self._stop_poll_locked()
        if not handles:
            return
        try:
            import keyboard  # type: ignore[import-not-found]
        except Exception:
            return
        need_fallback = False
        for handle in handles:
            try:
                keyboard.remove_hotkey(handle)
            except Exception:
                need_fallback = True
        if need_fallback:
            try:
                keyboard.unhook_all_hotkeys()
            except Exception:
                pass
