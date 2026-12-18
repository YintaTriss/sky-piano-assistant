# -*- coding: utf-8 -*-
"""Sky弹琴助手 · 原生透明悬浮演奏控制条 Pro（默认不启用，Windows 专用）。

原创纯标准库实现：Win32 USER32/GDI32 via ctypes + urllib；复用同目录 overlay.py 的底层 GDI/HTTP 原语。
相比基础版：渐变玻璃卡片、唱片徽标、矢量图标圆形主按钮；支持进度条点击/拖动 seek、
上一首/下一首、演奏倍速循环切换、播放/继续/停止、拖动窗口、× 隐藏；所有按钮不抢焦点（WS_EX_NOACTIVATE）。
"""
from __future__ import annotations

import ctypes
import dataclasses
import json
import math
import queue
import threading
import time
import urllib.request
from dataclasses import dataclass
from typing import Any

from . import overlay as base

__all__ = ["OverlayBar", "OverlaySnapshot", "compute_overlay_view", "WIDTH", "HEIGHT"]

WIDTH = 588
HEIGHT = 102
ROUND_DIAMETER = 44
ALPHA = 244
CLASS_NAME = "SkyHelperOverlayProBar"
WINDOW_TITLE = "Sky弹琴助手悬浮控制条"
POLL_INTERVAL = 0.16
GET_TIMEOUT = 0.55
CMD_TIMEOUT = 1.2
START_WAIT = 2.0
STOP_WAIT = 3.0

SPEEDS = [0.5, 0.75, 1.0, 1.25, 1.5]

ART_RECT = (18, 23, 72, 77)
TITLE_RECT = (86, 10, 352, 36)
STATUS_RECT = (104, 42, 190, 64)
TIME_RECT = (194, 42, 352, 64)
DOT_CENTER = (93, 52)
HIT_DOT_RADIUS = 5
PROGRESS_RECT = (86, 82, 568, 88)
PROGRESS_HIT_RECT = (76, 72, 574, HEIGHT)

PREV_RECT = (360, 24, 392, 56)
PLAY_RECT = (398, 16, 448, 66)
NEXT_RECT = (454, 24, 486, 56)
STOP_RECT = (492, 24, 524, 56)
SPEED_RECT = (530, 27, 570, 55)
CLOSE_RECT = (564, 4, 584, 24)
BUTTONS = (
    ("prev", PREV_RECT), ("play", PLAY_RECT), ("next", NEXT_RECT),
    ("stop", STOP_RECT), ("speed", SPEED_RECT), ("close", CLOSE_RECT),
)

# 色板（深海军蓝/靛紫玻璃 + 青蓝到紫的强调渐变）
C_BG_TOP = (23, 32, 64)
C_BG_BOTTOM = (10, 15, 35)
C_BORDER = (66, 86, 148)
C_HI = (120, 153, 230)
C_TITLE = (244, 247, 255)
C_SUBTLE = (147, 164, 204)
C_MUTED = (113, 130, 172)
C_TRACK = (38, 51, 88)
C_ACCENT_A = (80, 214, 255)
C_ACCENT_B = (116, 102, 255)
C_PAUSED_A = (255, 188, 92)
C_PAUSED_B = (255, 126, 112)
C_BTN_HOVER = (36, 51, 92)
C_BTN_PRESS = (48, 67, 119)
C_PRIMARY_HOVER_A = (107, 225, 255)
C_PRIMARY_HOVER_B = (139, 126, 255)
C_PRIMARY_PRESS_A = (58, 190, 240)
C_PRIMARY_PRESS_B = (96, 80, 236)
C_DARK = (10, 17, 40)

ACTIVE = ("playing", "paused")
MODE_LABELS = {"once": "播完停止", "sequence": "顺序播放", "shuffle": "随机播放", "repeat_one": "单曲循环"}


def _clamp01(v: float) -> float:
    return max(0.0, min(1.0, float(v)))


def _blend(a: tuple[int, int, int], b: tuple[int, int, int], t: float) -> tuple[int, int, int]:
    t = _clamp01(t)
    return (int(round(a[0] + (b[0] - a[0]) * t)), int(round(a[1] + (b[1] - a[1]) * t)), int(round(a[2] + (b[2] - a[2]) * t)))


def _fmt_time(ms: int) -> str:
    return base.format_time(ms)


def _fmt_speed(v: Any) -> str:
    try:
        n = float(v)
    except Exception:
        n = 1.0
    if not math.isfinite(n) or n <= 0:
        n = 1.0
    s = ("%.2f" % n).rstrip("0").rstrip(".")
    return s + "×"


def _next_speed(v: Any) -> float:
    try:
        n = float(v)
    except Exception:
        n = 1.0
    best = min(SPEEDS, key=lambda x: abs(x - n))
    return SPEEDS[(SPEEDS.index(best) + 1) % len(SPEEDS)]


def _hit(x: int, y: int) -> str | None:
    for name, r in BUTTONS:
        if r[0] <= x < r[2] and r[1] <= y < r[3]:
            return name
    if PROGRESS_HIT_RECT[0] <= x < PROGRESS_HIT_RECT[2] and PROGRESS_HIT_RECT[1] <= y < PROGRESS_HIT_RECT[3]:
        return "progress"
    return None


@dataclass(frozen=True)
class OverlaySnapshot:
    state: str = "idle"
    title: str = ""
    position_ms: int = 0
    duration_ms: int = 0
    song_id: str = ""
    playback_speed: float = 1.0
    play_mode: str = "once"
    job_text: str = ""


@dataclass(frozen=True)
class OverlayView:
    visible: bool = False
    state: str = "idle"
    active: bool = False
    paused: bool = False
    title: str = "Sky弹琴助手"
    status_text: str = "就绪 · 等待演奏"
    time_text: str = "00:00 / 00:00"
    progress: float = 0.0
    position_ms: int = 0
    duration_ms: int = 0
    speed_text: str = "1×"
    playback_speed: float = 1.0
    play_mode: str = "once"
    mode_text: str = ""
    pause_label: str = "播放"


def _job_badge(job_payload: Any) -> str:
    if not isinstance(job_payload, dict): return ""
    q = job_payload.get("queue") if isinstance(job_payload.get("queue"), dict) else {}
    pending = q.get("pending") if isinstance(q.get("pending"), list) else []
    running = bool(q.get("running"))
    if running:
        return "扒谱中 剩%d个" % (len(pending) + 1)
    if pending:
        return "扒谱排队 %d个" % len(pending)
    job = job_payload.get("job")
    if isinstance(job, dict) and job.get("state") == "running":
        return "扒谱中 剩1个"
    return ""

def parse_overlay_payload(payload: Any, job_payload: Any = None) -> OverlaySnapshot:
    snap = base.parse_player_payload(payload)
    raw = payload if isinstance(payload, dict) else {}
    pl = raw.get("player") if isinstance(raw.get("player"), dict) else {}
    state = str(snap.state or "idle")
    if state in ACTIVE or state in ("idle", "counting", "stopped", "finished", "error"):
        pass
    else:
        state = "idle"
    speed = 1.0
    try:
        sp = float(raw.get("playbackSpeed", pl.get("speed", 1.0)))
        if math.isfinite(sp) and 0.5 <= sp <= 1.5:
            speed = sp
    except Exception:
        speed = 1.0
    mode = str(raw.get("playMode") or "once")
    if mode not in MODE_LABELS:
        mode = "once"
    title = base.truncate_title(snap.title, 36)
    return OverlaySnapshot(state=state, title=title, position_ms=int(snap.position_ms), duration_ms=int(snap.duration_ms), song_id=str(pl.get("songId") or ""), playback_speed=speed, play_mode=mode, job_text=_job_badge(job_payload))


def compute_overlay_view(snap: OverlaySnapshot | None, *, dismissed: bool = False, seek_preview_ms: int | None = None) -> OverlayView:
    if snap is None:
        return OverlayView(visible=False)
    st = snap.state
    active = st in ACTIVE
    paused = st == "paused"
    status = {"playing": "正在演奏", "paused": "已暂停", "counting": "准备中", "idle": "就绪 · 等待演奏", "stopped": "已停止", "finished": "演奏结束", "error": "演奏出错"}.get(st, "就绪 · 等待演奏")
    pos = max(0, int(snap.position_ms or 0))
    dur = max(0, int(snap.duration_ms or 0))
    if seek_preview_ms is not None and active and dur > 0:
        pos = max(0, min(dur, int(seek_preview_ms)))
    if dur > 0:
        pos = min(pos, dur)
    time_text = _fmt_time(pos) + " / " + _fmt_time(dur)
    if getattr(snap, "job_text", ""):
        time_text += " · " + snap.job_text
    prog = _clamp01(pos / dur) if dur > 0 else 0.0
    title = snap.title or ("Sky弹琴助手" if not active else "未命名曲目")
    pause_label = "继续" if paused else ("暂停" if active else "开始")
    return OverlayView(visible=not dismissed, state=st, active=active, paused=paused, title=title, status_text=status, time_text=time_text, progress=prog, position_ms=pos, duration_ms=dur, speed_text=_fmt_speed(snap.playback_speed), playback_speed=float(snap.playback_speed), play_mode=snap.play_mode, mode_text=MODE_LABELS.get(snap.play_mode, ""), pause_label=pause_label)


# ---------------------------------------------------------------- Win32 low-level (reuse base)
if base._WINDOWS_AVAILABLE:
    ctypes_windll = base._user32
    _user32 = base._user32
    _gdi32 = base._gdi32
    _kernel32 = base._kernel32
    POINT = base.POINT
    RECT = base.RECT
    MSG = base.MSG
    PAINTSTRUCT = base.PAINTSTRUCT
    WNDCLASSEXW = base.WNDCLASSEXW
    TRACKMOUSEEVENT = base.TRACKMOUSEEVENT
    _WINDOWS = base._WINDOWS
    _WINDOWS_LOCK = base._WINDOWS_LOCK
    _WNDPROC_CALLBACK = base._WNDPROC_CALLBACK
    _fill_rect = base._fill_rect
    _round_rect = base._round_rect
    _draw_text = base._draw_text
    _make_font = base._make_font
    _unpack = base._unpack_lparam
    _WM = {k: getattr(base, k) for k in ("WS_POPUP", "WS_EX_TOPMOST", "WS_EX_TOOLWINDOW", "WS_EX_LAYERED", "WS_EX_NOACTIVATE", "WM_DESTROY", "WM_PAINT", "WM_CLOSE", "WM_QUIT", "WM_ERASEBKGND", "WM_SETCURSOR", "WM_MOUSEACTIVATE", "WM_CONTEXTMENU", "WM_NCDESTROY", "WM_TIMER", "WM_MOUSEMOVE", "WM_LBUTTONDOWN", "WM_LBUTTONUP", "WM_RBUTTONDOWN", "WM_RBUTTONUP", "WM_MBUTTONDOWN", "WM_MBUTTONUP", "WM_CAPTURECHANGED", "WM_MOUSELEAVE", "MA_NOACTIVATE", "SW_HIDE", "SW_SHOWNOACTIVATE", "SWP_NOSIZE", "SWP_NOZORDER", "SWP_NOACTIVATE", "LWA_ALPHA", "PM_NOREMOVE", "TME_LEAVE", "HTCLIENT", "IDC_ARROW", "IDC_HAND", "SPI_GETWORKAREA", "SM_CXSCREEN", "SM_CYSCREEN", "SM_XVIRTUALSCREEN", "SM_YVIRTUALSCREEN", "SM_CXVIRTUALSCREEN", "SM_CYVIRTUALSCREEN", "ERROR_CLASS_ALREADY_EXISTS", "SRCCOPY", "PS_SOLID", "TRANSPARENT", "DT_LEFT", "DT_CENTER", "DT_VCENTER", "DT_SINGLELINE", "DT_NOPREFIX", "DT_END_ELLIPSIS")}
    _EXT_STYLE = _WM["WS_EX_TOPMOST"] | _WM["WS_EX_TOOLWINDOW"] | _WM["WS_EX_NOACTIVATE"] | _WM["WS_EX_LAYERED"]
    try:
        _POLYGON = _gdi32.Polygon
        _POLYGON.restype = ctypes.c_int
        _POLYGON.argtypes = [base.HDC, ctypes.POINTER(POINT), ctypes.c_int]
    except Exception:
        _POLYGON = None
else:
    _user32 = _gdi32 = _kernel32 = None


def _gradient_bg(dc: Any, w: int, h: int, top: tuple[int, int, int], bottom: tuple[int, int, int]) -> None:
    bands = 30
    for i in range(bands):
        y0 = int(h * i / bands)
        y1 = int(h * (i + 1) / bands) + 1
        _fill_rect(dc, (0, y0, w, min(h, y1)), _blend(top, bottom, i / max(1, bands - 1)))


def _gradient_round(dc: Any, rect: tuple[int, int, int, int], radius: int, col_a: tuple[int, int, int], col_b: tuple[int, int, int]) -> None:
    x0, y0, x1, y1 = rect
    _round_rect(dc, x0, y0, x1, y1, radius, fill=col_a)
    bands = max(4, (y1 - y0) // 3)
    for i in range(1, bands):
        yy = y0 + int((y1 - y0) * i / bands)
        inset = 2 if yy < y1 - radius // 2 else 3 + (y1 - yy)
        left = x0 + max(0, min(radius, inset))
        right = x1 - max(0, min(radius, inset))
        if right > left + 2:
            _fill_rect(dc, (left, yy, right, min(y1 - 1, y0 + int((y1 - y0) * (i + 1) / bands) + 1)), _blend(col_a, col_b, i / max(1, bands - 1)))


def _poly(dc: Any, pts: list[tuple[int, int]], color: tuple[int, int, int]) -> None:
    if _POLYGON is None or not pts:
        return
    brush = _gdi32.CreateSolidBrush(base._colorref(color))
    old_b = old_p = None
    try:
        old_b = _gdi32.SelectObject(dc, brush)
        old_p = _gdi32.SelectObject(dc, _gdi32.GetStockObject(8))
        arr = (POINT * len(pts))(*[POINT(int(x), int(y)) for x, y in pts])
        _POLYGON(dc, arr, len(pts))
    finally:
        try:
            if old_b: _gdi32.SelectObject(dc, old_b)
            if old_p: _gdi32.SelectObject(dc, old_p)
            _gdi32.DeleteObject(brush)
        except Exception:
            pass


def _dot(dc: Any, cx: int, cy: int, r: int, color: tuple[int, int, int]) -> None:
    _round_rect(dc, cx - r, cy - r, cx + r, cy + r, r * 2, fill=color)


def _http_json(url: str, payload: Any = None, timeout: float = CMD_TIMEOUT, method: str | None = None) -> Any:
    data = None if payload is None else json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=data, method=method or ("POST" if data is not None else "GET"), headers={"Content-Type": "application/json"} if data is not None else {})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(req, timeout=timeout) as resp:
        raw = resp.read(384 * 1024)
    return json.loads(raw.decode("utf-8", errors="replace"))


class OverlayBar:
    """进阶透明悬浮控制条。start()/stop() 语义与原 OverlayBar 一致；失败不抛异常。"""

    def __init__(self, base_url: str, *, position: tuple[int, int] | None = None, opacity: float = ALPHA / 255.0, poll_interval: float = POLL_INTERVAL, get_timeout: float = GET_TIMEOUT, command_timeout: float = CMD_TIMEOUT) -> None:
        self._raw_url = "" if base_url is None else str(base_url)
        self._url_error = None
        try:
            self.base_url = base.normalize_base_url(self._raw_url)
        except ValueError as exc:
            self.base_url = self._raw_url.strip(); self._url_error = "base_url 无效：%s" % exc
        self.opacity = max(0.2, min(1.0, float(opacity)))
        self.poll_interval = max(0.05, min(1.0, float(poll_interval)))
        self._get_timeout = max(0.1, min(3.0, float(get_timeout)))
        self._cmd_timeout = max(0.2, min(5.0, float(command_timeout)))
        self._saved_position = (int(position[0]), int(position[1])) if isinstance(position, (tuple, list)) and len(position) == 2 else None
        self.last_error: str | None = self._url_error
        self.last_poll_error: str | None = None
        self.last_command_error: str | None = None
        self.last_command: str | None = None
        self._life_lock = threading.RLock(); self._state_lock = threading.RLock()
        self._thread: threading.Thread | None = None; self._cmd_thread: threading.Thread | None = None
        self._cmd_queue: queue.Queue = queue.Queue()
        self._stop_event = threading.Event(); self._ready_event = threading.Event()
        self._creation_ok = False; self._thread_id: int | None = None; self._hwnd: int | None = None
        self._timer_id = 0; self._fonts: dict[str, Any] = {}
        self._snapshot: OverlaySnapshot | None = None; self._view: OverlayView | None = None
        self._last_active_state: str | None = None
        self._dismissed = False; self._pressed: str | None = None; self._hover: str | None = None
        self._dragging = False; self._drag_dx = 0; self._drag_dy = 0; self._tracking = False
        self._seeking = False; self._seek_preview_ms: int | None = None; self._window_visible = False; self._painted: OverlayView | None = None
        self._cursor_arrow = None; self._cursor_hand = None; self._last_success = 0.0; self._last_ui_error = None

    @property
    def is_running(self) -> bool:
        t = self._thread; return bool(t is not None and t.is_alive())
    @property
    def hwnd(self) -> int | None:
        return self._hwnd
    @property
    def snapshot(self) -> OverlaySnapshot | None:
        with self._state_lock: return self._snapshot
    @property
    def view(self) -> OverlayView | None:
        with self._state_lock: return self._view

    # ------------------------------------------------------------ lifecycle
    def start(self) -> bool:
        try:
            with self._life_lock:
                if self._thread is not None and self._thread.is_alive():
                    return bool(self._creation_ok and not self._stop_event.is_set())
                if self._url_error:
                    self.last_error = self._url_error; return False
                if not base._WINDOWS_AVAILABLE or _user32 is None:
                    self.last_error = base._WIN32_IMPORT_ERROR or "悬浮控制条仅支持 Windows"; return False
                if self._cmd_thread is not None and self._cmd_thread.is_alive():
                    try: self._cmd_queue.put_nowait(None)
                    except Exception: pass
                    self._cmd_thread.join(0.4)
                self._cmd_queue = queue.Queue(); self._stop_event = threading.Event(); self._ready_event = threading.Event(); self._creation_ok = False
                self.last_error = None; self.last_poll_error = None; self.last_command_error = None; self.last_command = None
                self._hwnd = None; self._thread_id = None; self._timer_id = 0; self._snapshot = None; self._view = None; self._last_active_state = None
                self._dismissed = False; self._pressed = None; self._hover = None; self._dragging = False; self._seeking = False; self._seek_preview_ms = None; self._window_visible = False; self._painted = None
                self._cmd_thread = threading.Thread(target=self._command_loop, name="SkyOverlayProHTTP", daemon=True)
                self._thread = threading.Thread(target=self._thread_main, name="SkyOverlayProWindow", daemon=True)
                self._thread.start(); self._cmd_thread.start()
                ready = self._ready_event.wait(START_WAIT)
                if ready and self._creation_ok and self._thread.is_alive() and not self._stop_event.is_set():
                    return True
                self.last_error = self.last_error or "创建悬浮控制条超时"
                self.stop(); return False
        except Exception as exc:
            self.last_error = "启动悬浮控制条失败：%s" % exc; return False

    def stop(self) -> bool:
        try:
            with self._life_lock:
                t = self._thread; c = self._cmd_thread
                if t is None and c is None and self._hwnd is None:
                    return True
                self._stop_event.set()
                try: self._cmd_queue.put_nowait(None)
                except Exception: pass
                hwnd = self._hwnd; posted = False
                if hwnd:
                    try: posted = bool(_user32.PostMessageW(hwnd, _WM["WM_CLOSE"], 0, 0))
                    except Exception: posted = False
                if not posted and self._thread_id:
                    try: _user32.PostThreadMessageW(self._thread_id, _WM["WM_QUIT"], 0, 0)
                    except Exception: pass
                deadline = time.monotonic() + STOP_WAIT
                for th in (t, c):
                    if th is not None and th is not threading.current_thread() and th.is_alive():
                        th.join(max(0.0, deadline - time.monotonic()))
                if t is not None and not t.is_alive():
                    self._thread = None; self._hwnd = None; self._thread_id = None
                if c is not None and not c.is_alive():
                    self._cmd_thread = None
                return not (t is not None and t.is_alive())
        except Exception as exc:
            self.last_error = "停止悬浮控制条失败：%s" % exc; return False

    def _set_error(self, msg: str) -> None:
        self.last_error = msg

    # ------------------------------------------------------------ HTTP commands
    def _post(self, path: str, payload: Any) -> Any:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        req = urllib.request.Request(self.base_url.rstrip("/") + path, data=data, method="POST", headers={"Content-Type": "application/json"})
        with opener.open(req, timeout=self._cmd_timeout) as resp:
            raw = resp.read(512 * 1024)
        return json.loads(raw.decode("utf-8", errors="replace"))

    def _command_loop(self) -> None:
        while True:
            item = self._cmd_queue.get()
            if item is None:
                return
            name, payload = item
            self.last_command = name
            try:
                if name == "speed":
                    snap = self.snapshot or OverlaySnapshot()
                    nxt = _next_speed(snap.playback_speed)
                    r = self._post("/api/player/mode", {"playbackSpeed": nxt})
                    if not (isinstance(r, dict) and r.get("ok")):
                        raise RuntimeError(str(r)[:180])
                    with self._state_lock:
                        if self._snapshot is not None:
                            self._snapshot = dataclasses.replace(self._snapshot, playback_speed=nxt)
                elif name == "seek":
                    ms = max(0, int(payload or 0))
                    r = self._post("/api/player/seek", {"positionMs": ms})
                    if not (isinstance(r, dict) and r.get("ok")):
                        raise RuntimeError(str((r or {}).get("error", "seek 被拒绝"))[:180])
                elif name == "start":
                    r = self._post("/api/play", {})
                    if not (isinstance(r, dict) and r.get("ok")):
                        raise RuntimeError(str((r or {}).get("error", "无法开始演奏"))[:180])
                elif name in ("pause", "resume", "stop", "next", "previous"):
                    r = self._post("/api/player/" + name, {})
                    if not (isinstance(r, dict) and r.get("ok")):
                        raise RuntimeError(str((r or {}).get("error", "命令被拒绝"))[:180])
                else:
                    raise RuntimeError("未知悬浮条命令：%s" % name)
                self.last_command_error = None
            except Exception as exc:
                self.last_command_error = str(exc)[:240]

    def _enqueue(self, name: str, payload: Any = None) -> None:
        try: self._cmd_queue.put_nowait((name, payload))
        except Exception: pass

    def _activate_button(self, name: str) -> None:
        snap = self.snapshot or OverlaySnapshot()
        state = snap.state
        if name == "close":
            self._dismissed = True
            try:
                self._apply_view(compute_overlay_view(snap, dismissed=True))
            except Exception:
                pass
            return
        if name == "play":
            if state == "playing": self._enqueue("pause")
            elif state == "paused": self._enqueue("resume")
            else: self._enqueue("start")
        elif name == "stop":
            if state in ACTIVE or state == "counting": self._enqueue("stop")
        elif name == "prev": self._enqueue("previous")
        elif name == "next": self._enqueue("next")
        elif name == "speed": self._enqueue("speed")

    # ------------------------------------------------------------ window thread
    def _register_class(self) -> None:
        wc = WNDCLASSEXW(); wc.cbSize = ctypes.sizeof(WNDCLASSEXW); wc.style = 0; wc.lpfnWndProc = _WNDPROC_CALLBACK; wc.cbClsExtra = 0; wc.cbWndExtra = 0
        wc.hInstance = _kernel32.GetModuleHandleW(None); wc.hIcon = None; wc.hCursor = None; wc.hbrBackground = None; wc.lpszMenuName = None; wc.lpszClassName = CLASS_NAME; wc.hIconSm = None
        atom = _user32.RegisterClassExW(ctypes.byref(wc))
        if not atom and ctypes.get_last_error() != _WM["ERROR_CLASS_ALREADY_EXISTS"]:
            raise RuntimeError("RegisterClassExW 失败 (%d)" % ctypes.get_last_error())

    def _initial_position(self) -> tuple[int, int]:
        if self._saved_position is not None: return self._saved_position
        work = RECT(); ok = False
        try: ok = bool(_user32.SystemParametersInfoW(_WM["SPI_GETWORKAREA"], 0, ctypes.cast(ctypes.byref(work), ctypes.c_void_p), 0))
        except Exception: ok = False
        if ok and work.right > work.left and work.bottom > work.top:
            l, t, r, b = int(work.left), int(work.top), int(work.right), int(work.bottom)
        else:
            l = t = 0; r = int(_user32.GetSystemMetrics(_WM["SM_CXSCREEN"])) or 1920; b = int(_user32.GetSystemMetrics(_WM["SM_CYSCREEN"])) or 1080
        return l + (r - l - WIDTH) // 2, b - HEIGHT - 24

    def _apply_style(self, hwnd: int) -> None:
        alpha = max(1, min(255, int(round(self.opacity * 255))))
        if not _user32.SetLayeredWindowAttributes(hwnd, 0, alpha, _WM["LWA_ALPHA"]):
            raise RuntimeError("SetLayeredWindowAttributes 失败 (%d)" % ctypes.get_last_error())
        rgn = _gdi32.CreateRoundRectRgn(0, 0, WIDTH + 1, HEIGHT + 1, ROUND_DIAMETER, ROUND_DIAMETER)
        if not rgn or not _user32.SetWindowRgn(hwnd, rgn, True):
            raise RuntimeError("SetWindowRgn 失败 (%d)" % ctypes.get_last_error())

    def _create_resources(self) -> None:
        fonts = {"title": _make_font(15, 600, "Microsoft YaHei UI"), "small": _make_font(11, 500, "Microsoft YaHei UI"), "strong": _make_font(11, 700, "Microsoft YaHei UI"), "note": _make_font(28, 600, "Segoe UI Symbol"), "close": _make_font(16, 500, "Segoe UI Symbol"), "speed": _make_font(11, 700, "Segoe UI")}
        if any(not v for v in fonts.values()):
            raise RuntimeError("CreateFontW 失败")
        self._fonts = fonts
        self._cursor_arrow = _user32.LoadCursorW(None, ctypes.c_void_p(_WM["IDC_ARROW"])) or None
        self._cursor_hand = _user32.LoadCursorW(None, ctypes.c_void_p(_WM["IDC_HAND"])) or None

    def _free_resources(self) -> None:
        for h in (self._fonts or {}).values():
            try:
                if h: _gdi32.DeleteObject(h)
            except Exception: pass
        self._fonts = {}; self._cursor_arrow = self._cursor_hand = None

    def _thread_main(self) -> None:
        try:
            if self._stop_event.is_set(): return
            self._thread_id = int(_kernel32.GetCurrentThreadId())
            dummy = MSG(); _user32.PeekMessageW(ctypes.byref(dummy), None, 0, 0, _WM["PM_NOREMOVE"])
            self._register_class(); x, y = self._initial_position()
            created = _user32.CreateWindowExW(_EXT_STYLE, CLASS_NAME, WINDOW_TITLE, _WM["WS_POPUP"], int(x), int(y), WIDTH, HEIGHT, None, None, _kernel32.GetModuleHandleW(None), None)
            if not created: raise RuntimeError("CreateWindowExW 失败 (%d)" % ctypes.get_last_error())
            hwnd = int(created); self._hwnd = hwnd
            with _WINDOWS_LOCK: _WINDOWS[hwnd] = self
            if self._stop_event.is_set(): return
            self._apply_style(hwnd); self._create_resources()
            self._timer_id = int(_user32.SetTimer(hwnd, 1, max(50, int(self.poll_interval * 1000)), None) or 0)
            if not self._timer_id: raise RuntimeError("SetTimer 失败")
            self._creation_ok = True; self._ready_event.set(); self._safe_poll()
            msg = MSG()
            while not self._stop_event.is_set():
                res = int(_user32.GetMessageW(ctypes.byref(msg), None, 0, 0))
                if res == 0: break
                if res == -1: raise RuntimeError("GetMessageW 失败")
                _user32.TranslateMessage(ctypes.byref(msg)); _user32.DispatchMessageW(ctypes.byref(msg))
        except Exception as exc:
            self._set_error("悬浮控制条窗口异常：%s" % exc)
        finally:
            hwnd = self._hwnd
            if hwnd:
                try:
                    if _user32.IsWindow(hwnd): _user32.DestroyWindow(hwnd)
                except Exception: pass
                with _WINDOWS_LOCK: _WINDOWS.pop(hwnd, None)
            self._free_resources(); self._hwnd = None; self._thread_id = None; self._creation_ok = False; self._ready_event.set()

    # ------------------------------------------------------------ polling / view
    def _safe_poll(self) -> None:
        try:
            payload = _http_json(base.endpoint_url(self.base_url, "/api/player"), None, self._get_timeout)
            job_payload = None
            try:
                job_payload = _http_json(base.endpoint_url(self.base_url, "/api/job"), None, self._get_timeout)
            except Exception:
                job_payload = None
            snap = parse_overlay_payload(payload, job_payload)
        except Exception as exc:
            self.last_poll_error = str(exc)[:160]
            now = time.monotonic()
            if self._last_success <= 0 or now - self._last_success > 2.0:
                try: self._apply_view(compute_overlay_view(None))
                except Exception: pass
            return
        now = time.monotonic(); self._last_success = now; self.last_poll_error = None
        prev = self._last_active_state; self._last_active_state = snap.state
        if snap.state in ACTIVE and prev not in ACTIVE:
            self._dismissed = False
        with self._state_lock: self._snapshot = snap
        try: self._apply_view(compute_overlay_view(snap, dismissed=self._dismissed, seek_preview_ms=self._seek_preview_ms if self._seeking else None))
        except Exception as exc: self.last_error = "悬浮控制条刷新失败：%s" % exc

    def _apply_view(self, view: OverlayView) -> None:
        with self._state_lock: self._view = view
        hwnd = self._hwnd
        if not hwnd: return
        if view.visible:
            if not self._window_visible:
                _user32.ShowWindow(hwnd, _WM["SW_SHOWNOACTIVATE"]); self._window_visible = True; self._painted = None
            if view != self._painted:
                self._painted = view; _user32.InvalidateRect(hwnd, None, False)
        elif self._window_visible:
            _user32.ShowWindow(hwnd, _WM["SW_HIDE"]); self._window_visible = False; self._painted = None

    # ------------------------------------------------------------ message handling
    def _invalidate(self) -> None:
        try:
            if self._hwnd: _user32.InvalidateRect(self._hwnd, None, False)
        except Exception: pass

    def _handle_message(self, hwnd: int, msg: int, wparam: int, lparam: int) -> int:
        if msg == _WM["WM_MOUSEACTIVATE"]: return _WM["MA_NOACTIVATE"]
        if msg == _WM["WM_ERASEBKGND"]: return 1
        if msg == _WM["WM_PAINT"]:
            self._on_paint(hwnd); return 0
        if msg == _WM["WM_TIMER"]:
            if int(wparam) == self._timer_id and not self._stop_event.is_set(): self._safe_poll()
            return 0
        if msg == _WM["WM_MOUSEMOVE"]:
            self._on_mouse_move(hwnd, lparam); return 0
        if msg == _WM["WM_MOUSELEAVE"]:
            self._tracking = False
            if not self._seeking and not self._dragging and self._hover is not None:
                self._hover = None; self._invalidate()
            return 0
        if msg == _WM["WM_LBUTTONDOWN"]:
            self._on_down(hwnd, lparam); return 0
        if msg == _WM["WM_LBUTTONUP"]:
            self._on_up(hwnd, lparam); return 0
        if msg == _WM["WM_CAPTURECHANGED"]:
            self._pressed = None; self._dragging = False; self._seeking = False; self._seek_preview_ms = None; self._invalidate(); return 0
        if msg == _WM["WM_SETCURSOR"]:
            try:
                cur = self._cursor_hand if self._hover in ("prev", "play", "next", "stop", "speed", "progress") else self._cursor_arrow
                if cur: _user32.SetCursor(cur)
            except Exception: pass
            return 1
        if msg == _WM["WM_CLOSE"]:
            _user32.DestroyWindow(hwnd); return 0
        if msg == _WM["WM_DESTROY"]:
            try:
                if self._timer_id:
                    try: _user32.KillTimer(hwnd, self._timer_id)
                    except Exception: pass
                    self._timer_id = 0
            finally:
                with _WINDOWS_LOCK: _WINDOWS.pop(hwnd, None)
                try: _user32.PostQuitMessage(0)
                except Exception: pass
            return 0
        if msg == _WM["WM_NCDESTROY"]:
            with _WINDOWS_LOCK: _WINDOWS.pop(hwnd, None)
            return 0
        if msg in (_WM["WM_RBUTTONDOWN"], _WM["WM_RBUTTONUP"], _WM["WM_MBUTTONDOWN"], _WM["WM_MBUTTONUP"], _WM["WM_CONTEXTMENU"]):
            return 0
        return int(_user32.DefWindowProcW(hwnd, msg, wparam, lparam))

    def _seek_ms_from_x(self, x: int) -> int:
        snap = self.snapshot
        if not snap or snap.duration_ms <= 0: return 0
        ratio = max(0.0, min(1.0, (float(x) - PROGRESS_RECT[0]) / max(1.0, PROGRESS_RECT[2] - PROGRESS_RECT[0])))
        return int(round(ratio * snap.duration_ms))

    def _request_leave(self, hwnd: int) -> None:
        try:
            tr = TRACKMOUSEEVENT(ctypes.sizeof(TRACKMOUSEEVENT), _WM["TME_LEAVE"], hwnd, 0)
            if _user32.TrackMouseEvent(ctypes.byref(tr)): self._tracking = True
        except Exception: pass

    def _on_mouse_move(self, hwnd: int, lparam: int) -> None:
        x, y = _unpack(lparam)
        if self._seeking:
            self._seek_preview_ms = self._seek_ms_from_x(x)
            snap = self.snapshot
            if snap is not None:
                self._apply_view(compute_overlay_view(snap, dismissed=self._dismissed, seek_preview_ms=self._seek_preview_ms))
            return
        if self._dragging:
            pt = POINT()
            try:
                if _user32.GetCursorPos(ctypes.byref(pt)):
                    nx = int(pt.x) - self._drag_dx; ny = int(pt.y) - self._drag_dy
                    nx = max(0, min(int(_user32.GetSystemMetrics(_WM["SM_CXVIRTUALSCREEN"])) - WIDTH, nx))
                    ny = max(0, min(int(_user32.GetSystemMetrics(_WM["SM_CYVIRTUALSCREEN"])) - HEIGHT, ny))
                    _user32.SetWindowPos(hwnd, None, nx, ny, 0, 0, _WM["SWP_NOSIZE"] | _WM["SWP_NOZORDER"] | _WM["SWP_NOACTIVATE"])
            except Exception: pass
            return
        hit = _hit(x, y)
        new_hover = hit if hit in ("prev", "play", "next", "stop", "speed", "close", "progress") else None
        if self._pressed is not None:
            new_hover = self._pressed if hit == self._pressed else None
        if new_hover != self._hover:
            self._hover = new_hover; self._invalidate()
        self._request_leave(hwnd)

    def _on_down(self, hwnd: int, lparam: int) -> None:
        x, y = _unpack(lparam); hit = _hit(x, y); snap = self.snapshot
        if hit == "progress":
            if snap is not None and snap.state in ACTIVE and snap.duration_ms > 0:
                self._seeking = True; self._seek_preview_ms = self._seek_ms_from_x(x)
                try: _user32.SetCapture(hwnd)
                except Exception: pass
                self._apply_view(compute_overlay_view(snap, dismissed=self._dismissed, seek_preview_ms=self._seek_preview_ms)); return
        if hit in ("prev", "play", "next", "stop", "speed", "close"):
            self._pressed = hit; self._hover = hit
            try: _user32.SetCapture(hwnd)
            except Exception: pass
            self._invalidate(); return
        pt = POINT(); rc = RECT()
        try:
            if not _user32.GetCursorPos(ctypes.byref(pt)) or not _user32.GetWindowRect(hwnd, ctypes.byref(rc)): return
            self._drag_dx = int(pt.x) - int(rc.left); self._drag_dy = int(pt.y) - int(rc.top)
            self._dragging = True; self._pressed = None; self._hover = None
            _user32.SetCapture(hwnd); self._invalidate()
        except Exception: pass

    def _on_up(self, hwnd: int, lparam: int) -> None:
        x, y = _unpack(lparam); hit = _hit(x, y)
        if self._seeking:
            ms = self._seek_ms_from_x(x); self._seeking = False; self._seek_preview_ms = None
            try: _user32.ReleaseCapture()
            except Exception: pass
            self._enqueue("seek", ms)
            snap = self.snapshot
            if snap is not None: self._apply_view(compute_overlay_view(snap, dismissed=self._dismissed))
            return
        pressed = self._pressed; was_drag = self._dragging
        self._pressed = None; self._dragging = False
        self._hover = hit if (not was_drag and hit in ("prev", "play", "next", "stop", "speed", "close", "progress")) else None
        try: _user32.ReleaseCapture()
        except Exception: pass
        self._invalidate()
        if pressed is not None and hit == pressed:
            self._activate_button(pressed)

    # ------------------------------------------------------------ GDI painting
    def _on_paint(self, hwnd: int) -> None:
        ps = PAINTSTRUCT(); hdc = _user32.BeginPaint(hwnd, ctypes.byref(ps))
        try:
            if hdc: self._paint(hdc)
        finally:
            try: _user32.EndPaint(hwnd, ctypes.byref(ps))
            except Exception: pass

    def _icon_for_button(self, dc: Any, name: str, rect: tuple[int, int, int, int], color: tuple[int, int, int]) -> None:
        l, t, r, b = rect; cx = (l + r) // 2; cy = (t + b) // 2
        if name == "play":
            # 三角形或暂停双竖条；颜色由调用方传入
            snap = self.snapshot or OverlaySnapshot()
            if snap.state == "playing":
                _round_rect(dc, cx - 8, cy - 9, cx - 3, cy + 9, 3, fill=color)
                _round_rect(dc, cx + 3, cy - 9, cx + 8, cy + 9, 3, fill=color)
            else:
                _poly(dc, [(cx - 6, cy - 9), (cx + 10, cy), (cx - 6, cy + 9)], color)
        elif name == "prev":
            _poly(dc, [(cx - 9, cy), (cx - 1, cy - 8), (cx - 1, cy + 8)], color)
            _poly(dc, [(cx + 1, cy), (cx + 9, cy - 8), (cx + 9, cy + 8)], color)
        elif name == "next":
            _poly(dc, [(cx - 1, cy), (cx - 9, cy - 8), (cx - 9, cy + 8)], color)
            _poly(dc, [(cx + 9, cy), (cx + 1, cy - 8), (cx + 1, cy + 8)], color)
        elif name == "stop":
            _round_rect(dc, cx - 7, cy - 7, cx + 7, cy + 7, 4, fill=color)
        elif name == "speed":
            font = self._fonts.get("speed")
            if font:
                snap = self.snapshot or OverlaySnapshot()
                _draw_text(dc, _fmt_speed(snap.playback_speed), rect, font, color, _WM["DT_CENTER"] | _WM["DT_VCENTER"] | _WM["DT_SINGLELINE"] | _WM["DT_NOPREFIX"])
        elif name == "close":
            font = self._fonts.get("close")
            if font: _draw_text(dc, "×", rect, font, color, _WM["DT_CENTER"] | _WM["DT_VCENTER"] | _WM["DT_SINGLELINE"] | _WM["DT_NOPREFIX"])

    def _paint(self, target_dc: Any) -> None:
        view = self.view or compute_overlay_view(self.snapshot)
        paused = view.paused; active = view.active
        acc_a, acc_b = (C_PAUSED_A, C_PAUSED_B) if paused else (C_ACCENT_A, C_ACCENT_B)
        mem = _gdi32.CreateCompatibleDC(target_dc); bmp = old = None
        try:
            bmp = _gdi32.CreateCompatibleBitmap(target_dc, WIDTH, HEIGHT)
            if not bmp: raise RuntimeError("CreateCompatibleBitmap 失败")
            old = _gdi32.SelectObject(mem, bmp)
            # 1) 深蓝渐变底 + 顶部柔和高光带 + 描边
            _gradient_bg(mem, WIDTH, HEIGHT, C_BG_TOP, C_BG_BOTTOM)
            _round_rect(mem, 0, 0, WIDTH, HEIGHT, ROUND_DIAMETER, fill=None, border=C_BORDER, pen_width=1)
            _fill_rect(mem, (22, 1, WIDTH - 22, 2), _blend(C_BG_TOP, C_HI, 0.55))
            # 2) 左侧唱片/音符徽标（青蓝→紫渐变圆角方块 + 白色音符）
            _gradient_round(mem, ART_RECT, 16, C_ACCENT_A, C_ACCENT_B)
            note_font = self._fonts.get("note")
            if note_font: _draw_text(mem, "♪", ART_RECT, note_font, C_TITLE, _WM["DT_CENTER"] | _WM["DT_VCENTER"] | _WM["DT_SINGLELINE"] | _WM["DT_NOPREFIX"])
            # 3) 标题、状态点/文字、时间
            tf = self._fonts.get("title"); sf = self._fonts.get("small"); stf = self._fonts.get("strong")
            if tf: _draw_text(mem, view.title, (TITLE_RECT[0], TITLE_RECT[1], 244, TITLE_RECT[3]), tf, C_TITLE, _WM["DT_LEFT"] | _WM["DT_VCENTER"] | _WM["DT_SINGLELINE"] | _WM["DT_END_ELLIPSIS"] | _WM["DT_NOPREFIX"])
            if sf and view.mode_text:
                _draw_text(mem, view.mode_text, (244, TITLE_RECT[1], TITLE_RECT[2], TITLE_RECT[3]), sf, C_SUBTLE, _WM["DT_RIGHT"] | _WM["DT_VCENTER"] | _WM["DT_SINGLELINE"] | _WM["DT_NOPREFIX"])
            dot_col = acc_a if active else ((255, 171, 92) if view.state == "error" else C_MUTED)
            _dot(mem, DOT_CENTER[0], DOT_CENTER[1], 4, dot_col)
            if active: _dot(mem, DOT_CENTER[0] + 1, DOT_CENTER[1] - 1, 2, _blend(dot_col, (255, 255, 255), 0.55))
            if stf: _draw_text(mem, view.status_text, STATUS_RECT, stf, acc_a if paused else (C_SUBTLE if not active else _blend(acc_a, C_TITLE, 0.25)), _WM["DT_LEFT"] | _WM["DT_VCENTER"] | _WM["DT_SINGLELINE"] | _WM["DT_NOPREFIX"])
            if sf: _draw_text(mem, view.time_text, TIME_RECT, sf, C_SUBTLE, _WM["DT_LEFT"] | _WM["DT_VCENTER"] | _WM["DT_SINGLELINE"] | _WM["DT_NOPREFIX"])
            # 4) 进度条：底轨 + 渐变填充 + 拖动/悬停圆点
            _round_rect(mem, PROGRESS_RECT[0], PROGRESS_RECT[1], PROGRESS_RECT[2], PROGRESS_RECT[3], 6, fill=C_TRACK)
            tw = PROGRESS_RECT[2] - PROGRESS_RECT[0]; fw = int(round(tw * max(0.0, min(1.0, view.progress))))
            if fw > 0:
                fw = max(2, min(tw, fw)); bands = max(1, fw // 10)
                for i in range(bands):
                    xa = PROGRESS_RECT[0] + int(fw * i / bands); xb = PROGRESS_RECT[0] + int(fw * (i + 1) / bands)
                    if xb > xa: _fill_rect(mem, (xa, PROGRESS_RECT[1], xb, PROGRESS_RECT[3]), _blend(acc_a, acc_b, i / max(1, bands - 1)))
            if active and (self._hover == "progress" or self._seeking):
                kx = PROGRESS_RECT[0] + int(round(tw * view.progress)); ky = (PROGRESS_RECT[1] + PROGRESS_RECT[3]) // 2
                _dot(mem, kx, ky, 6, C_TITLE); _dot(mem, kx, ky, 4, acc_b)
            # 5) 右侧控制按钮
            for name, rect in BUTTONS:
                if name == "play":
                    cx = (rect[0] + rect[2]) // 2; cy = (rect[1] + rect[3]) // 2; rad = 25
                    if self._pressed == "play": ca, cb = C_PRIMARY_PRESS_A, C_PRIMARY_PRESS_B
                    elif self._hover == "play": ca, cb = C_PRIMARY_HOVER_A, C_PRIMARY_HOVER_B
                    elif active: ca, cb = acc_a, acc_b
                    else: ca, cb = (59, 78, 138), (84, 88, 174)
                    _gradient_round(mem, (cx - rad, cy - rad, cx + rad, cy + rad), rad * 2, ca, cb)
                    _round_rect(mem, cx - rad + 1, cy - rad + 1, cx + rad - 1, cy + rad - 1, rad * 2, border=_blend(ca, (255, 255, 255), 0.35), pen_width=1)
                    self._icon_for_button(mem, "play", rect, C_TITLE)
                else:
                    hovered = self._hover == name or self._pressed == name
                    if name == "close":
                        if hovered: _round_rect(mem, rect[0], rect[1], rect[2], rect[3], 16, fill=C_BTN_HOVER)
                        self._icon_for_button(mem, name, rect, C_TITLE if hovered else C_MUTED); continue
                    if name == "speed":
                        _round_rect(mem, rect[0], rect[1], rect[2], rect[3], 14, fill=C_BTN_PRESS if self._pressed == name else (C_BTN_HOVER if hovered else (28, 40, 76)), border=acc_b if hovered else (52, 71, 122), pen_width=1)
                        self._icon_for_button(mem, name, rect, C_TITLE if hovered else C_SUBTLE); continue
                    is_stop = name == "stop"; enabled = active or (name in ("prev", "next"))
                    if self._pressed == name: bg = C_BTN_PRESS
                    elif hovered: bg = (80, 42, 66) if is_stop else C_BTN_HOVER
                    else: bg = (44, 30, 56) if is_stop else (23, 34, 66)
                    _round_rect(mem, rect[0], rect[1], rect[2], rect[3], 18, fill=bg, border=((_blend((95, 53, 80), (233, 117, 150), 0.3)) if hovered and is_stop else (C_BTN_HOVER if hovered else (43, 58, 104))), pen_width=1)
                    color = (C_TITLE if hovered else ((255, 172, 190) if is_stop else C_SUBTLE)) if enabled else C_MUTED
                    self._icon_for_button(mem, name, rect, color)
            _gdi32.BitBlt(target_dc, 0, 0, WIDTH, HEIGHT, mem, 0, 0, _WM["SRCCOPY"])
        finally:
            try:
                if old: _gdi32.SelectObject(mem, old)
                if bmp: _gdi32.DeleteObject(bmp)
                _gdi32.DeleteDC(mem)
            except Exception: pass
