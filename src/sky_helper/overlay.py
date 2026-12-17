# -*- coding: utf-8 -*-
"""Sky弹琴助手 · 原生 Windows 透明悬浮演奏控制条（独立模块，默认不启用）。

设计要点（全部为本项目原创的标准库实现，不复制任何第三方源码或素材）：
  * 仅依赖 Python 标准库：ctypes + Win32 USER32/GDI32，HTTP 使用 urllib；
  * 不导入 controller / server / Tk / WebView，不修改主程序窗口，也不需要管理员权限；
  * OverlayBar(base_url).start() 在后台线程里创建 WS_POPUP 消息泵窗口；
    stop() 通过 PostMessage(WM_CLOSE) 关闭窗口并 join，可重复调用，可反复 start/stop；
  * 窗口线程负责消息泵、命中测试和 GDI 双缓冲绘制；演奏状态由窗口定时器约每 180ms
    GET {base_url}api/player；按钮命令进入 FIFO 队列，由单独的守护线程串行 POST，
    因此网络慢或服务未启动都不会卡住界面或主程序；
  * 只有 playing / paused 才显示控制条，其它状态自动隐藏；隐藏后仍继续低频轮询，
    一旦开始演奏会自动出现；
  * 窗口带 WS_EX_NOACTIVATE，不抢前台焦点；按住按钮以外的任意区域即可拖动，
    松开时若仍在同一个按钮上才触发命令（进度条暂不支持点击/拖动跳转）。

用法::

    from sky_helper.overlay import OverlayBar

    bar = OverlayBar("http://127.0.0.1:8765")   # 仅构造对象，不会开窗
    if bar.start():                              # 非阻塞；仅在后台线程初始化完成后返回 True
        ...
    bar.stop()                                   # 幂等；隐藏并结束轮询/命令线程

失败时 start() 返回 False 且 bar.last_error 给出原因，不会向主程序抛异常。
"""

from __future__ import annotations

import ctypes
import json
import math
import os
import queue
import threading
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Any

__all__ = [
    "OverlayBar",
    "PlayerSnapshot",
    "OverlayView",
    "WINDOW_WIDTH",
    "WINDOW_HEIGHT",
    "CORNER_RADIUS",
    "PAUSE_BUTTON_RECT",
    "STOP_BUTTON_RECT",
    "CLOSE_BUTTON_RECT",
    "TITLE_RECT",
    "TIME_RECT",
    "PROGRESS_RECT",
    "ACTIVE_STATES",
    "POLL_INTERVAL_SECONDS",
    "HTTP_TIMEOUT_SECONDS",
    "COMMAND_TIMEOUT_SECONDS",
    "normalize_base_url",
    "endpoint_url",
    "format_time",
    "format_progress",
    "truncate_title",
    "parse_player_payload",
    "is_active_state",
    "pause_command_for_state",
    "command_for_button",
    "command_path",
    "hit_test",
    "compute_view",
    "clamp_bar_position",
    "fetch_player_json",
    "post_player_command",
]

# ---------------------------------------------------------------------------
# 纯逻辑：布局、格式化、命中区域与命令选择（不依赖 Win32，可单独单测）
# ---------------------------------------------------------------------------

WINDOW_WIDTH = 460
WINDOW_HEIGHT = 66
CORNER_RADIUS = 16
CORNER_DIAMETER = CORNER_RADIUS * 2

# 按钮/文字矩形均为 (left, top, right, bottom)，右/下边界为开区间。
TITLE_RECT = (24, 8, 296, 29)
TIME_RECT = (24, 29, 296, 48)
PROGRESS_RECT = (24, 53, 438, 57)
ACCENT_RECT = (12, 16, 16, 50)
PAUSE_BUTTON_RECT = (306, 15, 354, 47)
STOP_BUTTON_RECT = (362, 15, 410, 47)
CLOSE_BUTTON_RECT = (418, 17, 444, 45)
BUTTON_RECTS = (
    ("pause", PAUSE_BUTTON_RECT),
    ("stop", STOP_BUTTON_RECT),
    ("close", CLOSE_BUTTON_RECT),
)
BUTTON_NAMES = ("pause", "stop", "close")

ACTIVE_STATES = ("playing", "paused")
POLL_INTERVAL_SECONDS = 0.18
HTTP_TIMEOUT_SECONDS = 0.6
COMMAND_TIMEOUT_SECONDS = 1.0
NETWORK_GRACE_SECONDS = 1.0
START_WAIT_SECONDS = 2.0
STOP_JOIN_SECONDS = 3.0
DEFAULT_OPACITY = 0.93
TITLE_MAX_COLUMNS = 32
MAX_RESPONSE_BYTES = 256 * 1024

STATE_LABELS = {
    "playing": "演奏中",
    "paused": "已暂停",
    "counting": "准备中",
    "idle": "就绪",
    "stopped": "已停止",
    "finished": "演奏结束",
    "error": "演奏出错",
}
COMMAND_PATHS = {
    "pause": "/api/player/pause",
    "resume": "/api/player/resume",
    "stop": "/api/player/stop",
}


@dataclass(frozen=True)
class PlayerSnapshot:
    """一次 GET /api/player 解析出的、界面真正需要的不可变快照。"""

    state: str = "idle"
    title: str = ""
    position_ms: int = 0
    duration_ms: int = 0

    @property
    def is_active(self) -> bool:
        return self.state in ACTIVE_STATES


@dataclass(frozen=True)
class OverlayView:
    """由快照推导出的纯展示模型；visible=False 时窗口应隐藏。"""

    visible: bool = False
    state: str = ""
    status_text: str = "就绪"
    title: str = "Sky弹琴助手"
    time_text: str = "00:00 / 00:00"
    progress: float = 0.0
    pause_label: str = "暂停"
    pause_command: str | None = None
    stop_enabled: bool = False


def _clamp_float(value: Any, low: float, high: float, fallback: float) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return fallback
    if not math.isfinite(number):
        return fallback
    return max(low, min(high, number))


def _coerce_ms(value: Any) -> int:
    """把接口里的毫秒值安全转成非负整数；bool、NaN、Infinity、负数和乱码都按 0 处理。"""
    if value is None or isinstance(value, bool):
        return 0
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return 0
        try:
            number = float(text)
        except (TypeError, ValueError, OverflowError):
            return 0
    elif isinstance(value, (int, float)):
        try:
            number = float(value)
        except (TypeError, ValueError, OverflowError):
            return 0
    else:
        return 0
    if not math.isfinite(number) or number <= 0.0:
        return 0
    return int(number)


def normalize_state(state: Any) -> str:
    if isinstance(state, str):
        return state.strip().lower()
    return ""


def is_active_state(state: Any) -> bool:
    return normalize_state(state) in ACTIVE_STATES


def normalize_base_url(base_url: Any) -> str:
    """校验并规范化服务基地址：只接受 http/https，去掉多余空白并保证以 / 结尾。"""
    if base_url is None:
        raise ValueError("base_url 不能为空")
    raw = str(base_url).strip()
    if not raw:
        raise ValueError("base_url 不能为空")
    if any(ch.isspace() for ch in raw):
        raise ValueError("base_url 不能包含空白字符")
    if "://" not in raw:
        raw = "http://" + raw
    parts = urllib.parse.urlsplit(raw)
    scheme = parts.scheme.lower()
    if scheme not in ("http", "https"):
        raise ValueError("base_url 只支持 http/https")
    if not parts.netloc:
        raise ValueError("base_url 缺少主机地址")
    if parts.query or parts.fragment:
        raise ValueError("base_url 不能携带查询参数或片段")
    try:
        _ = parts.port
    except ValueError as exc:
        raise ValueError("base_url 端口号无效") from exc
    path = parts.path or "/"
    if not path.endswith("/"):
        path += "/"
    return urllib.parse.urlunsplit((scheme, parts.netloc, path, "", ""))


def endpoint_url(base_url: str, path: str) -> str:
    """把接口路径接到规范化后的 base_url 后面，例如 .../api/player。"""
    base = normalize_base_url(base_url)
    suffix = str(path or "").lstrip("/")
    if not suffix:
        return base
    if any(ch.isspace() for ch in suffix) or "://" in suffix:
        raise ValueError("接口路径不合法")
    return base + suffix


def format_time(value_ms: Any) -> str:
    """毫秒 -> mm:ss（向下取整到秒；超过 99 分钟时分钟位自然增长，例如 125:03）。"""
    total_seconds = _coerce_ms(value_ms) // 1000
    minutes, seconds = divmod(total_seconds, 60)
    return "%02d:%02d" % (minutes, seconds)


def format_progress(position_ms: Any, duration_ms: Any) -> float:
    """进度比例 0.0~1.0；时长未知/非法时为 0.0，越界位置会被夹紧。"""
    position = _coerce_ms(position_ms)
    duration = _coerce_ms(duration_ms)
    if duration <= 0:
        return 0.0
    return max(0.0, min(1.0, float(position) / float(duration)))


def _clean_title(text: Any) -> str:
    if text is None:
        return ""
    raw = str(text)
    chars: list[str] = []
    for ch in raw:
        category = unicodedata.category(ch)
        if ch.isspace() or category in ("Cc", "Cf", "Cs", "Zl", "Zp"):
            chars.append(" ")
        else:
            chars.append(ch)
    return " ".join("".join(chars).split())


def _display_columns(ch: str) -> int:
    """按终端习惯估算显示宽度：全角/宽字符计 2 列，组合附加符号计 0 列，其余计 1 列。"""
    if unicodedata.category(ch) in ("Mn", "Me"):
        return 0
    if unicodedata.east_asian_width(ch) in ("W", "F"):
        return 2
    return 1


def truncate_title(text: Any, max_columns: int = TITLE_MAX_COLUMNS) -> str:
    """清洗曲名（折叠空白/控制字符）并按显示宽度截断，超长时以单字符省略号结尾。"""
    cleaned = _clean_title(text)
    try:
        limit = int(max_columns)
    except (TypeError, ValueError, OverflowError):
        limit = TITLE_MAX_COLUMNS
    if limit <= 0 or not cleaned:
        return ""
    widths = [_display_columns(ch) for ch in cleaned]
    if sum(widths) <= limit:
        return cleaned
    if limit == 1:
        return "…"
    budget = limit - 2  # 给省略号留 2 列余量（不同字体下省略号可能按全角渲染）
    out: list[str] = []
    used = 0
    for ch, width in zip(cleaned, widths):
        if used + width > budget:
            break
        out.append(ch)
        used += width
    return "".join(out).rstrip() + "…"


def parse_player_payload(payload: Any) -> PlayerSnapshot:
    """解析 GET /api/player 的 JSON，只提取 ok/player.state/title/positionMs/durationMs。"""
    if not isinstance(payload, dict):
        raise ValueError("演奏状态响应不是 JSON 对象")
    if payload.get("ok") is not True:
        error = payload.get("error")
        if isinstance(error, dict):
            detail = error.get("message") or error.get("code") or "服务端返回 ok=false"
        elif error:
            detail = str(error)
        else:
            detail = "服务端返回 ok=false"
        raise ValueError("演奏状态接口返回失败：%s" % detail)
    player = payload.get("player")
    if not isinstance(player, dict):
        raise ValueError("演奏状态响应缺少 player 对象")
    raw_title = player.get("title")
    if raw_title is None:
        title = ""
    elif isinstance(raw_title, str):
        title = raw_title
    else:
        title = str(raw_title)
    return PlayerSnapshot(
        state=normalize_state(player.get("state")),
        title=title,
        position_ms=_coerce_ms(player.get("positionMs")),
        duration_ms=_coerce_ms(player.get("durationMs")),
    )


def pause_command_for_state(state: Any) -> str | None:
    """暂停按钮是状态相关的切换键：playing->pause，paused->resume，其余无动作。"""
    normalized = normalize_state(state)
    if normalized == "playing":
        return "pause"
    if normalized == "paused":
        return "resume"
    return None


def command_for_button(button: Any, state: Any) -> str | None:
    """把“点了哪个按钮 + 当前演奏状态”映射成命令名；不负责发送网络请求。"""
    if button == "pause":
        return pause_command_for_state(state)
    if button == "stop":
        return "stop"
    if button == "close":
        return "hide"
    return None


def command_path(command: Any) -> str | None:
    return COMMAND_PATHS.get(command) if isinstance(command, str) else None


def hit_test(x: Any, y: Any) -> str | None:
    """返回命中的按钮名（pause/stop/close）；其余区域返回 None（按下后作为拖动区域）。"""
    try:
        px = float(x)
        py = float(y)
    except (TypeError, ValueError, OverflowError):
        return None
    if not (math.isfinite(px) and math.isfinite(py)):
        return None
    for name, rect in BUTTON_RECTS:
        if rect[0] <= px < rect[2] and rect[1] <= py < rect[3]:
            return name
    return None


def compute_view(snapshot: PlayerSnapshot | None, *, dismissed: bool = False, show_idle: bool = False) -> OverlayView:
    """根据快照计算展示模型。

    纯函数默认只在 playing/paused 显示；OverlayBar 传入 show_idle=True，
    这样用户在设置里开启悬浮条后即使还没开始演奏也能立刻看到它（就绪/已停止）。
    点“×”隐藏后 dismissed=True 保持隐藏，直到下一轮新的播放开始。
    """
    if snapshot is None:
        return OverlayView(visible=False, state="", status_text="就绪", title="Sky弹琴助手")
    state = normalize_state(snapshot.state)
    active = state in ACTIVE_STATES
    status_text = STATE_LABELS.get(state, "就绪")
    display_title = truncate_title(snapshot.title) or ("Sky弹琴助手" if show_idle and not active else "未命名曲目")
    duration = _coerce_ms(snapshot.duration_ms)
    position = _coerce_ms(snapshot.position_ms)
    if duration > 0:
        elapsed = min(position, duration)
    else:
        elapsed = 0
    time_text = "%s / %s" % (format_time(elapsed), format_time(duration))
    pause_command = pause_command_for_state(state) if active else None
    return OverlayView(
        visible=bool((active or show_idle) and not dismissed),
        state=state,
        status_text=status_text,
        title=display_title,
        time_text=time_text,
        progress=format_progress(position, duration),
        pause_label="继续" if state == "paused" else "暂停",
        pause_command=pause_command,
        stop_enabled=bool(active),
    )


def clamp_bar_position(
    x: int,
    y: int,
    left: int,
    top: int,
    right: int,
    bottom: int,
    width: int = WINDOW_WIDTH,
    height: int = WINDOW_HEIGHT,
) -> tuple[int, int]:
    """把悬浮条左上角夹紧到给定屏幕/工作区范围内，避免被拖到完全看不见的地方。"""
    max_x = max(left, right - width)
    max_y = max(top, bottom - height)
    return max(left, min(max_x, int(x))), max(top, min(max_y, int(y)))


# ---------------------------------------------------------------------------
# HTTP 客户端：独立访问演奏服务的 JSON 接口（禁用系统代理，避免本机流量被转发）
# ---------------------------------------------------------------------------

def _open_url(request: urllib.request.Request, timeout: float):
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    return opener.open(request, timeout=timeout)


def _response_charset(response: Any) -> str:
    try:
        headers = getattr(response, "headers", None)
        charset = headers.get_content_charset() if headers is not None else None
    except Exception:
        charset = None
    return charset or "utf-8"


def fetch_player_json(base_url: str, timeout: float = HTTP_TIMEOUT_SECONDS) -> Any:
    """GET {base_url}api/player 并解析 JSON；失败时抛 RuntimeError/ValueError，由调用方记录。"""
    url = endpoint_url(base_url, "/api/player")
    request = urllib.request.Request(
        url,
        headers={"Accept": "application/json", "Cache-Control": "no-cache"},
        method="GET",
    )
    try:
        with _open_url(request, timeout) as response:
            status = int(getattr(response, "status", 200) or 200)
            raw = response.read(MAX_RESPONSE_BYTES + 1)
            charset = _response_charset(response)
    except urllib.error.HTTPError as exc:
        raise RuntimeError("GET /api/player 失败：HTTP %s" % exc.code) from exc
    except Exception as exc:
        raise RuntimeError("无法连接演奏服务：%s" % exc) from exc
    if status != 200:
        raise RuntimeError("GET /api/player 失败：HTTP %s" % status)
    if len(raw) > MAX_RESPONSE_BYTES:
        raise RuntimeError("演奏状态响应过大")
    try:
        return json.loads(raw.decode(charset, errors="replace"))
    except Exception as exc:
        raise ValueError("演奏状态响应不是合法 JSON：%s" % exc) from exc


def post_player_command(base_url: str, command: str, timeout: float = COMMAND_TIMEOUT_SECONDS) -> bool:
    """POST 暂停/继续/停止命令；成功返回 True，未知或仅本地处理的命令返回 False，HTTP/网络失败抛 RuntimeError。"""
    path = command_path(command)
    if path is None:
        return False
    url = endpoint_url(base_url, path)
    request = urllib.request.Request(
        url,
        data=b"{}",
        headers={
            "Accept": "application/json",
            "Content-Type": "application/json; charset=utf-8",
            "Cache-Control": "no-cache",
        },
        method="POST",
    )
    try:
        with _open_url(request, timeout) as response:
            status = int(getattr(response, "status", 200) or 200)
            raw = response.read(MAX_RESPONSE_BYTES + 1)
            charset = _response_charset(response)
    except urllib.error.HTTPError as exc:
        raise RuntimeError("POST %s 失败：HTTP %s" % (path, exc.code)) from exc
    except Exception as exc:
        raise RuntimeError("无法连接演奏服务：%s" % exc) from exc
    if not 200 <= status < 300:
        raise RuntimeError("POST %s 失败：HTTP %s" % (path, status))
    if len(raw) > MAX_RESPONSE_BYTES:
        raise RuntimeError("命令响应过大")
    data: Any = None
    if raw:
        try:
            data = json.loads(raw.decode(charset, errors="replace"))
        except Exception:
            data = None
    if isinstance(data, dict) and data.get("ok") is False:
        error = data.get("error")
        if isinstance(error, dict):
            detail = error.get("message") or error.get("code") or "服务端拒绝命令"
        else:
            detail = str(error) if error else "服务端拒绝命令"
        raise RuntimeError("命令 %s 执行失败：%s" % (command, detail))
    return True


# ---------------------------------------------------------------------------
# Win32 常量与 ctypes 绑定（仅在 Windows 上加载；任何加载失败都不影响纯逻辑与主程序）
# ---------------------------------------------------------------------------

_IS_WINDOWS = os.name == "nt"
_WINDOWS_AVAILABLE = False
_WIN32_IMPORT_ERROR: str | None = None
_user32: Any = None
_gdi32: Any = None
_kernel32: Any = None
_WNDPROC_CALLBACK: Any = None
_WINDOWS: dict[int, "OverlayBar"] = {}
_WINDOWS_LOCK = threading.Lock()

WINDOW_CLASS_NAME = "SkyHelperOverlayBarWindow_v1"
WINDOW_TITLE = "Sky弹琴助手悬浮控制条"

# 窗口样式：置顶、工具窗口（不占任务栏）、不激活、分层透明；故意不包含 WS_EX_TRANSPARENT。
WS_POPUP = 0x80000000
WS_EX_TOPMOST = 0x00000008
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_LAYERED = 0x00080000
WS_EX_NOACTIVATE = 0x08000000
WS_EX_TRANSPARENT = 0x00000020
WINDOW_EX_STYLE = WS_EX_TOPMOST | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE | WS_EX_LAYERED

WM_DESTROY = 0x0002
WM_PAINT = 0x000F
WM_CLOSE = 0x0010
WM_QUIT = 0x0012
WM_ERASEBKGND = 0x0014
WM_SETCURSOR = 0x0020
WM_MOUSEACTIVATE = 0x0021
WM_CONTEXTMENU = 0x007B
WM_NCDESTROY = 0x0082
WM_TIMER = 0x0113
WM_MOUSEMOVE = 0x0200
WM_LBUTTONDOWN = 0x0201
WM_LBUTTONUP = 0x0202
WM_RBUTTONDOWN = 0x0204
WM_RBUTTONUP = 0x0205
WM_MBUTTONDOWN = 0x0207
WM_MBUTTONUP = 0x0208
WM_CAPTURECHANGED = 0x0215
WM_MOUSELEAVE = 0x02A3

MA_NOACTIVATE = 3
SW_HIDE = 0
SW_SHOWNOACTIVATE = 4
SWP_NOSIZE = 0x0001
SWP_NOZORDER = 0x0004
SWP_NOACTIVATE = 0x0010
LWA_ALPHA = 0x00000002
PM_NOREMOVE = 0x0000
TME_LEAVE = 0x00000002
HTCLIENT = 1
IDC_ARROW = 32512
IDC_HAND = 32649
SPI_GETWORKAREA = 0x0030
SM_CXSCREEN = 0
SM_CYSCREEN = 1
SM_XVIRTUALSCREEN = 76
SM_YVIRTUALSCREEN = 77
SM_CXVIRTUALSCREEN = 78
SM_CYVIRTUALSCREEN = 79
ERROR_CLASS_ALREADY_EXISTS = 1410
TIMER_ID = 1
SRCCOPY = 0x00CC0020
PS_SOLID = 0
TRANSPARENT = 1
DT_LEFT = 0x0000
DT_CENTER = 0x0001
DT_VCENTER = 0x0004
DT_SINGLELINE = 0x0020
DT_NOPREFIX = 0x0800
DT_END_ELLIPSIS = 0x8000

# 调色板（RGB 三元组；GDI 的 COLORREF 为 0x00BBGGRR，由 _colorref 转换）。
_COLOR_BG = (15, 23, 42)
_COLOR_BORDER = (51, 65, 85)
_COLOR_TITLE = (248, 250, 252)
_COLOR_MUTED = (148, 163, 184)
_COLOR_TRACK = (51, 65, 85)
_COLOR_DARK_TEXT = (8, 15, 30)
_COLOR_ACCENT_PLAYING = (56, 189, 248)
_COLOR_ACCENT_PLAYING_HOVER = (125, 211, 252)
_COLOR_ACCENT_PLAYING_PRESSED = (14, 165, 233)
_COLOR_ACCENT_PAUSED = (251, 191, 36)
_COLOR_ACCENT_PAUSED_HOVER = (253, 224, 71)
_COLOR_ACCENT_PAUSED_PRESSED = (245, 158, 11)
_COLOR_STOP_BG = (58, 32, 40)
_COLOR_STOP_BORDER = (107, 43, 54)
_COLOR_STOP_HOVER = (85, 39, 48)
_COLOR_STOP_PRESSED = (127, 29, 29)
_COLOR_STOP_TEXT = (252, 165, 165)
_COLOR_CLOSE_HOVER = (30, 41, 59)
_COLOR_CLOSE_PRESSED = (51, 65, 85)


def _colorref(rgb: tuple[int, int, int]) -> int:
    return int(rgb[0]) | (int(rgb[1]) << 8) | (int(rgb[2]) << 16)


def _unpack_lparam(lparam: int) -> tuple[int, int]:
    """从鼠标消息的 LPARAM 取出有符号客户区坐标。"""
    low = int(lparam) & 0xFFFF
    high = (int(lparam) >> 16) & 0xFFFF
    if low >= 0x8000:
        low -= 0x10000
    if high >= 0x8000:
        high -= 0x10000
    return low, high


if _IS_WINDOWS:
    try:
        # ---- 基础类型（显式位宽，保证 32/64 位 Python 下结构布局正确）----
        LRESULT = ctypes.c_ssize_t
        UINT = ctypes.c_uint
        DWORD = ctypes.c_uint32
        WPARAM = ctypes.c_size_t
        LPARAM = ctypes.c_ssize_t
        UINT_PTR = ctypes.c_size_t
        BOOL = ctypes.c_int
        COLORREF = ctypes.c_uint32
        HANDLE = ctypes.c_void_p
        HWND = HANDLE
        HINSTANCE = HANDLE
        HMODULE = HANDLE
        HDC = HANDLE
        HBRUSH = HANDLE
        HPEN = HANDLE
        HFONT = HANDLE
        HBITMAP = HANDLE
        HGDIOBJ = HANDLE
        HCURSOR = HANDLE
        HMENU = HANDLE
        HRGN = HANDLE
        WNDPROC = ctypes.WINFUNCTYPE(LRESULT, HWND, UINT, WPARAM, LPARAM)

        class RECT(ctypes.Structure):
            _fields_ = [
                ("left", ctypes.c_int32),
                ("top", ctypes.c_int32),
                ("right", ctypes.c_int32),
                ("bottom", ctypes.c_int32),
            ]

        class POINT(ctypes.Structure):
            _fields_ = [("x", ctypes.c_int32), ("y", ctypes.c_int32)]

        class MSG(ctypes.Structure):
            _fields_ = [
                ("hwnd", HWND),
                ("message", UINT),
                ("wParam", WPARAM),
                ("lParam", LPARAM),
                ("time", DWORD),
                ("pt", POINT),
                ("lPrivate", DWORD),
            ]

        class PAINTSTRUCT(ctypes.Structure):
            _fields_ = [
                ("hdc", HDC),
                ("fErase", BOOL),
                ("rcPaint", RECT),
                ("fRestore", BOOL),
                ("fIncUpdate", BOOL),
                ("rgbReserved", ctypes.c_byte * 32),
            ]

        class WNDCLASSEXW(ctypes.Structure):
            _fields_ = [
                ("cbSize", UINT),
                ("style", UINT),
                ("lpfnWndProc", WNDPROC),
                ("cbClsExtra", ctypes.c_int),
                ("cbWndExtra", ctypes.c_int),
                ("hInstance", HINSTANCE),
                ("hIcon", HANDLE),
                ("hCursor", HCURSOR),
                ("hbrBackground", HBRUSH),
                ("lpszMenuName", ctypes.c_wchar_p),
                ("lpszClassName", ctypes.c_wchar_p),
                ("hIconSm", HANDLE),
            ]

        class TRACKMOUSEEVENT(ctypes.Structure):
            _fields_ = [
                ("cbSize", DWORD),
                ("dwFlags", DWORD),
                ("hwndTrack", HWND),
                ("dwHoverTime", DWORD),
            ]

        # ---- 动态库与函数原型 ----
        _user32 = ctypes.WinDLL("user32", use_last_error=True)
        _gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
        _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

        def _bind(dll: Any, name: str, restype: Any, argtypes: list[Any]) -> Any:
            function = getattr(dll, name)
            function.restype = restype
            function.argtypes = argtypes
            return function

        _bind(_user32, "RegisterClassExW", ctypes.c_uint, [ctypes.POINTER(WNDCLASSEXW)])
        _bind(_user32, "CreateWindowExW", HWND, [DWORD, ctypes.c_wchar_p, ctypes.c_wchar_p, DWORD, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, HWND, HMENU, HINSTANCE, ctypes.c_void_p])
        _bind(_user32, "DefWindowProcW", LRESULT, [HWND, UINT, WPARAM, LPARAM])
        _bind(_user32, "DestroyWindow", BOOL, [HWND])
        _bind(_user32, "IsWindow", BOOL, [HWND])
        _bind(_user32, "ShowWindow", BOOL, [HWND, ctypes.c_int])
        _bind(_user32, "InvalidateRect", BOOL, [HWND, ctypes.c_void_p, BOOL])
        _bind(_user32, "PostMessageW", BOOL, [HWND, UINT, WPARAM, LPARAM])
        _bind(_user32, "PostThreadMessageW", BOOL, [DWORD, UINT, WPARAM, LPARAM])
        _bind(_user32, "PostQuitMessage", None, [ctypes.c_int])
        _bind(_user32, "GetMessageW", ctypes.c_int, [ctypes.POINTER(MSG), HWND, UINT, UINT])
        _bind(_user32, "PeekMessageW", BOOL, [ctypes.POINTER(MSG), HWND, UINT, UINT, UINT])
        _bind(_user32, "TranslateMessage", BOOL, [ctypes.POINTER(MSG)])
        _bind(_user32, "DispatchMessageW", LRESULT, [ctypes.POINTER(MSG)])
        _bind(_user32, "SetTimer", UINT_PTR, [HWND, UINT_PTR, UINT, ctypes.c_void_p])
        _bind(_user32, "KillTimer", BOOL, [HWND, UINT_PTR])
        _bind(_user32, "BeginPaint", HDC, [HWND, ctypes.POINTER(PAINTSTRUCT)])
        _bind(_user32, "EndPaint", BOOL, [HWND, ctypes.POINTER(PAINTSTRUCT)])
        _bind(_user32, "SetLayeredWindowAttributes", BOOL, [HWND, COLORREF, ctypes.c_ubyte, DWORD])
        _bind(_user32, "SetWindowRgn", ctypes.c_int, [HWND, HRGN, BOOL])
        _bind(_user32, "SetWindowPos", BOOL, [HWND, HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, UINT])
        _bind(_user32, "GetWindowRect", BOOL, [HWND, ctypes.POINTER(RECT)])
        _bind(_user32, "GetCursorPos", BOOL, [ctypes.POINTER(POINT)])
        _bind(_user32, "ScreenToClient", BOOL, [HWND, ctypes.POINTER(POINT)])
        _bind(_user32, "SetCapture", HWND, [HWND])
        _bind(_user32, "ReleaseCapture", BOOL, [])
        _bind(_user32, "TrackMouseEvent", BOOL, [ctypes.POINTER(TRACKMOUSEEVENT)])
        _bind(_user32, "LoadCursorW", HCURSOR, [HINSTANCE, ctypes.c_void_p])
        _bind(_user32, "SetCursor", HCURSOR, [HCURSOR])
        _bind(_user32, "SystemParametersInfoW", BOOL, [UINT, UINT, ctypes.c_void_p, UINT])
        _bind(_user32, "GetSystemMetrics", ctypes.c_int, [ctypes.c_int])

        _bind(_gdi32, "CreateCompatibleDC", HDC, [HDC])
        _bind(_gdi32, "CreateCompatibleBitmap", HBITMAP, [HDC, ctypes.c_int, ctypes.c_int])
        _bind(_gdi32, "SelectObject", HGDIOBJ, [HDC, HGDIOBJ])
        _bind(_gdi32, "DeleteObject", BOOL, [HGDIOBJ])
        _bind(_gdi32, "DeleteDC", BOOL, [HDC])
        _bind(_gdi32, "BitBlt", BOOL, [HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, HDC, ctypes.c_int, ctypes.c_int, DWORD])
        _bind(_gdi32, "CreateSolidBrush", HBRUSH, [COLORREF])
        _bind(_gdi32, "CreatePen", HPEN, [ctypes.c_int, ctypes.c_int, COLORREF])
        _bind(_gdi32, "CreateFontW", HFONT, [ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, DWORD, DWORD, DWORD, DWORD, DWORD, DWORD, DWORD, DWORD, ctypes.c_wchar_p])
        _bind(_gdi32, "RoundRect", BOOL, [HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int])
        _bind(_user32, "FillRect", ctypes.c_int, [HDC, ctypes.POINTER(RECT), HBRUSH])
        _bind(_gdi32, "SetBkMode", ctypes.c_int, [HDC, ctypes.c_int])
        _bind(_gdi32, "SetTextColor", COLORREF, [HDC, COLORREF])
        _bind(_user32, "DrawTextW", ctypes.c_int, [HDC, ctypes.c_wchar_p, ctypes.c_int, ctypes.POINTER(RECT), UINT])
        _bind(_gdi32, "GetStockObject", HGDIOBJ, [ctypes.c_int])
        _bind(_gdi32, "CreateRoundRectRgn", HRGN, [ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int])

        _bind(_kernel32, "GetModuleHandleW", HMODULE, [ctypes.c_wchar_p])
        _bind(_kernel32, "GetCurrentThreadId", DWORD, [])

        # ---- 窗口过程回调：全局仅一个 ctypes 函数指针，具体实例由 HWND 映射表找到 ----
        def _window_proc(hwnd: Any, msg: Any, wparam: Any, lparam: Any) -> int:
            bar: OverlayBar | None = None
            try:
                hwnd_int = int(hwnd or 0)
                with _WINDOWS_LOCK:
                    bar = _WINDOWS.get(hwnd_int)
                if bar is not None:
                    return int(bar._handle_message(hwnd_int, int(msg), int(wparam), int(lparam)))
            except Exception as exc:
                try:
                    if bar is not None:
                        bar._record_ui_error(exc)
                except Exception:
                    pass
            try:
                return int(_user32.DefWindowProcW(hwnd, msg, wparam, lparam))
            except Exception:
                return 0

        _WNDPROC_CALLBACK = WNDPROC(_window_proc)

        # ---- GDI 小工具（每次都成对恢复/释放对象，避免 GDI 句柄泄漏）----
        def _fill_rect(dc: HDC, rect: tuple[int, int, int, int], color: tuple[int, int, int]) -> None:
            brush = _gdi32.CreateSolidBrush(_colorref(color))
            if not brush:
                raise RuntimeError("CreateSolidBrush 失败")
            try:
                rc = RECT(int(rect[0]), int(rect[1]), int(rect[2]), int(rect[3]))
                _user32.FillRect(dc, ctypes.byref(rc), brush)
            finally:
                try:
                    _gdi32.DeleteObject(brush)
                except Exception:
                    pass

        def _round_rect(
            dc: HDC,
            left: int,
            top: int,
            right: int,
            bottom: int,
            radius: int,
            *,
            fill: tuple[int, int, int] | None = None,
            border: tuple[int, int, int] | None = None,
            pen_width: int = 1,
        ) -> None:
            brush: Any = None
            pen: Any = None
            old_brush: Any = None
            old_pen: Any = None
            try:
                if fill is not None:
                    brush = _gdi32.CreateSolidBrush(_colorref(fill))
                    if not brush:
                        raise RuntimeError("CreateSolidBrush 失败")
                if border is not None:
                    pen = _gdi32.CreatePen(PS_SOLID, int(pen_width), _colorref(border))
                    if not pen:
                        raise RuntimeError("CreatePen 失败")
                old_brush = _gdi32.SelectObject(dc, brush if brush else _gdi32.GetStockObject(5))  # NULL_BRUSH
                old_pen = _gdi32.SelectObject(dc, pen if pen else _gdi32.GetStockObject(8))      # NULL_PEN
                _gdi32.RoundRect(dc, int(left), int(top), int(right), int(bottom), int(radius), int(radius))
            finally:
                try:
                    if old_pen:
                        _gdi32.SelectObject(dc, old_pen)
                except Exception:
                    pass
                try:
                    if old_brush:
                        _gdi32.SelectObject(dc, old_brush)
                except Exception:
                    pass
                try:
                    if pen:
                        _gdi32.DeleteObject(pen)
                except Exception:
                    pass
                try:
                    if brush:
                        _gdi32.DeleteObject(brush)
                except Exception:
                    pass

        def _draw_text(
            dc: HDC,
            text: str,
            rect: tuple[int, int, int, int],
            font: Any,
            color: tuple[int, int, int],
            flags: int,
        ) -> None:
            if not text or not font:
                return
            old_font = _gdi32.SelectObject(dc, font)
            try:
                _gdi32.SetBkMode(dc, TRANSPARENT)
                _gdi32.SetTextColor(dc, _colorref(color))
                rc = RECT(int(rect[0]), int(rect[1]), int(rect[2]), int(rect[3]))
                _user32.DrawTextW(dc, text, -1, ctypes.byref(rc), int(flags))
            finally:
                try:
                    if old_font:
                        _gdi32.SelectObject(dc, old_font)
                except Exception:
                    pass

        def _make_font(px_height: int, weight: int, face: str = "Microsoft YaHei UI") -> Any:
            return _gdi32.CreateFontW(
                -int(px_height), 0, 0, 0, int(weight), 0, 0, 0,
                1,   # DEFAULT_CHARSET
                0,   # OUT_DEFAULT_PRECIS
                0,   # CLIP_DEFAULT_PRECIS
                5,   # CLEARTYPE_QUALITY
                0,   # DEFAULT_PITCH | FF_DONTCARE
                face,
            ) or None

        _WINDOWS_AVAILABLE = True
    except Exception as _setup_exc:  # pragma: no cover - 仅非标准 Windows 环境会走到
        _WINDOWS_AVAILABLE = False
        _WIN32_IMPORT_ERROR = "加载 Win32 接口失败：%s" % _setup_exc
else:
    _WIN32_IMPORT_ERROR = "悬浮控制条仅支持 Windows 桌面"


# ---------------------------------------------------------------------------
# OverlayBar：独立线程消息泵窗口 + 轮询 + 命令队列
# ---------------------------------------------------------------------------

class OverlayBar:
    """Sky弹琴助手透明悬浮演奏控制条（默认关闭，按需实例化并调用 start()）。

    参数:
        base_url: 本机演奏服务基地址，如 "http://127.0.0.1:8765"（末尾斜杠可有可无）。
        poll_interval: 轮询间隔秒，默认 0.18（限制在 0.05~2.0）。
        opacity: 整体不透明度 0.2~1.0，默认 0.93（SetLayeredWindowAttributes + LWA_ALPHA）。
        position: 可选初始左上角屏幕坐标 (x, y)；默认停在工作区底部居中、任务栏上方。
        get_timeout / command_timeout: 单次 HTTP 超时秒数。

    公开可读状态:
        base_url、is_running、hwnd、snapshot、view、last_error、
        last_poll_error、last_command_error、last_command。
    """

    def __init__(
        self,
        base_url: str,
        *,
        poll_interval: float = POLL_INTERVAL_SECONDS,
        opacity: float = DEFAULT_OPACITY,
        position: tuple[int, int] | None = None,
        get_timeout: float = HTTP_TIMEOUT_SECONDS,
        command_timeout: float = COMMAND_TIMEOUT_SECONDS,
    ) -> None:
        self._raw_base_url = "" if base_url is None else str(base_url)
        self._url_error: str | None = None
        try:
            self.base_url = normalize_base_url(self._raw_base_url)
        except ValueError as exc:
            self.base_url = self._raw_base_url.strip()
            self._url_error = "base_url 无效：%s" % exc
        self.poll_interval = _clamp_float(poll_interval, 0.05, 2.0, POLL_INTERVAL_SECONDS)
        self._opacity = _clamp_float(opacity, 0.2, 1.0, DEFAULT_OPACITY)
        self._get_timeout = _clamp_float(get_timeout, 0.05, 5.0, HTTP_TIMEOUT_SECONDS)
        self._command_timeout = _clamp_float(command_timeout, 0.05, 5.0, COMMAND_TIMEOUT_SECONDS)
        self._saved_position: tuple[int, int] | None = None
        if isinstance(position, (tuple, list)) and len(position) == 2:
            try:
                self._saved_position = (int(position[0]), int(position[1]))
            except (TypeError, ValueError, OverflowError):
                self._saved_position = None

        self._lifecycle_lock = threading.RLock()
        self._state_lock = threading.RLock()
        self.last_error: str | None = self._url_error
        self._last_poll_error: str | None = None
        self._last_command_error: str | None = None
        self._last_command: str | None = None

        self._thread: threading.Thread | None = None
        self._cmd_thread: threading.Thread | None = None
        self._cmd_queue: queue.Queue[str | None] = queue.Queue()
        self._stop_event = threading.Event()
        self._ready_event = threading.Event()
        self._creation_ok = False
        self._thread_id: int | None = None
        self._hwnd: int | None = None
        self._snapshot: PlayerSnapshot | None = None
        self._view: OverlayView | None = None
        self._last_success_at = 0.0
        self._timer_id = 0
        self._fonts: dict[str, Any] = {}
        self._cursor_arrow: Any = None
        self._cursor_hand: Any = None
        self._reset_ui_state()

    # ------------------------------------------------------------------ 对外生命周期与只读状态
    @property
    def is_running(self) -> bool:
        with self._lifecycle_lock:
            thread = self._thread
            return bool(thread is not None and thread.is_alive() and self._creation_ok and not self._stop_event.is_set())

    @property
    def hwnd(self) -> int | None:
        with self._lifecycle_lock:
            return self._hwnd

    @property
    def snapshot(self) -> PlayerSnapshot | None:
        with self._state_lock:
            return self._snapshot

    @property
    def view(self) -> OverlayView | None:
        with self._state_lock:
            return self._view

    @property
    def last_poll_error(self) -> str | None:
        with self._state_lock:
            return self._last_poll_error

    @property
    def last_command_error(self) -> str | None:
        with self._state_lock:
            return self._last_command_error

    @property
    def last_command(self) -> str | None:
        with self._state_lock:
            return self._last_command

    def start(self) -> bool:
        """非阻塞启动后台窗口线程与命令线程；已在运行时直接忽略并返回 True。

        只同步等待“窗口创建 + GDI 资源 + 定时器”完成（通常几毫秒，最多 START_WAIT_SECONDS），
        不会等待任何 HTTP 轮询或演奏结束。失败返回 False，原因写入 last_error，绝不抛出。
        """
        try:
            with self._lifecycle_lock:
                running = self._thread
                if running is not None and running.is_alive():
                    if self._creation_ok and not self._stop_event.is_set():
                        return True
                    return False
                if self._thread is not None and not self._thread.is_alive():
                    self._thread = None
                    self._hwnd = None
                    self._thread_id = None
                leftover = self._cmd_thread
                if leftover is not None and leftover.is_alive():
                    try:
                        self._cmd_queue.put_nowait(None)
                    except Exception:
                        pass
                    leftover.join(0.5)
                    if leftover.is_alive():
                        self._set_last_error("上一条悬浮控制条的命令线程尚未退出")
                        return False
                self._cmd_thread = None
                if self._url_error:
                    self._set_last_error(self._url_error)
                    return False
                if not _WINDOWS_AVAILABLE:
                    self._set_last_error(_WIN32_IMPORT_ERROR or "悬浮控制条仅支持 Windows 桌面")
                    return False

                self._reset_session_state()
                self._cmd_queue = queue.Queue()
                self._ready_event = threading.Event()
                self._stop_event = threading.Event()
                self._creation_ok = False
                self._thread_id = None
                self._hwnd = None
                cmd_thread = threading.Thread(target=self._command_loop, name="SkyHelperOverlayHTTP", daemon=True)
                window_thread = threading.Thread(target=self._thread_main, name="SkyHelperOverlayWindow", daemon=True)
                self._cmd_thread = cmd_thread
                self._thread = window_thread
                try:
                    cmd_thread.start()
                    window_thread.start()
                except Exception as exc:
                    self._stop_event.set()
                    try:
                        self._cmd_queue.put_nowait(None)
                    except Exception:
                        pass
                    for thread in (window_thread, cmd_thread):
                        if thread.is_alive():
                            try:
                                thread.join(0.5)
                            except Exception:
                                pass
                    self._cmd_thread = None
                    self._thread = None
                    self._hwnd = None
                    self._thread_id = None
                    self._set_last_error("无法启动悬浮控制条线程：%s" % exc)
                    return False

                ready = self._ready_event.wait(START_WAIT_SECONDS)
                if ready and self._creation_ok and window_thread.is_alive() and not self._stop_event.is_set():
                    return True
                if not ready:
                    self._set_last_error("创建悬浮控制条超时")
                elif self.last_error is None:
                    self._set_last_error("无法创建悬浮控制条窗口")
                self._request_threads_stop()
                self._join_threads_locked(window_thread, cmd_thread, 2.0)
                return False
        except Exception as exc:  # 防御性兜底：start() 永不向主程序抛异常
            self._set_last_error("启动悬浮控制条失败：%s" % exc)
            return False

    def stop(self) -> bool:
        """请求窗口线程关闭并 join 两个后台线程；幂等，未启动或已停止时直接返回 True。"""
        try:
            with self._lifecycle_lock:
                worker = self._thread
                cmd_thread = self._cmd_thread
                if worker is None and cmd_thread is None and self._hwnd is None:
                    return True
                self._request_threads_stop()
                ok = self._join_threads_locked(worker, cmd_thread, STOP_JOIN_SECONDS)
                if not ok:
                    self._set_last_error("停止悬浮控制条超时")
                return ok
        except Exception as exc:
            self._set_last_error("停止悬浮控制条失败：%s" % exc)
            return False

    def _set_last_error(self, message: str) -> None:
        self.last_error = message

    def _reset_ui_state(self) -> None:
        self._dismissed = False
        self._pressed_button: str | None = None
        self._hover_button: str | None = None
        self._dragging = False
        self._drag_dx = 0
        self._drag_dy = 0
        self._tracking_mouse = False
        self._window_visible = False
        self._painted_view: OverlayView | None = None

    def _reset_session_state(self) -> None:
        with self._state_lock:
            self.last_error = None
            self._last_poll_error = None
            self._last_command_error = None
            self._last_command = None
            self._snapshot = None
            self._view = None
            self._last_success_at = 0.0
        self._creation_ok = False
        self._timer_id = 0
        self._fonts = {}
        self._cursor_arrow = None
        self._cursor_hand = None
        self._reset_ui_state()

    def _request_threads_stop(self) -> None:
        self._stop_event.set()
        try:
            self._cmd_queue.put_nowait(None)
        except Exception:
            pass
        hwnd = self._hwnd
        posted = False
        if hwnd:
            try:
                posted = bool(_user32.PostMessageW(hwnd, WM_CLOSE, 0, 0))
            except Exception:
                posted = False
        if not posted:
            thread_id = self._thread_id
            worker = self._thread
            if thread_id and worker is not None and worker.is_alive():
                try:
                    _user32.PostThreadMessageW(thread_id, WM_QUIT, 0, 0)
                except Exception:
                    pass

    def _join_threads_locked(self, worker: threading.Thread | None, cmd_thread: threading.Thread | None, timeout: float) -> bool:
        deadline = time.monotonic() + max(0.0, float(timeout))
        current = threading.current_thread()
        all_stopped = True
        for thread in (worker, cmd_thread):
            if thread is None or thread is current:
                continue
            if thread.is_alive():
                try:
                    thread.join(max(0.0, deadline - time.monotonic()))
                except Exception:
                    pass
            if thread.is_alive():
                all_stopped = False
        if worker is not None and not worker.is_alive() and self._thread is worker:
            self._thread = None
            self._hwnd = None
            self._thread_id = None
        if cmd_thread is not None and not cmd_thread.is_alive() and self._cmd_thread is cmd_thread:
            self._cmd_thread = None
        return all_stopped

    # ------------------------------------------------------------------ 命令队列线程（唯一发 POST 的地方）
    def _command_loop(self) -> None:
        cmd_queue = self._cmd_queue
        stop_event = self._stop_event
        base_url = self.base_url
        while True:
            command = cmd_queue.get()
            if command is None:
                break
            if stop_event.is_set():
                continue  # 关闭过程中丢弃尚未发送的排队命令
            try:
                accepted = post_player_command(base_url, command, timeout=self._command_timeout)
                with self._state_lock:
                    self._last_command_error = None if accepted else "命令 %s 未被处理" % command
            except Exception as exc:
                message = str(exc) or exc.__class__.__name__
                with self._state_lock:
                    self._last_command_error = message

    def _activate_button(self, button: str) -> None:
        """窗口线程上执行：把按钮映射成命令；hide 本地立即隐藏，其余入队异步 POST。"""
        current = self._snapshot
        state = current.state if current is not None else ""
        command = command_for_button(button, state)
        if command is None:
            return
        if command == "hide":
            self._dismissed = True
            self._apply_view(compute_view(current, dismissed=True))
            return
        if command_path(command) is None:
            return
        with self._state_lock:
            self._last_command = command
            self._last_command_error = None
        try:
            self._cmd_queue.put_nowait(command)
        except Exception as exc:
            with self._state_lock:
                self._last_command_error = "命令入队失败：%s" % exc

    # ------------------------------------------------------------------ 窗口线程：创建、消息泵、清理
    def _register_window_class(self) -> None:
        wc = WNDCLASSEXW()
        wc.cbSize = ctypes.sizeof(WNDCLASSEXW)
        wc.style = 0
        wc.lpfnWndProc = _WNDPROC_CALLBACK
        wc.cbClsExtra = 0
        wc.cbWndExtra = 0
        wc.hInstance = _kernel32.GetModuleHandleW(None)
        wc.hIcon = None
        wc.hCursor = None
        wc.hbrBackground = None  # 全部自绘，禁用系统擦背景
        wc.lpszMenuName = None
        wc.lpszClassName = WINDOW_CLASS_NAME
        wc.hIconSm = None
        atom = _user32.RegisterClassExW(ctypes.byref(wc))
        if not atom:
            error = ctypes.get_last_error()
            if error != ERROR_CLASS_ALREADY_EXISTS:
                raise RuntimeError("RegisterClassExW 失败（WinError %d）" % error)

    def _initial_position(self) -> tuple[int, int]:
        if self._saved_position is not None:
            return self._saved_position
        work = RECT()
        ok = False
        try:
            ok = bool(_user32.SystemParametersInfoW(SPI_GETWORKAREA, 0, ctypes.cast(ctypes.byref(work), ctypes.c_void_p), 0))
        except Exception:
            ok = False
        if ok and int(work.right) > int(work.left) and int(work.bottom) > int(work.top):
            left, top, right, bottom = int(work.left), int(work.top), int(work.right), int(work.bottom)
        else:
            left = top = 0
            right = int(_user32.GetSystemMetrics(SM_CXSCREEN)) or WINDOW_WIDTH
            bottom = int(_user32.GetSystemMetrics(SM_CYSCREEN)) or WINDOW_HEIGHT
        x = left + (right - left - WINDOW_WIDTH) // 2
        y = bottom - WINDOW_HEIGHT - 72
        return clamp_bar_position(x, y, left, top, right, bottom)

    def _apply_layered_style(self, hwnd: int) -> None:
        alpha = max(1, min(255, int(round(self._opacity * 255.0))))
        if not _user32.SetLayeredWindowAttributes(hwnd, 0, alpha, LWA_ALPHA):
            raise RuntimeError("SetLayeredWindowAttributes 失败（WinError %d）" % ctypes.get_last_error())
        region = _gdi32.CreateRoundRectRgn(0, 0, WINDOW_WIDTH + 1, WINDOW_HEIGHT + 1, CORNER_DIAMETER, CORNER_DIAMETER)
        if not region:
            raise RuntimeError("CreateRoundRectRgn 失败（WinError %d）" % ctypes.get_last_error())
        if not _user32.SetWindowRgn(hwnd, region, True):
            error = ctypes.get_last_error()
            try:
                _gdi32.DeleteObject(region)
            except Exception:
                pass
            raise RuntimeError("SetWindowRgn 失败（WinError %d）" % error)
        # SetWindowRgn 成功后区域归系统所有，随窗口销毁自动释放，不能在此 DeleteObject。

    def _create_gdi_resources(self) -> None:
        fonts: dict[str, Any] = {}
        try:
            fonts["title"] = _make_font(16, 600)
            fonts["small"] = _make_font(12, 400)
            fonts["button"] = _make_font(13, 600)
            fonts["close"] = _make_font(18, 400)
            missing = [name for name, handle in fonts.items() if not handle]
            if missing:
                raise RuntimeError("CreateFontW 失败：%s" % ",".join(missing))
            self._fonts = fonts
        except Exception:
            for handle in fonts.values():
                try:
                    if handle:
                        _gdi32.DeleteObject(handle)
                except Exception:
                    pass
            self._fonts = {}
            raise
        try:
            self._cursor_arrow = _user32.LoadCursorW(None, ctypes.c_void_p(IDC_ARROW)) or None
            self._cursor_hand = _user32.LoadCursorW(None, ctypes.c_void_p(IDC_HAND)) or None
        except Exception:
            self._cursor_arrow = None
            self._cursor_hand = None

    def _destroy_gdi_resources(self) -> None:
        fonts = self._fonts or {}
        self._fonts = {}
        for handle in fonts.values():
            try:
                if handle:
                    _gdi32.DeleteObject(handle)
            except Exception:
                pass
        self._cursor_arrow = None
        self._cursor_hand = None

    def _thread_main(self) -> None:
        try:
            stop_event = self._stop_event
            if stop_event.is_set():
                return
            self._thread_id = int(_kernel32.GetCurrentThreadId())
            dummy = MSG()
            _user32.PeekMessageW(ctypes.byref(dummy), None, 0, 0, PM_NOREMOVE)  # 先建立线程消息队列
            self._register_window_class()
            x, y = self._initial_position()
            hinstance = _kernel32.GetModuleHandleW(None)
            created = _user32.CreateWindowExW(
                WINDOW_EX_STYLE,
                WINDOW_CLASS_NAME,
                WINDOW_TITLE,
                WS_POPUP,
                int(x), int(y), WINDOW_WIDTH, WINDOW_HEIGHT,
                None, None, hinstance, None,
            )
            if not created:
                raise RuntimeError("CreateWindowExW 失败（WinError %d）" % ctypes.get_last_error())
            hwnd = int(created)
            self._hwnd = hwnd
            with _WINDOWS_LOCK:
                _WINDOWS[hwnd] = self
            if stop_event.is_set():
                return  # finally 中销毁刚创建的窗口
            self._apply_layered_style(hwnd)
            self._create_gdi_resources()
            if stop_event.is_set():
                return
            interval_ms = max(50, int(round(self.poll_interval * 1000.0)))
            timer = int(_user32.SetTimer(hwnd, TIMER_ID, interval_ms, None) or 0)
            if not timer:
                raise RuntimeError("SetTimer 失败（WinError %d）" % ctypes.get_last_error())
            self._timer_id = timer
            self._creation_ok = True
            self.last_error = None
            self._ready_event.set()
            self._safe_poll()  # 首次立即查询；之后由 WM_TIMER 驱动
            msg = MSG()
            while not stop_event.is_set():
                result = int(_user32.GetMessageW(ctypes.byref(msg), None, 0, 0))
                if result == 0:
                    break  # WM_QUIT
                if result == -1:
                    raise RuntimeError("GetMessageW 失败（WinError %d）" % ctypes.get_last_error())
                _user32.TranslateMessage(ctypes.byref(msg))
                _user32.DispatchMessageW(ctypes.byref(msg))
        except Exception as exc:
            message = str(exc) or exc.__class__.__name__
            if self._creation_ok:
                self._set_last_error("悬浮控制条界面线程异常：%s" % message)
            else:
                self._set_last_error("悬浮控制条初始化失败：%s" % message)
            self._creation_ok = False
        finally:
            self._creation_ok = False
            hwnd_now = self._hwnd
            if hwnd_now:
                try:
                    if _user32.IsWindow(hwnd_now):
                        _user32.DestroyWindow(hwnd_now)
                except Exception:
                    pass
                with _WINDOWS_LOCK:
                    _WINDOWS.pop(hwnd_now, None)
            try:
                self._destroy_gdi_resources()
            except Exception:
                pass
            self._hwnd = None
            self._thread_id = None
            self._ready_event.set()

    # ------------------------------------------------------------------ 窗口线程：HTTP 轮询与可见性
    def _safe_poll(self) -> None:
        try:
            self._poll_once()
        except Exception as exc:
            self._record_poll_error(exc)
            self._on_poll_failure()

    def _record_poll_error(self, exc: BaseException) -> None:
        message = str(exc) or exc.__class__.__name__
        with self._state_lock:
            self._last_poll_error = message

    def _poll_once(self) -> None:
        if self._stop_event.is_set():
            return
        try:
            payload = fetch_player_json(self.base_url, timeout=self._get_timeout)
            snapshot = parse_player_payload(payload)
        except Exception as exc:
            self._record_poll_error(exc)
            self._on_poll_failure()
            return
        now = time.monotonic()
        with self._state_lock:
            self._snapshot = snapshot
            self._last_success_at = now
            self._last_poll_error = None
        # 新的播放/暂停会话开始时，重新自动显示（即使用户上一轮点过 × 隐藏）。
        prev_state = getattr(self, "_last_active_state", None)
        self._last_active_state = snapshot.state
        if snapshot.state in ACTIVE_STATES and prev_state not in ACTIVE_STATES:
            self._dismissed = False
        self._apply_view(compute_view(snapshot, dismissed=self._dismissed, show_idle=True))

    def _on_poll_failure(self) -> None:
        now = time.monotonic()
        with self._state_lock:
            last_ok = self._last_success_at
        # 短暂网络抖动保持原界面（最多 NETWORK_GRACE_SECONDS），持续失联则自动隐藏，避免残留假进度。
        if last_ok <= 0.0 or (now - last_ok) > NETWORK_GRACE_SECONDS:
            try:
                self._apply_view(compute_view(None, dismissed=self._dismissed))
            except Exception as exc:
                self._set_last_error("悬浮控制条刷新失败：%s" % exc)

    def _apply_view(self, view: OverlayView) -> None:
        with self._state_lock:
            self._view = view
        hwnd = self._hwnd
        if not hwnd:
            return
        if view.visible:
            if not self._window_visible:
                # SW_SHOWNOACTIVATE：显示但不激活、不抢游戏前台焦点；WS_EX_TOPMOST 保证置顶。
                _user32.ShowWindow(hwnd, SW_SHOWNOACTIVATE)
                self._window_visible = True
                self._painted_view = None
            if view != self._painted_view:
                self._painted_view = view
                try:
                    _user32.InvalidateRect(hwnd, None, False)
                except Exception as exc:
                    self._record_ui_error(exc)
        elif self._window_visible:
            try:
                _user32.ShowWindow(hwnd, SW_HIDE)
            except Exception as exc:
                self._record_ui_error(exc)
            self._window_visible = False
            self._painted_view = None

    def _record_ui_error(self, exc: BaseException) -> None:
        self.last_error = "悬浮控制条界面异常：%s" % (str(exc) or exc.__class__.__name__)

    # ------------------------------------------------------------------ 窗口线程：消息分发
    def _handle_message(self, hwnd: int, msg: int, wparam: int, lparam: int) -> int:
        if msg == WM_MOUSEACTIVATE:
            return MA_NOACTIVATE
        if msg == WM_ERASEBKGND:
            return 1
        if msg == WM_PAINT:
            self._on_paint(hwnd)
            return 0
        if msg == WM_TIMER:
            if int(wparam) == self._timer_id and not self._stop_event.is_set():
                self._safe_poll()
            return 0
        if msg == WM_MOUSEMOVE:
            self._on_mouse_move(hwnd, lparam)
            return 0
        if msg == WM_MOUSELEAVE:
            self._tracking_mouse = False
            if self._hover_button is not None and not self._dragging:
                self._hover_button = None
                self._invalidate(hwnd)
            return 0
        if msg == WM_LBUTTONDOWN:
            self._on_lbutton_down(hwnd, lparam)
            return 0
        if msg == WM_LBUTTONUP:
            self._on_lbutton_up(hwnd, lparam)
            return 0
        if msg == WM_CAPTURECHANGED:
            if self._dragging or self._pressed_button is not None:
                self._dragging = False
                self._pressed_button = None
                self._hover_button = None
                self._invalidate(hwnd)
            return 0
        if msg == WM_SETCURSOR:
            self._on_set_cursor(hwnd)
            return 1
        if msg == WM_CLOSE:
            _user32.DestroyWindow(hwnd)
            return 0
        if msg == WM_DESTROY:
            try:
                if self._timer_id:
                    try:
                        _user32.KillTimer(hwnd, self._timer_id)
                    except Exception:
                        pass
                    self._timer_id = 0
            finally:
                with _WINDOWS_LOCK:
                    _WINDOWS.pop(hwnd, None)
                try:
                    _user32.PostQuitMessage(0)
                except Exception:
                    pass
            return 0
        if msg == WM_NCDESTROY:
            with _WINDOWS_LOCK:
                _WINDOWS.pop(hwnd, None)
            return 0
        if msg in (WM_RBUTTONDOWN, WM_RBUTTONUP, WM_MBUTTONDOWN, WM_MBUTTONUP, WM_CONTEXTMENU):
            return 0
        return int(_user32.DefWindowProcW(hwnd, msg, wparam, lparam))

    # ------------------------------------------------------------------ 窗口线程：鼠标 / 拖动 / 光标
    def _invalidate(self, hwnd: int) -> None:
        try:
            _user32.InvalidateRect(hwnd, None, False)
        except Exception:
            pass

    def _hover_for(self, x: int, y: int) -> str | None:
        hit = hit_test(x, y)
        return hit if hit in BUTTON_NAMES else None

    def _request_mouse_leave(self, hwnd: int) -> None:
        try:
            track = TRACKMOUSEEVENT(ctypes.sizeof(TRACKMOUSEEVENT), TME_LEAVE, hwnd, 0)
            if _user32.TrackMouseEvent(ctypes.byref(track)):
                self._tracking_mouse = True
        except Exception:
            pass

    def _on_mouse_move(self, hwnd: int, lparam: int) -> None:
        if self._dragging:
            self._drag_to_cursor(hwnd)
            return
        x, y = _unpack_lparam(lparam)
        new_hover = self._hover_for(x, y)
        if new_hover != self._hover_button:
            self._hover_button = new_hover
            self._invalidate(hwnd)
        if not self._tracking_mouse:
            self._request_mouse_leave(hwnd)

    def _on_lbutton_down(self, hwnd: int, lparam: int) -> None:
        x, y = _unpack_lparam(lparam)
        hit = hit_test(x, y)
        if hit in BUTTON_NAMES:
            self._pressed_button = hit
            self._hover_button = hit
            try:
                _user32.SetCapture(hwnd)
            except Exception:
                pass
            self._invalidate(hwnd)
            return
        # 按钮之外的任意区域：按下即开始手动拖动（不进入系统标题栏拖动，不会激活窗口）。
        point = POINT()
        rect = RECT()
        try:
            if not _user32.GetCursorPos(ctypes.byref(point)) or not _user32.GetWindowRect(hwnd, ctypes.byref(rect)):
                return
        except Exception:
            return
        self._drag_dx = int(point.x) - int(rect.left)
        self._drag_dy = int(point.y) - int(rect.top)
        self._dragging = True
        self._pressed_button = None
        self._hover_button = None
        try:
            _user32.SetCapture(hwnd)
        except Exception:
            pass
        self._invalidate(hwnd)

    def _on_lbutton_up(self, hwnd: int, lparam: int) -> None:
        x, y = _unpack_lparam(lparam)
        pressed = self._pressed_button
        was_dragging = self._dragging
        self._pressed_button = None
        self._dragging = False
        hit = hit_test(x, y)
        self._hover_button = hit if (not was_dragging and hit in BUTTON_NAMES) else None
        try:
            _user32.ReleaseCapture()
        except Exception:
            pass
        self._invalidate(hwnd)
        if pressed is not None and hit == pressed:
            self._activate_button(pressed)

    def _virtual_screen_bounds(self) -> tuple[int, int, int, int] | None:
        try:
            left = int(_user32.GetSystemMetrics(SM_XVIRTUALSCREEN))
            top = int(_user32.GetSystemMetrics(SM_YVIRTUALSCREEN))
            width = int(_user32.GetSystemMetrics(SM_CXVIRTUALSCREEN))
            height = int(_user32.GetSystemMetrics(SM_CYVIRTUALSCREEN))
        except Exception:
            return None
        if width <= 0 or height <= 0:
            return None
        return left, top, left + width, top + height

    def _drag_to_cursor(self, hwnd: int) -> None:
        point = POINT()
        try:
            if not _user32.GetCursorPos(ctypes.byref(point)):
                return
        except Exception:
            return
        nx = int(point.x) - self._drag_dx
        ny = int(point.y) - self._drag_dy
        bounds = self._virtual_screen_bounds()
        if bounds is not None:
            nx, ny = clamp_bar_position(nx, ny, *bounds)
        try:
            if _user32.SetWindowPos(hwnd, None, nx, ny, 0, 0, SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE):
                self._saved_position = (nx, ny)
        except Exception as exc:
            self._record_ui_error(exc)

    def _on_set_cursor(self, hwnd: int) -> None:
        try:
            point = POINT()
            cursor = self._cursor_arrow
            if _user32.GetCursorPos(ctypes.byref(point)):
                _user32.ScreenToClient(hwnd, ctypes.byref(point))
                if self._hover_for(int(point.x), int(point.y)) is not None and self._cursor_hand:
                    cursor = self._cursor_hand
            if cursor:
                _user32.SetCursor(cursor)
        except Exception:
            pass

    # ------------------------------------------------------------------ 窗口线程：GDI 双缓冲绘制
    def _on_paint(self, hwnd: int) -> None:
        paint = PAINTSTRUCT()
        hdc = _user32.BeginPaint(hwnd, ctypes.byref(paint))
        if not hdc:
            return
        try:
            self._paint(hdc)
        finally:
            try:
                _user32.EndPaint(hwnd, ctypes.byref(paint))
            except Exception:
                pass

    def _paint(self, target_dc: Any) -> None:
        view = self._view
        if view is None:
            view = compute_view(None)
        fonts = self._fonts or {}
        paused = view.state == "paused"
        accent = _COLOR_ACCENT_PAUSED if paused else _COLOR_ACCENT_PLAYING

        mem_dc = _gdi32.CreateCompatibleDC(target_dc)
        if not mem_dc:
            raise RuntimeError("CreateCompatibleDC 失败")
        bitmap: Any = None
        old_bitmap: Any = None
        try:
            bitmap = _gdi32.CreateCompatibleBitmap(target_dc, WINDOW_WIDTH, WINDOW_HEIGHT)
            if not bitmap:
                raise RuntimeError("CreateCompatibleBitmap 失败")
            old_bitmap = _gdi32.SelectObject(mem_dc, bitmap)

            # 1) 深色底 + 细描边（圆角由窗口区域裁剪；整体半透明由 LWA_ALPHA 控制）
            _fill_rect(mem_dc, (0, 0, WINDOW_WIDTH, WINDOW_HEIGHT), _COLOR_BG)
            _round_rect(mem_dc, 0, 0, WINDOW_WIDTH - 1, WINDOW_HEIGHT - 1, CORNER_DIAMETER, border=_COLOR_BORDER, pen_width=1)
            # 2) 左侧状态色条（播放青蓝 / 暂停琥珀）
            _round_rect(mem_dc, ACCENT_RECT[0], ACCENT_RECT[1], ACCENT_RECT[2], ACCENT_RECT[3], 4, fill=accent)
            # 3) 曲名（已是清洗截断后的短串，再用 GDI 省略号兜底）与时间
            title_font = fonts.get("title")
            if title_font:
                _draw_text(mem_dc, view.title, TITLE_RECT, title_font, _COLOR_TITLE, DT_LEFT | DT_VCENTER | DT_SINGLELINE | DT_END_ELLIPSIS | DT_NOPREFIX)
            small_font = fonts.get("small")
            if small_font:
                _draw_text(mem_dc, view.time_text, TIME_RECT, small_font, _COLOR_MUTED, DT_LEFT | DT_VCENTER | DT_SINGLELINE | DT_NOPREFIX)
            # 4) 细进度条：底轨 + 按比例填充的圆角亮条
            _round_rect(mem_dc, PROGRESS_RECT[0], PROGRESS_RECT[1], PROGRESS_RECT[2], PROGRESS_RECT[3], 4, fill=_COLOR_TRACK)
            track_width = PROGRESS_RECT[2] - PROGRESS_RECT[0]
            fill_width = int(round(track_width * max(0.0, min(1.0, float(view.progress)))))
            if fill_width > 0 and view.progress > 0.0:
                fill_width = max(2, min(track_width, fill_width))
                _round_rect(mem_dc, PROGRESS_RECT[0], PROGRESS_RECT[1], PROGRESS_RECT[0] + fill_width, PROGRESS_RECT[3], 4, fill=accent)
            # 5) 暂停/继续按钮（文字随 playing/paused 切换，底色随状态变青蓝/琥珀）
            button_font = fonts.get("button")
            pause_rect = PAUSE_BUTTON_RECT
            pause_fill = accent
            if self._pressed_button == "pause":
                pause_fill = _COLOR_ACCENT_PAUSED_PRESSED if paused else _COLOR_ACCENT_PLAYING_PRESSED
            elif self._hover_button == "pause":
                pause_fill = _COLOR_ACCENT_PAUSED_HOVER if paused else _COLOR_ACCENT_PLAYING_HOVER
            _round_rect(mem_dc, pause_rect[0], pause_rect[1], pause_rect[2], pause_rect[3], 10, fill=pause_fill)
            if button_font:
                _draw_text(mem_dc, view.pause_label, pause_rect, button_font, _COLOR_DARK_TEXT, DT_CENTER | DT_VCENTER | DT_SINGLELINE | DT_NOPREFIX)
            # 6) 停止按钮（暗红描边）
            stop_rect = STOP_BUTTON_RECT
            stop_fill = _COLOR_STOP_BG
            if self._pressed_button == "stop":
                stop_fill = _COLOR_STOP_PRESSED
            elif self._hover_button == "stop":
                stop_fill = _COLOR_STOP_HOVER
            _round_rect(mem_dc, stop_rect[0], stop_rect[1], stop_rect[2], stop_rect[3], 10, fill=stop_fill, border=_COLOR_STOP_BORDER, pen_width=1)
            if button_font:
                _draw_text(mem_dc, "停止", stop_rect, button_font, _COLOR_STOP_TEXT, DT_CENTER | DT_VCENTER | DT_SINGLELINE | DT_NOPREFIX)
            # 7) 关闭/隐藏按钮
            close_rect = CLOSE_BUTTON_RECT
            close_fill: tuple[int, int, int] | None = None
            close_color = _COLOR_MUTED
            if self._pressed_button == "close":
                close_fill = _COLOR_CLOSE_PRESSED
                close_color = _COLOR_TITLE
            elif self._hover_button == "close":
                close_fill = _COLOR_CLOSE_HOVER
                close_color = _COLOR_TITLE
            if close_fill is not None:
                _round_rect(mem_dc, close_rect[0], close_rect[1], close_rect[2], close_rect[3], 8, fill=close_fill)
            close_font = fonts.get("close") or button_font
            if close_font:
                _draw_text(mem_dc, "×", (close_rect[0], close_rect[1] - 1, close_rect[2], close_rect[3] - 1), close_font, close_color, DT_CENTER | DT_VCENTER | DT_SINGLELINE | DT_NOPREFIX)
            # 8) 一次性拷回屏幕 DC：所有绘制都在内存位图上完成，避免闪烁
            if not _gdi32.BitBlt(target_dc, 0, 0, WINDOW_WIDTH, WINDOW_HEIGHT, mem_dc, 0, 0, SRCCOPY):
                raise RuntimeError("BitBlt 失败")
        finally:
            try:
                if old_bitmap:
                    _gdi32.SelectObject(mem_dc, old_bitmap)
            except Exception:
                pass
            try:
                if bitmap:
                    _gdi32.DeleteObject(bitmap)
            except Exception:
                pass
            try:
                _gdi32.DeleteDC(mem_dc)
            except Exception:
                pass
