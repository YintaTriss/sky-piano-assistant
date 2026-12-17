# -*- coding: utf-8 -*-
"""物理按键后端：真实系统键盘（延迟导入第三方库）与可记录的测试后端。"""
from __future__ import annotations

import threading
import time


# 15 个游戏键位 → Windows 虚拟键码（不依赖键盘布局/输入法；避免 keyboard 库把 P/J/M
# 误发成 MediaNextTrack/MediaStop/BrowserHome 的扫描码问题）
VK_MAP: dict[str, int] = {
    "Y": 0x59, "U": 0x55, "I": 0x49, "O": 0x4F, "P": 0x50,
    "H": 0x48, "J": 0x4A, "K": 0x4B, "L": 0x4C, ";": 0xBA,
    "N": 0x4E, "M": 0x4D, ",": 0xBC, ".": 0xBE, "/": 0xBF,
}


class SystemKeyboard:
    """向操作系统发送真实按键（只用于自动弹琴的游戏键位）。

    实现要点：用 Win32 keybd_event + 虚拟键码直接注入。实测 keyboard 库的
    keyboard.press("P"/"J"/"M") 会分别发出 MediaNextTrack / MediaStop /
    BrowserHome（扩展扫描码冲突），甚至可能把浏览器调到前台，导致光遇漏音；
    因此主路径不走 keyboard 库（它只用于注册 F5/F7 全局热键）。
    回退顺序：win32 keybd_event → pyautogui → keyboard；release 绝不抛异常。
    """

    @staticmethod
    def _vk(key: str) -> int | None:
        if not key:
            return None
        k = key if len(key) == 1 else key[-1]
        if k in VK_MAP:
            return VK_MAP[k]
        ku = k.upper()
        if ku in VK_MAP:
            return VK_MAP[ku]
        try:
            import ctypes
            res = ctypes.windll.user32.VkKeyScanW(ord(k))
            if res != -1 and (res & 0xFF) not in (0, 0xFF):
                return int(res & 0xFF)
        except Exception:
            pass
        return None

    @staticmethod
    def _scan(vk: int) -> int:
        """虚拟键 → 硬件扫描码；光遇 PC 只认带正确扫描码的按键（scan=0 实测无效）。"""
        try:
            import ctypes
            s = int(ctypes.windll.user32.MapVirtualKeyW(int(vk), 0)) & 0xFF
            return s
        except Exception:
            return 0

    def press(self, key: str) -> None:
        try:
            import win32api
            vk = self._vk(key)
            if vk is not None:
                # 实测（真实光遇 + 回环录音）：scan=0 的 keybd_event 被游戏忽略；带硬件扫描码后才发声。
                win32api.keybd_event(vk, self._scan(vk), 0, 0)  # key down
                return
        except Exception:
            pass
        try:
            import pyautogui  # type: ignore[import-not-found]
            pyautogui.keyDown(key)
            return
        except Exception:
            pass
        try:
            import keyboard  # type: ignore[import-not-found]
            keyboard.press(key)
        except Exception:
            pass

    def release(self, key: str) -> None:
        try:
            import win32api
            vk = self._vk(key)
            if vk is not None:
                win32api.keybd_event(vk, self._scan(vk), 2, 0)  # KEYEVENTF_KEYUP + scan code
                return
        except Exception:
            pass
        try:
            import pyautogui  # type: ignore[import-not-found]
            pyautogui.keyUp(key)
            return
        except Exception:
            pass
        try:
            import keyboard  # type: ignore[import-not-found]
            keyboard.release(key)
        except Exception:
            pass


class PostMessageKeyboard:
    """后台演奏后端：直接向光遇窗口 PostMessage(WM_KEYDOWN/WM_KEYUP)，不抢前台、不置顶窗口。

    实测（真实光遇 + 回环录音）：发给游戏窗口的 WM_KEYDOWN/WM_KEYUP 带 VK + 硬件扫描码
    时游戏会像收到真实按键一样发声；且不需要该窗口处于前台。lParam 按 Win32 规范构造：
    down = repeat(1) | scan<<16；up 再加 bit30(previous state) 与 bit31(transition)。
    """

    WM_KEYDOWN = 0x0100
    WM_KEYUP = 0x0101

    def __init__(self, hwnd: int, post_fn: Any = None, min_hold_ms: float = 0.0) -> None:
        self.hwnd = int(hwnd)
        self._post_fn = post_fn
        self._lock = threading.RLock()
        self.sent: list[tuple[int, int, int, int]] = []
        self._last_activate: float = 0.0
        # 后台模式：让每个键独立保持至少 min_hold_ms（不受相邻音 0.95*gap 截断），
        # 不同键允许重叠保持；同一键再次按下时先补发 KEYUP 再发 KEYDOWN，避免不重触发。
        self._min_hold_s: float = max(0.0, float(min_hold_ms)) / 1000.0
        self._held_keys: dict[str, float] = {}
        self._rel_cond = threading.Condition()
        if self._min_hold_s > 0:
            threading.Thread(target=self._release_loop, name="sky-key-release", daemon=True).start()

    def _send(self, message: int, vk: int, scan: int, is_up: bool) -> None:
        lparam = 1 | ((int(scan) & 0xFF) << 16)
        if is_up:
            lparam |= (1 << 30) | (1 << 31)
        record = (int(self.hwnd), int(message), int(vk), int(lparam))
        try:
            with self._lock:
                self.sent.append(record)
            if self._post_fn is not None:
                self._post_fn(int(self.hwnd), int(message), int(vk), int(lparam))
                return
            import win32gui  # type: ignore[import-not-found]
            win32gui.PostMessage(int(self.hwnd), int(message), int(vk), int(lparam))
        except Exception:
            # 窗口已关闭/消息队列失效等：静默忽略，绝不能卡住演奏线程
            pass

    def _activate_sync(self) -> None:
        msgs = ((0x0006, 1, 0), (0x001C, 1, 0), (0x0086, 1, 0), (0x0007, 0, 0))
        try:
            import win32gui  # type: ignore[import-not-found]
            for msg, wp, lp in msgs:
                try: win32gui.PostMessage(self.hwnd, msg, wp, lp)
                except Exception: pass
            time.sleep(0.06)
        except Exception: pass

    def begin_event(self) -> None:
        self._ensure_activated()

    def _ensure_activated(self) -> None:
        # 节奏修正：原先每 0.20s 就重新同步激活并 sleep(60ms)，导致 250ms 快速乐句每个音都晚约 60ms、
        # 与余音叠在一起；现在只在距上次激活 >=0.90s（长停顿后的首音）才重新激活，快速乐句按绝对时间准时发键。
        now = time.monotonic()
        with self._lock:
            if now - self._last_activate < 0.90:
                return
            self._last_activate = now
        self._activate_sync()

    def _release_loop(self) -> None:
        while True:
            with self._rel_cond:
                due: list[str] = []
                while True:
                    now = time.monotonic()
                    due = [kk for kk, until in self._held_keys.items() if until <= now]
                    if due:
                        break
                    timeout = (min(self._held_keys.values()) - now) if self._held_keys else 5.0
                    self._rel_cond.wait(max(0.005, min(timeout, 5.0)))
                for kk in due:
                    self._held_keys.pop(kk, None)
            for kk in due:
                vk2 = SystemKeyboard._vk(kk)
                if vk2 is not None:
                    self._send(self.WM_KEYUP, vk2, SystemKeyboard._scan(vk2), True)

    def press(self, key: str) -> None:
        vk = SystemKeyboard._vk(key)
        if vk is None:
            return
        self._ensure_activated()
        if self._min_hold_s > 0:
            with self._rel_cond:
                was_held = key in self._held_keys
                self._held_keys[key] = time.monotonic() + self._min_hold_s
                self._rel_cond.notify_all()
            if was_held:
                # 同一键还在保持中就被再次按下：先抬起再按下，保证游戏把它当成新的音符
                self._send(self.WM_KEYUP, vk, SystemKeyboard._scan(vk), True)
                time.sleep(0.012)
                self._ensure_activated()
            self._send(self.WM_KEYDOWN, vk, SystemKeyboard._scan(vk), False)
            return
        self._send(self.WM_KEYDOWN, vk, SystemKeyboard._scan(vk), False)

    def release(self, key: str) -> None:
        if self._min_hold_s > 0:
            # 由后台释放线程按固定保持时长统一抬起；引擎的提前 release 不再缩短保持
            return
        vk = SystemKeyboard._vk(key)
        if vk is None:
            return
        self._send(self.WM_KEYUP, vk, SystemKeyboard._scan(vk), True)


class RecordingKeyboard:
    """测试/降级用后端：只记录按键事件与当前按住的键，不触碰真实键盘。

    events: list[(monotonic 时间戳, "down"|"up", key)]，按调用顺序追加。
    pressed: 当前处于按下状态的键集合。
    所有读写都由同一把锁保护，可被演奏线程与控制线程/测试线程并发访问。
    """

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self.events: list[tuple[float, str, str]] = []
        self.pressed: set[str] = set()

    def press(self, key: str) -> None:
        with self._lock:
            self.events.append((time.monotonic(), "down", key))
            self.pressed.add(key)

    def release(self, key: str) -> None:
        with self._lock:
            self.events.append((time.monotonic(), "up", key))
            self.pressed.discard(key)

    def snapshot(self) -> list[tuple[float, str, str]]:
        """返回事件列表的浅拷贝，便于测试在并发写入时安全遍历。"""
        with self._lock:
            return list(self.events)
