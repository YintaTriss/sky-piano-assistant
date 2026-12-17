# -*- coding: utf-8 -*-
"""悬浮控制条纯逻辑与 HTTP 客户端单测（不创建任何窗口，可在无桌面会话下运行）。"""
from __future__ import annotations

import ast
import json
import queue
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import pytest

from sky_helper import overlay


# ---------------------------------------------------------------------------
# 本地假演奏服务：只用于验证独立 HTTP 客户端实际发出的方法、路径与响应处理
# ---------------------------------------------------------------------------

class _FakePlayerHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):  # noqa: A003 - 静默测试日志
        return

    def _send(self, status: int, body: bytes, content_type: str = "application/json; charset=utf-8") -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):  # noqa: N802
        srv = self.server
        with srv.lock:
            srv.gets.append(self.path)
        if self.path == "/api/player":
            with srv.lock:
                payload = json.dumps({"ok": True, "player": dict(srv.player), "extra": "ignored"}, ensure_ascii=False).encode("utf-8")
            self._send(200, payload)
        elif self.path.startswith("/api/badjson"):
            self._send(200, b"not-json", "text/plain; charset=utf-8")
        elif self.path.startswith("/api/error"):
            self._send(500, b'{"ok": false, "error": {"message": "boom"}}')
        else:
            self._send(404, b'{"ok": false}')

    def do_POST(self):  # noqa: N802
        srv = self.server
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        body = self.rfile.read(length) if length > 0 else b""
        with srv.lock:
            srv.posts.append((self.path, body, self.headers.get("Content-Type") or ""))
            mode = srv.mode
        if mode == "http500":
            self._send(500, b'{"ok": false, "error": {"message": "boom"}}')
            return
        if mode == "reject":
            self._send(200, b'{"ok": false, "error": {"message": "not now"}}')
            return
        transitions = {
            "/api/player/pause": "paused",
            "/api/player/resume": "playing",
            "/api/player/stop": "stopped",
        }
        if self.path not in transitions:
            self._send(404, b'{"ok": false}')
            return
        with srv.lock:
            srv.player["state"] = transitions[self.path]
            payload = json.dumps({"ok": True, "player": dict(srv.player)}).encode("utf-8")
        self._send(200, payload)


@pytest.fixture()
def fake_api():
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _FakePlayerHandler)
    srv.daemon_threads = True
    srv.lock = threading.Lock()
    srv.gets = []
    srv.posts = []
    srv.mode = "ok"
    srv.player = {"state": "idle", "title": "", "positionMs": 0, "durationMs": 0}
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    try:
        yield SimpleNamespace(
            server=srv,
            base="http://127.0.0.1:%d/" % srv.server_address[1],
            port=srv.server_address[1],
        )
    finally:
        srv.shutdown()
        srv.server_close()
        thread.join(2.0)


# ---------------------------------------------------------------------------
# 常量与静态约束
# ---------------------------------------------------------------------------

def test_window_style_contract_is_native_noactivate_layered_popup():
    assert overlay.WS_POPUP == 0x80000000
    style = overlay.WINDOW_EX_STYLE
    assert style & overlay.WS_EX_TOPMOST
    assert style & overlay.WS_EX_TOOLWINDOW
    assert style & overlay.WS_EX_NOACTIVATE
    assert style & overlay.WS_EX_LAYERED
    assert not (style & overlay.WS_EX_TRANSPARENT)
    assert overlay.WINDOW_WIDTH == 460
    assert overlay.WINDOW_HEIGHT == 66
    assert overlay.POLL_INTERVAL_SECONDS == pytest.approx(0.18)
    assert 0.15 <= overlay.POLL_INTERVAL_SECONDS <= 0.2


def test_module_is_independent_of_controller_tk_and_third_party_gui():
    source = Path(overlay.__file__).read_text(encoding="utf-8")
    tree = ast.parse(source)
    modules = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.level == 0 and node.module:
                modules.add(node.module.split(".")[0])
    assert "sky_helper" not in modules  # 不直接导入 controller / server 或任何应用模块
    for forbidden in ("tkinter", "webview", "PyQt5", "PyQt6", "PySide2", "PySide6", "wx"):
        assert forbidden not in modules
    assert "requests" not in modules
    assert "api/player" in source


# ---------------------------------------------------------------------------
# URL 与时间格式化
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("http://127.0.0.1:8765", "http://127.0.0.1:8765/"),
        ("http://127.0.0.1:8765/", "http://127.0.0.1:8765/"),
        ("  http://127.0.0.1:8765  ", "http://127.0.0.1:8765/"),
        ("127.0.0.1:8765", "http://127.0.0.1:8765/"),
        ("localhost:9000/prefix", "http://localhost:9000/prefix/"),
        ("https://example.test/sky", "https://example.test/sky/"),
        ("https://example.test/sky/", "https://example.test/sky/"),
        ("HTTP://LocalHost:8765/Base", "http://LocalHost:8765/Base/"),
    ],
)
def test_normalize_base_url_adds_scheme_and_trailing_slash(raw, expected):
    assert overlay.normalize_base_url(raw) == expected


@pytest.mark.parametrize(
    "raw",
    [
        "",
        "   ",
        None,
        "ftp://127.0.0.1:8765",
        "file:///C:/temp",
        "http://",
        "http:///api",
        "http://127.0.0.1:8765/?x=1",
        "http://127.0.0.1:8765/#frag",
        "http://host/a b",
        "http://host:notaport",
    ],
)
def test_normalize_base_url_rejects_invalid_values(raw):
    with pytest.raises(ValueError):
        overlay.normalize_base_url(raw)


def test_endpoint_url_joins_without_double_or_missing_slash():
    for base in ("http://127.0.0.1:8765", "http://127.0.0.1:8765/"):
        assert overlay.endpoint_url(base, "/api/player") == "http://127.0.0.1:8765/api/player"
        assert overlay.endpoint_url(base, "api/player") == "http://127.0.0.1:8765/api/player"
        assert overlay.endpoint_url(base, "api/player/pause") == "http://127.0.0.1:8765/api/player/pause"
        assert overlay.endpoint_url(base, "") == "http://127.0.0.1:8765/"
    assert overlay.endpoint_url("http://host:1/sub", "/api/player") == "http://host:1/sub/api/player"
    with pytest.raises(ValueError):
        overlay.endpoint_url("ftp://bad", "/api/player")
    with pytest.raises(ValueError):
        overlay.endpoint_url("http://host:1", "http://evil.test/api/player")


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (0, "00:00"),
        (999, "00:00"),
        (1000, "00:01"),
        (1999.9, "00:01"),
        (59000, "00:59"),
        (60000, "01:00"),
        (61000, "01:01"),
        (3599000, "59:59"),
        (3600000, "60:00"),
        (7500000, "125:00"),
        ("61000", "01:01"),
        (-1, "00:00"),
        (-999999, "00:00"),
        (float("nan"), "00:00"),
        (float("inf"), "00:00"),
        (float("-inf"), "00:00"),
        (True, "00:00"),
        (None, "00:00"),
        ("abc", "00:00"),
    ],
)
def test_format_time_mm_ss_handles_clamping_and_bad_values(value, expected):
    assert overlay.format_time(value) == expected


@pytest.mark.parametrize(
    ("position", "duration", "expected"),
    [
        (0, 0, 0.0),
        (500, 1000, 0.5),
        (250, 1000, 0.25),
        (1000, 1000, 1.0),
        (2000, 1000, 1.0),
        (-100, 1000, 0.0),
        (500, 0, 0.0),
        (500, -10, 0.0),
        (500, float("nan"), 0.0),
        (True, 1000, 0.0),
        (None, None, 0.0),
        ("abc", "def", 0.0),
    ],
)
def test_format_progress_clamps_to_zero_one(position, duration, expected):
    value = overlay.format_progress(position, duration)
    assert isinstance(value, float)
    assert value == pytest.approx(expected)


# ---------------------------------------------------------------------------
# 曲名截断 / JSON 解析 / 展示模型
# ---------------------------------------------------------------------------

def _columns(text: str) -> int:
    return sum(overlay._display_columns(ch) for ch in text)


def test_truncate_title_cleans_control_and_whitespace_characters():
    assert overlay.truncate_title("  晴天\n\t周杰伦\x00  ") == "晴天 周杰伦"
    assert overlay.truncate_title(None) == ""
    assert overlay.truncate_title("") == ""
    assert overlay.truncate_title("   \n\t ") == ""
    assert overlay.truncate_title("普通标题") == "普通标题"


def test_truncate_title_respects_display_width_for_cjk_and_latin():
    long_latin = "A" * 80
    out = overlay.truncate_title(long_latin, 12)
    assert out.endswith("…")
    assert _columns(out) <= 12
    assert len(out) < len(long_latin)

    # 中文全角字符按 2 列计：16 列最多留下 7 个汉字，再加省略号
    assert overlay.truncate_title("晴天" * 20, 16) == "晴天晴天晴天晴…"
    assert _columns(overlay.truncate_title("晴天" * 20, 16)) <= 16

    assert overlay.truncate_title("abcdef", 6) == "abcdef"  # 恰好不超限，不截断
    assert overlay.truncate_title("abcdef", 4).endswith("…")
    assert _columns(overlay.truncate_title("abcdef", 4)) <= 4
    assert overlay.truncate_title("任意长标题", 0) == ""
    assert overlay.truncate_title("任意长标题", -5) == ""
    assert overlay.truncate_title("任意长标题", 1) == "…"
    assert overlay.truncate_title("  a  b  ", 32) == "a b"


def test_parse_player_payload_extracts_contract_fields():
    payload = {
        "ok": True,
        "player": {"state": "playing", "title": "晴天", "positionMs": 1234, "durationMs": 200000, "eventIndex": 1, "message": "演奏中…"},
        "sky": {"detected": True},
        "notice": None,
    }
    snap = overlay.parse_player_payload(payload)
    assert snap == overlay.PlayerSnapshot(state="playing", title="晴天", position_ms=1234, duration_ms=200000)
    assert snap.is_active is True
    assert overlay.parse_player_payload({"ok": True, "player": {"state": " PAUSED ", "title": None, "positionMs": -5, "durationMs": "1500.9"}}) == overlay.PlayerSnapshot(state="paused", title="", position_ms=0, duration_ms=1500)
    assert overlay.parse_player_payload({"ok": True, "player": {"state": "playing", "title": 123, "positionMs": True, "durationMs": float("nan")}}) == overlay.PlayerSnapshot(state="playing", title="123", position_ms=0, duration_ms=0)
    assert overlay.parse_player_payload({"ok": True, "player": {"state": "stopped"}}).state == "stopped"


@pytest.mark.parametrize(
    "payload",
    [
        None,
        [],
        "ok",
        {},
        {"ok": False},
        {"ok": "true", "player": {}},
        {"ok": True},
        {"ok": True, "player": []},
        {"ok": True, "player": "bad"},
    ],
)
def test_parse_player_payload_rejects_bad_shapes(payload):
    with pytest.raises(ValueError):
        overlay.parse_player_payload(payload)


def test_parse_player_payload_surfaces_server_error_message():
    with pytest.raises(ValueError, match="boom"):
        overlay.parse_player_payload({"ok": False, "error": {"code": "X", "message": "boom"}})
    with pytest.raises(ValueError, match="PLAYER_DOWN"):
        overlay.parse_player_payload({"ok": False, "error": {"code": "PLAYER_DOWN"}})


@pytest.mark.parametrize(
    ("state", "active", "pause_command"),
    [
        ("playing", True, "pause"),
        (" PLAYING ", True, "pause"),
        ("paused", True, "resume"),
        ("Paused", True, "resume"),
        ("counting", False, None),
        ("idle", False, None),
        ("stopped", False, None),
        ("finished", False, None),
        ("error", False, None),
        ("", False, None),
        (None, False, None),
    ],
)
def test_active_state_and_pause_command_selection(state, active, pause_command):
    assert overlay.is_active_state(state) is active
    assert overlay.pause_command_for_state(state) == pause_command


def test_command_for_button_and_command_paths():
    assert overlay.command_for_button("pause", "playing") == "pause"
    assert overlay.command_for_button("pause", "paused") == "resume"
    for inactive in ("idle", "counting", "stopped", "finished", "error", "", None):
        assert overlay.command_for_button("pause", inactive) is None
    assert overlay.command_for_button("stop", "playing") == "stop"
    assert overlay.command_for_button("stop", "paused") == "stop"
    assert overlay.command_for_button("stop", "idle") == "stop"  # 服务端 stop 幂等，按钮只在可见时有意义
    assert overlay.command_for_button("close", "playing") == "hide"
    assert overlay.command_for_button("close", "idle") == "hide"
    assert overlay.command_for_button("unknown", "playing") is None
    assert overlay.command_for_button(None, "playing") is None

    assert overlay.command_path("pause") == "/api/player/pause"
    assert overlay.command_path("resume") == "/api/player/resume"
    assert overlay.command_path("stop") == "/api/player/stop"
    assert overlay.command_path("hide") is None
    assert overlay.command_path("unknown") is None
    assert overlay.command_path(None) is None


# ---------------------------------------------------------------------------
# 按钮命中区域
# ---------------------------------------------------------------------------

def test_layout_rects_are_inside_window_and_buttons_do_not_overlap():
    for name, rect in overlay.BUTTON_RECTS:
        left, top, right, bottom = rect
        assert 0 <= left < right <= overlay.WINDOW_WIDTH, name
        assert 0 <= top < bottom <= overlay.WINDOW_HEIGHT, name
    for index, (name_a, a) in enumerate(overlay.BUTTON_RECTS):
        for name_b, b in overlay.BUTTON_RECTS[index + 1:]:
            overlap = a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]
            assert not overlap, (name_a, name_b)
    # 进度条、标题、时间都在窗口内
    for rect in (overlay.TITLE_RECT, overlay.TIME_RECT, overlay.PROGRESS_RECT):
        assert 0 <= rect[0] < rect[2] <= overlay.WINDOW_WIDTH
        assert 0 <= rect[1] < rect[3] <= overlay.WINDOW_HEIGHT


@pytest.mark.parametrize("name,rect", [(n, r) for n, r in overlay.BUTTON_RECTS])
def test_hit_test_button_centers_edges_and_outside(name, rect):
    left, top, right, bottom = rect
    cx, cy = (left + right) // 2, (top + bottom) // 2
    assert overlay.hit_test(cx, cy) == name
    assert overlay.hit_test(left, top) == name           # 左/上边界包含
    assert overlay.hit_test(right - 1, bottom - 1) == name
    assert overlay.hit_test(right, cy) != name           # 右/下边界不包含
    assert overlay.hit_test(cx, bottom) != name
    assert overlay.hit_test(left - 1, cy) != name
    assert overlay.hit_test(cx, top - 1) != name


def test_hit_test_non_button_regions_are_drag_areas():
    # 标题、时间、进度条、按钮间隙和窗外都不得误判成按钮
    for point in [(100, 20), (100, 38), (100, 55), (24, 55), (437, 54), (330, 8), (330, 52), (355, 31), (360, 31), (412, 31), (416, 31), (300, 31), (450, 31), (-1, 0), (0, -1), (460, 33), (0, 66), (411, 33)]:
        assert overlay.hit_test(*point) is None, point
    assert overlay.hit_test(None, 20) is None
    assert overlay.hit_test("x", 20) is None
    assert overlay.hit_test(float("nan"), 20) is None
    assert overlay.hit_test(100, float("inf")) is None


def test_unpack_lparam_signed_coordinates():
    assert overlay._unpack_lparam((20 << 16) | 330) == (330, 20)
    assert overlay._unpack_lparam((35 << 16) | 130) == (130, 35)
    negative_x = 0xFFFB  # -5 as unsigned 16-bit
    assert overlay._unpack_lparam((10 << 16) | negative_x) == (-5, 10)
    negative_y = 0xFFF0  # -16
    assert overlay._unpack_lparam((negative_y << 16) | 7) == (7, -16)


# ---------------------------------------------------------------------------
# 展示模型 compute_view
# ---------------------------------------------------------------------------

def test_compute_view_playing_shows_title_time_progress_and_pause_action():
    snap = overlay.PlayerSnapshot(state="playing", title="  晴天  ", position_ms=65000, duration_ms=200000)
    view = overlay.compute_view(snap)
    assert view.visible is True
    assert view.state == "playing"
    assert view.status_text == "演奏中"
    assert view.title == "晴天"
    assert view.time_text == "01:05 / 03:20"
    assert view.progress == pytest.approx(0.325)
    assert view.pause_label == "暂停"
    assert view.pause_command == "pause"
    assert view.stop_enabled is True


def test_compute_view_paused_switches_button_to_resume():
    snap = overlay.PlayerSnapshot(state="paused", title="小星星", position_ms=1000, duration_ms=4000)
    view = overlay.compute_view(snap)
    assert view.visible is True
    assert view.state == "paused"
    assert view.status_text == "已暂停"
    assert view.time_text == "00:01 / 00:04"
    assert view.progress == pytest.approx(0.25)
    assert view.pause_label == "继续"
    assert view.pause_command == "resume"
    assert view.stop_enabled is True


@pytest.mark.parametrize(
    ("state", "label"),
    [("counting", "准备中"), ("idle", "就绪"), ("stopped", "已停止"), ("finished", "演奏结束"), ("error", "演奏出错"), ("weird", "就绪")],
)
def test_compute_view_hides_non_active_states(state, label):
    snap = overlay.PlayerSnapshot(state=state, title="晴天", position_ms=1500, duration_ms=5000)
    view = overlay.compute_view(snap)
    assert view.visible is False
    assert view.status_text == label
    assert view.pause_command is None
    assert view.pause_label == "暂停"
    assert view.stop_enabled is False


def test_compute_view_dismissed_hides_even_when_playing_or_paused():
    for state in ("playing", "paused"):
        snap = overlay.PlayerSnapshot(state=state, title="晴天", position_ms=1, duration_ms=10)
        assert overlay.compute_view(snap, dismissed=True).visible is False
        assert overlay.compute_view(snap, dismissed=False).visible is True


def test_compute_view_none_and_empty_long_titles():
    view = overlay.compute_view(None)
    assert view.visible is False
    assert view.status_text == "就绪"
    assert view.title == "Sky弹琴助手"
    assert view.time_text == "00:00 / 00:00"
    assert view.progress == 0.0

    unnamed = overlay.compute_view(overlay.PlayerSnapshot(state="playing", title="  \n ", position_ms=0, duration_ms=1000))
    assert unnamed.title == "未命名曲目"

    long_view = overlay.compute_view(overlay.PlayerSnapshot(state="playing", title="很长的曲名" * 20, position_ms=0, duration_ms=1000))
    assert long_view.title.endswith("…")
    assert _columns(long_view.title) <= overlay.TITLE_MAX_COLUMNS
    assert len(long_view.title) < 100


def test_compute_view_clamps_position_and_handles_unknown_duration():
    over = overlay.compute_view(overlay.PlayerSnapshot(state="playing", title="x", position_ms=99000, duration_ms=10000))
    assert over.time_text == "00:10 / 00:10"
    assert over.progress == pytest.approx(1.0)
    unknown = overlay.compute_view(overlay.PlayerSnapshot(state="paused", title="x", position_ms=5000, duration_ms=0))
    assert unknown.time_text == "00:00 / 00:00"
    assert unknown.progress == 0.0
    assert unknown.visible is True
    assert unknown.pause_command == "resume"
    negative = overlay.compute_view(overlay.PlayerSnapshot(state="playing", title="x", position_ms=-500, duration_ms=10000))
    assert negative.time_text == "00:00 / 00:10"
    assert negative.progress == 0.0


def test_clamp_bar_position_keeps_bar_inside_monitor_bounds():
    assert overlay.clamp_bar_position(100, 100, 0, 0, 1920, 1080) == (100, 100)
    assert overlay.clamp_bar_position(5000, 5000, 0, 0, 1920, 1080) == (1920 - overlay.WINDOW_WIDTH, 1080 - overlay.WINDOW_HEIGHT)
    assert overlay.clamp_bar_position(-50, -80, 0, 0, 1920, 1080) == (0, 0)
    assert overlay.clamp_bar_position(-2500, 4000, -1920, 0, 3840, 1080) == (-1920, 1080 - overlay.WINDOW_HEIGHT)
    # 屏幕比悬浮条还小时固定到左上边界，不返回倒置坐标
    assert overlay.clamp_bar_position(50, 50, 0, 0, 300, 40) == (0, 0)


# ---------------------------------------------------------------------------
# 独立 HTTP 客户端（真实 loopback 假服务，不涉及任何窗口）
# ---------------------------------------------------------------------------

def test_fetch_player_json_gets_player_endpoint_and_returns_payload(fake_api):
    srv = fake_api.server
    srv.player.update(state="playing", title="晴天", positionMs=2500, durationMs=10000)
    for base in (fake_api.base, fake_api.base.rstrip("/")):
        payload = overlay.fetch_player_json(base, timeout=2.0)
        assert payload["ok"] is True
        snap = overlay.parse_player_payload(payload)
        assert snap == overlay.PlayerSnapshot(state="playing", title="晴天", position_ms=2500, duration_ms=10000)
    with srv.lock:
        assert srv.gets == ["/api/player", "/api/player"]
        assert srv.posts == []


def test_fetch_player_json_reports_http_and_json_errors(fake_api):
    # 带路径前缀的 base 仍会拼出 {base}api/player；假服务按前缀模拟 500 与坏 JSON
    with pytest.raises(RuntimeError, match="HTTP 500"):
        overlay.fetch_player_json(fake_api.base + "api/error", timeout=2.0)
    with pytest.raises(ValueError, match="JSON"):
        overlay.fetch_player_json(fake_api.base + "api/badjson", timeout=2.0)


def test_post_player_command_sends_pause_resume_stop_to_exact_paths(fake_api):
    srv = fake_api.server
    srv.player.update(state="playing", title="晴天", positionMs=1000, durationMs=10000)
    assert overlay.post_player_command(fake_api.base, "pause", timeout=2.0) is True
    with srv.lock:
        assert srv.player["state"] == "paused"
    assert overlay.post_player_command(fake_api.base.rstrip("/"), "resume", timeout=2.0) is True
    with srv.lock:
        assert srv.player["state"] == "playing"
    assert overlay.post_player_command(fake_api.base, "stop", timeout=2.0) is True
    with srv.lock:
        assert srv.player["state"] == "stopped"
        assert [p[0] for p in srv.posts] == ["/api/player/pause", "/api/player/resume", "/api/player/stop"]
        for path, body, content_type in srv.posts:
            assert body == b"{}"
            assert content_type.startswith("application/json")
        assert srv.gets == []  # 客户端命令函数只发 POST
    assert overlay.fetch_player_json(fake_api.base, timeout=2.0)["player"]["state"] == "stopped"


def test_post_player_command_ignores_local_or_unknown_commands_without_network(fake_api):
    srv = fake_api.server
    assert overlay.post_player_command(fake_api.base, "hide", timeout=2.0) is False
    assert overlay.post_player_command(fake_api.base, "unknown", timeout=2.0) is False
    assert overlay.post_player_command(fake_api.base, "", timeout=2.0) is False
    with srv.lock:
        assert srv.posts == []


def test_post_player_command_raises_on_http_error_rejection_and_network_failure(fake_api):
    srv = fake_api.server
    srv.mode = "http500"
    with pytest.raises(RuntimeError, match="HTTP 500"):
        overlay.post_player_command(fake_api.base, "stop", timeout=2.0)
    srv.mode = "reject"
    with pytest.raises(RuntimeError, match="not now"):
        overlay.post_player_command(fake_api.base, "pause", timeout=2.0)
    srv.mode = "ok"
    with pytest.raises(RuntimeError):
        overlay.fetch_player_json("http://127.0.0.1:1/", timeout=0.3)
    with pytest.raises(RuntimeError):
        overlay.post_player_command("http://127.0.0.1:1/", "stop", timeout=0.3)


# ---------------------------------------------------------------------------
# OverlayBar 构造/失败/按钮入队（不启动窗口线程）
# ---------------------------------------------------------------------------

def test_overlay_constructor_is_lazy_and_normalizes_config():
    bar = overlay.OverlayBar("127.0.0.1:8765")
    assert bar.base_url == "http://127.0.0.1:8765/"
    assert bar.is_running is False
    assert bar.hwnd is None
    assert bar.snapshot is None
    assert bar.view is None
    assert bar.last_error is None
    assert bar.last_poll_error is None
    assert bar.last_command_error is None
    assert bar.poll_interval == pytest.approx(overlay.POLL_INTERVAL_SECONDS)
    assert bar.stop() is True  # 从未启动时 stop 幂等且不抛异常
    assert bar.stop() is True


def test_overlay_start_rejects_invalid_base_url_without_spawning_thread():
    bar = overlay.OverlayBar("ftp://127.0.0.1:8765")
    assert bar.start() is False
    assert bar.last_error and "base_url" in bar.last_error
    assert bar.is_running is False
    assert bar.hwnd is None
    assert bar.stop() is True
    assert bar.stop() is True
    assert bar.start() is False
    assert bar.last_error and "base_url" in bar.last_error


def test_overlay_start_returns_false_when_win32_unavailable(monkeypatch):
    monkeypatch.setattr(overlay, "_WINDOWS_AVAILABLE", False)
    monkeypatch.setattr(overlay, "_WIN32_IMPORT_ERROR", "模拟 Win32 不可用")
    bar = overlay.OverlayBar("http://127.0.0.1:9")
    assert bar.start() is False
    assert bar.last_error == "模拟 Win32 不可用"
    assert bar.is_running is False
    assert bar.hwnd is None
    assert bar.stop() is True
    assert bar.stop() is True


def test_activate_button_selects_command_from_latest_snapshot_without_window():
    bar = overlay.OverlayBar("http://127.0.0.1:9")
    bar._snapshot = overlay.PlayerSnapshot(state="playing", title="晴天", position_ms=1000, duration_ms=10000)
    bar._activate_button("pause")
    assert bar._cmd_queue.get_nowait() == "pause"
    assert bar.last_command == "pause"
    assert bar.last_command_error is None

    bar._snapshot = overlay.PlayerSnapshot(state="paused", title="晴天", position_ms=1000, duration_ms=10000)
    bar._activate_button("pause")
    assert bar._cmd_queue.get_nowait() == "resume"
    assert bar.last_command == "resume"

    bar._activate_button("stop")
    assert bar._cmd_queue.get_nowait() == "stop"
    assert bar.last_command == "stop"

    # 非活动状态点暂停：不产生命令
    bar._snapshot = overlay.PlayerSnapshot(state="stopped", title="晴天", position_ms=1000, duration_ms=10000)
    bar._activate_button("pause")
    with pytest.raises(queue.Empty):
        bar._cmd_queue.get_nowait()

    # × 只做本地隐藏，不入命令队列；仍是 playing/paused 时保持隐藏
    bar._snapshot = overlay.PlayerSnapshot(state="playing", title="晴天", position_ms=1000, duration_ms=10000)
    bar._view = overlay.compute_view(bar._snapshot)
    bar._activate_button("close")
    assert bar._dismissed is True
    assert bar.view is not None and bar.view.visible is False
    with pytest.raises(queue.Empty):
        bar._cmd_queue.get_nowait()
