# -*- coding: utf-8 -*-
"""player.py 状态机测试：用 RecordingKeyboard + 毫秒级小谱面验证真实时间轴行为。"""
from __future__ import annotations

import sys
import time
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(_ROOT / "src"))

from sky_helper.keys import RecordingKeyboard, SystemKeyboard  # noqa: E402
from sky_helper.player import PlayerEngine, PlayerError  # noqa: E402

STATUS_KEYS = {
    "state", "songId", "title", "positionMs", "durationMs",
    "eventIndex", "eventCount", "countdownMs", "message", "error",
}


def _song(events, duration_ms=None, song_id="t:test", title="测试曲"):
    normalized = [(int(t), list(keys)) for t, keys in events]
    if duration_ms is None:
        duration_ms = normalized[-1][0] - normalized[0][0] if len(normalized) > 1 else 0
    return {
        "id": song_id,
        "title": title,
        "events": normalized,
        "durationMs": duration_ms,
    }


def _wait_until(predicate, timeout=3.0, interval=0.001):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return bool(predicate())


def _actions(kb):
    return [(action, key) for _, action, key in kb.snapshot()]


def _down_keys(kb):
    return [key for _, action, key in kb.snapshot() if action == "down"]


def _time_of(kb, action, key, occurrence=0):
    found = 0
    for stamp, act, k in kb.snapshot():
        if act == action and k == key:
            if found == occurrence:
                return stamp
            found += 1
    raise AssertionError(f"没有找到第 {occurrence + 1} 次 {action} {key}：{kb.snapshot()}")


# --------------------------------------------------------------------------- 测试后端
class PressFailKeyboard(RecordingKeyboard):
    """按到 bad_key 时抛异常；其余按键正常记录。"""

    def __init__(self, bad_key):
        super().__init__()
        self.bad_key = bad_key

    def press(self, key):
        if key == self.bad_key:
            raise RuntimeError(f"模拟按键异常：{key}")
        super().press(key)


class ReleaseFailOnceKeyboard(RecordingKeyboard):
    """第一次释放 bad_key 时抛异常，重试则成功。"""

    def __init__(self, bad_key):
        super().__init__()
        self.bad_key = bad_key
        self.failed_once = False

    def release(self, key):
        if key == self.bad_key and not self.failed_once:
            self.failed_once = True
            raise RuntimeError(f"模拟释放异常：{key}")
        super().release(key)


# --------------------------------------------------------------------------- 初始状态与对象契约
def test_initial_idle_status_exact_and_noop_controls():
    kb = RecordingKeyboard()
    engine = PlayerEngine(key_backend=kb, countdown_s=0)
    assert engine.status() == {
        "state": "idle",
        "songId": None,
        "title": "",
        "positionMs": 0,
        "durationMs": 0,
        "eventIndex": 0,
        "eventCount": 0,
        "countdownMs": 0,
        "message": "",
        "error": None,
    }
    assert engine.wait_done() is True
    assert engine.pause() is False
    assert engine.resume() is False
    assert engine.stop() is False
    assert engine.status()["state"] == "idle"
    assert kb.snapshot() == [] and kb.pressed == set()


def test_default_backend_is_system_keyboard():
    engine = PlayerEngine()
    assert isinstance(engine.key_backend, SystemKeyboard)


def test_keys_backend_and_recording_keyboard():
    kb = RecordingKeyboard()
    before = time.monotonic()
    kb.press("Y")
    kb.press(";")
    assert kb.pressed == {"Y", ";"}
    kb.release("Y")
    assert kb.pressed == {";"}
    kb.release("Y")  # 释放未按下的键也不抛
    assert kb.pressed == {";"}
    kb.release(";")
    assert kb.pressed == set()
    snapshot = kb.snapshot()
    assert [(a, k) for _, a, k in snapshot] == [
        ("down", "Y"), ("down", ";"), ("up", "Y"), ("up", "Y"), ("up", ";"),
    ]
    assert all(before <= t <= time.monotonic() for t, _, _ in snapshot)
    # SystemKeyboard 在没有任何第三方库/后端异常时也不应抛异常
    system = SystemKeyboard()
    system.press("\x00-not-a-key")
    system.release("\x00-not-a-key")


# --------------------------------------------------------------------------- 正常演奏
def test_normal_play_presses_all_keys_holds_then_releases_in_order():
    kb = RecordingKeyboard()
    engine = PlayerEngine(key_backend=kb, hold_ms=45, countdown_s=0)
    song = _song([(0, ["Y", "U"]), (70, ["H"]), (150, ["J", "K", "L"])], song_id="t:normal", title="小星星")
    started = time.monotonic()
    assert engine.play(song) is None
    assert engine.wait_done(3.0) is True
    ended = time.monotonic()

    assert _actions(kb) == [
        ("down", "Y"), ("down", "U"), ("up", "Y"), ("up", "U"),
        ("down", "H"), ("up", "H"),
        ("down", "J"), ("down", "K"), ("down", "L"),
        ("up", "J"), ("up", "K"), ("up", "L"),
    ]
    assert kb.pressed == set()
    status = engine.status()
    assert set(status) == STATUS_KEYS
    assert status == {
        "state": "finished",
        "songId": "t:normal",
        "title": "小星星",
        "positionMs": 150,
        "durationMs": 150,
        "eventIndex": 3,
        "eventCount": 3,
        "countdownMs": 0,
        "message": "演奏结束！",
        "error": None,
    }

    # 事件在目标时刻（相对首个事件）按下：0ms / 70ms / 150ms
    d_y = _time_of(kb, "down", "Y")
    d_h = _time_of(kb, "down", "H")
    d_j = _time_of(kb, "down", "J")
    assert d_h - d_y >= 0.055
    assert d_j - d_y >= 0.132
    assert d_h - d_y < 0.25 and d_j - d_y < 0.4
    # 保持 45ms 后释放
    for key in ("Y", "U", "H", "J", "K", "L"):
        hold = _time_of(kb, "up", key) - _time_of(kb, "down", key)
        assert 0.030 <= hold <= 0.3, f"{key} 保持时长异常：{hold}"
    # 最后一组释放后即可结束；总耗时约为 150 + 45 = 195ms
    assert ended - started >= 0.17
    assert ended - started < 1.5


def test_hold_duration_follows_min_formula_and_last_group_uses_hold_ms():
    kb = RecordingKeyboard()
    engine = PlayerEngine(key_backend=kb, hold_ms=45, countdown_s=0)
    # gap0 = 30ms → min(45, max(8, 24)) = 24ms；gap1 = 110ms → 45ms；最后一组 = hold_ms = 45ms
    song = _song([(0, ["Y"]), (30, ["U"]), (140, ["I", ";"])])
    engine.play(song)
    assert engine.wait_done(2.0) is True
    assert engine.status()["state"] == "finished"
    assert kb.pressed == set()
    hold_y = _time_of(kb, "up", "Y") - _time_of(kb, "down", "Y")
    hold_u = _time_of(kb, "up", "U") - _time_of(kb, "down", "U")
    hold_last = _time_of(kb, "up", ";") - _time_of(kb, "down", ";")
    assert 0.016 <= hold_y <= 0.085, f"应约为 24ms，实际 {hold_y}"
    assert 0.030 <= hold_u <= 0.25, f"应约为 45ms，实际 {hold_u}"
    assert 0.030 <= hold_last <= 0.25, f"最后一组应为 hold_ms=45ms，实际 {hold_last}"
    assert _time_of(kb, "down", "U") - _time_of(kb, "down", "Y") >= 0.020


def test_small_gap_uses_8ms_floor_and_custom_hold_ms_is_respected():
    kb = RecordingKeyboard()
    engine = PlayerEngine(key_backend=kb, hold_ms=45, countdown_s=0)
    # gap = 4ms → min(45, max(8, 3.2)) = 8ms（下限 8ms 会越过下一事件目标时刻）
    engine.play(_song([(0, ["Y"]), (4, ["U"])]))
    assert engine.wait_done(2.0) is True
    hold_y = _time_of(kb, "up", "Y") - _time_of(kb, "down", "Y")
    assert 0.004 <= hold_y <= 0.08, f"应约为 8ms，实际 {hold_y}"
    assert _time_of(kb, "down", "U") >= _time_of(kb, "up", "Y")
    assert _time_of(kb, "up", "U") - _time_of(kb, "down", "U") >= 0.030  # 最后一组 45ms
    assert engine.status()["state"] == "finished"

    # 自定义 hold_ms=20：中间组 gap 大时取 min(20, max(8, 0.8*gap)) = 20ms
    kb2 = RecordingKeyboard()
    engine2 = PlayerEngine(key_backend=kb2, hold_ms=20, countdown_s=0)
    engine2.play(_song([(0, ["Y"]), (150, ["U"])]))
    assert engine2.wait_done(2.0) is True
    hold = _time_of(kb2, "up", "Y") - _time_of(kb2, "down", "Y")
    assert 0.012 <= hold <= 0.12, f"应约为 20ms，实际 {hold}"
    assert _time_of(kb2, "up", "U") - _time_of(kb2, "down", "U") <= 0.2


def test_events_are_relative_to_first_event_time_and_single_event_is_valid():
    kb = RecordingKeyboard()
    engine = PlayerEngine(key_backend=kb, hold_ms=30, countdown_s=0)
    # 原始时间轴从 500ms 开始：首个事件应立即触发，持续时间 100ms
    song = _song([(500, ["Y"]), (600, ["U"])], duration_ms=100)
    started = time.monotonic()
    engine.play(song)
    assert _wait_until(lambda: len(kb.snapshot()) >= 1, 1.0)
    first_down = _time_of(kb, "down", "Y")
    assert first_down - started < 0.15
    assert engine.wait_done(2.0) is True
    assert _time_of(kb, "down", "U") - first_down >= 0.08
    status = engine.status()
    assert status["state"] == "finished"
    assert status["durationMs"] == 100 and status["positionMs"] == 100
    assert status["eventIndex"] == 2 and status["eventCount"] == 2

    # 只有单个事件 / 空事件列表也不应卡死
    kb2 = RecordingKeyboard()
    engine2 = PlayerEngine(key_backend=kb2, hold_ms=12, countdown_s=0)
    engine2.play(_song([(400, [";"]), (420, ["/"])]))
    assert engine2.wait_done(2.0) is True
    assert _actions(kb2) == [("down", ";"), ("up", ";"), ("down", "/"), ("up", "/")]
    assert engine2.status()["durationMs"] == 20 and engine2.status()["positionMs"] == 20

    kb3 = RecordingKeyboard()
    engine3 = PlayerEngine(key_backend=kb3, countdown_s=0)
    engine3.play({"id": "t:empty", "title": "空谱", "events": [], "durationMs": 0})
    assert engine3.wait_done(1.0) is True
    assert engine3.status()["state"] == "finished"
    assert kb3.snapshot() == []


# --------------------------------------------------------------------------- 倒计时
def test_countdown_state_blocks_keys_then_starts_playing():
    kb = RecordingKeyboard()
    engine = PlayerEngine(key_backend=kb, hold_ms=10, countdown_s=0.2)
    song = _song([(0, ["Y"]), (20, ["U"])], song_id="t:cd", title="倒计时曲")
    started = time.monotonic()
    engine.play(song)
    status = engine.status()
    assert set(status) == STATUS_KEYS
    assert status["state"] == "counting"
    assert status["message"] == "准备演奏…"
    assert status["songId"] == "t:cd" and status["title"] == "倒计时曲"
    assert status["eventCount"] == 2 and status["eventIndex"] == 0
    assert status["durationMs"] == 20 and status["positionMs"] == 0
    assert status["error"] is None
    assert 0 < status["countdownMs"] <= 200
    assert _actions(kb) == []

    time.sleep(0.05)
    mid = engine.status()
    assert mid["state"] == "counting"
    assert mid["eventIndex"] == 0 and mid["positionMs"] == 0
    assert 0 < mid["countdownMs"] < status["countdownMs"]
    assert _actions(kb) == []  # 倒计时期间绝不按键

    assert engine.wait_done(2.0) is True
    assert _actions(kb) == [("down", "Y"), ("up", "Y"), ("down", "U"), ("up", "U")]
    first_down = _time_of(kb, "down", "Y")
    assert first_down - started >= 0.18, "必须等倒计时结束才开始按键"
    done = engine.status()
    assert done["state"] == "finished"
    assert done["message"] == "演奏结束！"
    assert done["countdownMs"] == 0
    assert done["eventIndex"] == 2 and done["positionMs"] == 20


def test_stop_interrupts_countdown_quickly():
    kb = RecordingKeyboard()
    engine = PlayerEngine(key_backend=kb, hold_ms=10, countdown_s=5.0)
    song = _song([(0, ["Y"]), (100, ["U"])])
    engine.play(song)
    time.sleep(0.02)
    assert engine.status()["state"] == "counting"
    stop_called = time.monotonic()
    assert engine.stop() is True
    assert engine.status() == {
        "state": "stopped",
        "songId": "t:test",
        "title": "测试曲",
        "positionMs": 0,
        "durationMs": 100,
        "eventIndex": 0,
        "eventCount": 2,
        "countdownMs": 0,
        "message": "已停止",
        "error": None,
    }
    assert engine.wait_done(0.8) is True
    assert time.monotonic() - stop_called < 0.3
    time.sleep(0.03)
    assert kb.snapshot() == [] and kb.pressed == set()
    assert engine.pause() is False and engine.resume() is False and engine.stop() is False
    assert engine.status()["state"] == "stopped"


# --------------------------------------------------------------------------- 暂停 / 继续
def test_pause_during_hold_releases_keys_freezes_progress_and_resume_continues():
    kb = RecordingKeyboard()
    engine = PlayerEngine(key_backend=kb, hold_ms=120, countdown_s=0)
    song = _song([(0, ["Y", "U"]), (300, ["H"]), (500, ["J"])], song_id="t:pause", title="暂停曲")
    started = time.monotonic()
    engine.play(song)
    assert _wait_until(lambda: len(kb.pressed) > 0, 1.0), "首个和弦没有按下"

    paused_at = time.monotonic()
    assert engine.pause() is True
    paused_status = engine.status()
    assert set(paused_status) == STATUS_KEYS
    assert paused_status["state"] == "paused"
    assert paused_status["message"] == "已暂停"
    assert paused_status["error"] is None and paused_status["countdownMs"] == 0
    assert paused_status["songId"] == "t:pause" and paused_status["title"] == "暂停曲"
    assert paused_status["durationMs"] == 500 and paused_status["eventCount"] == 3
    assert paused_status["eventIndex"] == 1
    # pause() 返回时当前按下的键必须已经被释放
    assert kb.pressed == set()
    assert _down_keys(kb) == ["Y", "U"]
    assert _actions(kb) == [("down", "Y"), ("down", "U"), ("up", "Y"), ("up", "U")]
    p1 = paused_status["positionMs"]
    assert 0 <= p1 < 300

    # 暂停期间：进度冻结、不产生任何新的按下事件
    snapshot_at_pause = kb.snapshot()
    time.sleep(0.15)
    frozen = engine.status()
    assert frozen["state"] == "paused"
    assert frozen["positionMs"] == p1
    assert frozen["eventIndex"] == 1
    assert kb.snapshot() == snapshot_at_pause
    assert kb.pressed == set()
    assert engine.pause() is False  # 已暂停时再次 pause 不生效
    assert engine.status()["positionMs"] == p1

    resume_at = time.monotonic()
    assert engine.resume() is True
    resumed = engine.status()
    assert resumed["state"] == "playing"
    assert resumed["message"] == "演奏中…"
    assert resumed["error"] is None and resumed["countdownMs"] == 0
    assert resumed["positionMs"] >= p1
    assert resumed["positionMs"] <= p1 + 40
    assert engine.resume() is False  # 非暂停状态 resume 不生效

    # 暂停期间不应该重复按下 Y/U；H 在剩余时间后按下
    assert _wait_until(lambda: "H" in _down_keys(kb), 2.0)
    h_down = _time_of(kb, "down", "H")
    expected_remaining = max(0.0, (300 - p1) / 1000.0)
    assert h_down - resume_at >= max(0.05, expected_remaining - 0.09)
    assert h_down - resume_at <= expected_remaining + 0.3
    assert h_down > paused_at

    assert engine.wait_done(3.0) is True
    ended = time.monotonic()
    final = engine.status()
    assert final["state"] == "finished"
    assert final["message"] == "演奏结束！"
    assert final["positionMs"] == 500 and final["durationMs"] == 500
    assert final["eventIndex"] == 3 and final["eventCount"] == 3
    assert final["error"] is None and final["countdownMs"] == 0
    assert kb.pressed == set()
    assert _down_keys(kb) == ["Y", "U", "H", "J"]  # 没有重复按键
    assert _actions(kb) == [
        ("down", "Y"), ("down", "U"), ("up", "Y"), ("up", "U"),
        ("down", "H"), ("up", "H"), ("down", "J"), ("up", "J"),
    ]
    # 暂停的 150ms 不计入进度，但计入墙钟耗时（自然耗时 500+120=620ms）
    assert ended - started >= 0.70
    assert ended - started < 2.0


def test_pause_while_waiting_between_events_freezes_and_resumes():
    kb = RecordingKeyboard()
    engine = PlayerEngine(key_backend=kb, hold_ms=15, countdown_s=0)
    song = _song([(0, ["Y"]), (100, ["U"])], song_id="t:pause-wait", title="等待中暂停")
    started = time.monotonic()
    engine.play(song)
    assert _wait_until(lambda: _actions(kb) == [("down", "Y"), ("up", "Y")], 1.0)
    time.sleep(0.015)  # 此时处于两事件之间的等待期
    assert engine.pause() is True
    p1 = engine.status()["positionMs"]
    assert 0 <= p1 < 100
    snapshot = kb.snapshot()
    time.sleep(0.1)
    assert engine.status()["state"] == "paused"
    assert engine.status()["positionMs"] == p1
    assert kb.snapshot() == snapshot and kb.pressed == set()
    resume_at = time.monotonic()
    assert engine.resume() is True
    assert _wait_until(lambda: "U" in _down_keys(kb), 1.0)
    wait_after_resume = _time_of(kb, "down", "U") - resume_at
    assert wait_after_resume >= max(0.03, (100 - p1) / 1000.0 - 0.05)
    assert wait_after_resume <= (100 - p1) / 1000.0 + 0.25
    assert engine.wait_done(2.0) is True
    ended = time.monotonic()
    assert engine.status()["state"] == "finished"
    assert _down_keys(kb) == ["Y", "U"]
    assert kb.pressed == set()
    # 自然耗时 100+15=115ms，再加暂停约 100ms
    assert ended - started >= 0.18
    assert ended - started < 1.2


# --------------------------------------------------------------------------- 停止与重播 / 错误状态
def test_stop_during_playing_releases_held_keys_quickly_and_allows_immediate_replay():
    kb = RecordingKeyboard()
    engine = PlayerEngine(key_backend=kb, hold_ms=300, countdown_s=0)
    long_song = _song([(0, ["Y", "U"]), (120, ["H"]), (400, ["J"])], song_id="t:long", title="长曲")
    engine.play(long_song)
    assert _wait_until(lambda: len(kb.pressed) > 0, 1.0), "首个和弦没有按下"
    # gap=120ms → 保持 min(300, max(8, 96)) = 96ms，在保持期间停止
    stop_called = time.monotonic()
    assert engine.stop() is True
    stopped = engine.status()
    assert set(stopped) == STATUS_KEYS
    assert stopped["state"] == "stopped"
    assert stopped["message"] == "已停止"
    assert stopped["error"] is None and stopped["countdownMs"] == 0
    assert stopped["songId"] == "t:long" and stopped["title"] == "长曲"
    assert stopped["durationMs"] == 400 and stopped["eventCount"] == 3
    assert stopped["eventIndex"] == 1
    assert 0 <= stopped["positionMs"] < 120
    assert kb.pressed == set()  # stop() 返回时已释放
    assert _actions(kb)[:4] == [("down", "Y"), ("down", "U"), ("up", "Y"), ("up", "U")]
    assert _down_keys(kb) == ["Y", "U"]

    frozen = stopped["positionMs"]
    snapshot_after_stop = kb.snapshot()
    time.sleep(0.03)
    assert engine.status()["positionMs"] == frozen
    assert engine.status()["state"] == "stopped"
    assert kb.snapshot() == snapshot_after_stop  # 停止后不再产生任何按键事件
    assert engine.wait_done(0.8) is True
    assert time.monotonic() - stop_called < 0.35
    assert kb.pressed == set()
    assert _down_keys(kb) == ["Y", "U"]  # 原曲后续 H/J 永远不会再触发
    assert engine.stop() is False and engine.pause() is False and engine.resume() is False

    # stop 后立即再 play：新曲正常演奏完毕，且不被旧线程/旧事件干扰
    replay = _song([(0, ["H"]), (40, ["J"])], song_id="t:replay", title="停止后重播")
    engine.play(replay)
    assert engine.status()["state"] in ("playing", "finished")
    assert engine.wait_done(2.0) is True
    time.sleep(0.09)  # 超过旧曲第二个事件的 120ms 目标时刻，旧事件不能"复活"
    final = engine.status()
    assert final["state"] == "finished"
    assert final["songId"] == "t:replay" and final["title"] == "停止后重播"
    assert final["message"] == "演奏结束！"
    assert final["eventIndex"] == 2 and final["eventCount"] == 2
    assert final["positionMs"] == 40 and final["durationMs"] == 40
    assert kb.pressed == set()
    assert _down_keys(kb) == ["Y", "U", "H", "J"]
    assert _actions(kb)[4:] == [("down", "H"), ("up", "H"), ("down", "J"), ("up", "J")]



def test_play_rejected_while_counting_playing_or_paused():
    # counting 中
    kb = RecordingKeyboard()
    engine = PlayerEngine(key_backend=kb, hold_ms=10, countdown_s=0.4)
    song = _song([(0, ["Y"])])
    engine.play(song)
    assert engine.status()["state"] == "counting"
    with pytest.raises(PlayerError) as excinfo:
        engine.play(song)
    assert str(excinfo.value) == "正在演奏中"
    assert engine.status()["state"] == "counting"
    assert engine.stop() is True and engine.wait_done(0.8) is True
    assert kb.snapshot() == []

    # playing 中与 paused 中
    kb2 = RecordingKeyboard()
    engine2 = PlayerEngine(key_backend=kb2, hold_ms=15, countdown_s=0)
    engine2.play(_song([(0, ["Y"]), (400, ["U"])], song_id="t:a", title="甲"))
    assert _wait_until(lambda: "Y" in _down_keys(kb2), 1.0)
    assert engine2.status()["state"] == "playing"
    with pytest.raises(PlayerError, match="正在演奏中"):
        engine2.play(_song([(0, ["H"])], song_id="t:b", title="乙"))
    assert engine2.status()["songId"] == "t:a"  # 原演奏不受影响
    assert engine2.pause() is True
    with pytest.raises(PlayerError, match="正在演奏中"):
        engine2.play(_song([(0, ["H"])], song_id="t:b", title="乙"))
    assert engine2.status()["state"] == "paused" and engine2.status()["songId"] == "t:a"
    assert engine2.resume() is True
    assert engine2.stop() is True
    assert engine2.wait_done(1.0) is True
    assert kb2.pressed == set()
    assert kb2.snapshot()[0][1:] == ("down", "Y")  # 没有混入第二首歌的按键


def test_can_play_again_after_finished():
    kb = RecordingKeyboard()
    engine = PlayerEngine(key_backend=kb, hold_ms=10, countdown_s=0)
    first = _song([(0, ["Y"])], song_id="t:first", title="第一首")
    engine.play(first)
    assert engine.wait_done(2.0) is True
    assert engine.status()["state"] == "finished"
    second = _song([(0, ["H"]), (25, ["J"])], song_id="t:second", title="第二首")
    engine.play(second)
    assert engine.wait_done(2.0) is True
    status = engine.status()
    assert status["state"] == "finished"
    assert status["songId"] == "t:second" and status["title"] == "第二首"
    assert status["eventCount"] == 2 and status["eventIndex"] == 2
    assert status["durationMs"] == 25 and status["positionMs"] == 25
    assert _down_keys(kb) == ["Y", "H", "J"]
    assert kb.pressed == set()


def test_press_exception_releases_pressed_keys_enters_error_and_allows_replay():
    kb = PressFailKeyboard("H")
    engine = PlayerEngine(key_backend=kb, hold_ms=15, countdown_s=0)
    song = _song([(0, ["Y", "U"]), (60, ["H", "J"]), (120, ["K"])], song_id="t:err", title="异常曲")
    engine.play(song)
    assert engine.wait_done(2.0) is True
    status = engine.status()
    assert set(status) == STATUS_KEYS
    assert status["state"] == "error"
    assert status["error"] == "模拟按键异常：H"
    assert status["message"] == status["error"]
    assert status["songId"] == "t:err" and status["title"] == "异常曲"
    assert status["durationMs"] == 120 and status["eventCount"] == 3
    assert status["eventIndex"] == 1  # 只成功完成了第一组
    assert 0 <= status["positionMs"] <= 120 and status["countdownMs"] == 0
    # 第一组的 Y/U 已正常释放；异常后没有任何键仍被按住；J/K 从未被按下
    assert kb.pressed == set()
    assert _actions(kb) == [("down", "Y"), ("down", "U"), ("up", "Y"), ("up", "U")]
    assert engine.wait_done(0) is True

    # error 后可以重新 play，成功后状态回到 finished 且 error 清空
    retry = _song([(0, ["J"])], song_id="t:retry", title="重试成功")
    engine.play(retry)
    assert engine.wait_done(2.0) is True
    final = engine.status()
    assert final["state"] == "finished"
    assert final["error"] is None and final["message"] == "演奏结束！"
    assert final["songId"] == "t:retry" and final["title"] == "重试成功"
    assert final["positionMs"] == 0 and final["eventIndex"] == 1
    assert kb.pressed == set()
    assert _down_keys(kb) == ["Y", "U", "J"]


def test_release_exception_still_releases_others_retries_and_enters_error():
    kb = ReleaseFailOnceKeyboard("U")
    engine = PlayerEngine(key_backend=kb, hold_ms=15, countdown_s=0)
    song = _song([(0, ["Y", "U"]), (50, ["H"])], song_id="t:relerr", title="释放异常")
    engine.play(song)
    assert engine.wait_done(2.0) is True
    status = engine.status()
    assert status["state"] == "error"
    assert status["error"] == "模拟释放异常：U"
    assert status["message"] == status["error"]
    assert status["eventIndex"] == 1
    assert 0 <= status["positionMs"] <= 50
    assert kb.failed_once is True
    assert kb.pressed == set()  # 失败后已重试释放，最终没有按键残留
    assert _actions(kb) == [("down", "Y"), ("down", "U"), ("up", "Y"), ("up", "U")]
    assert "H" not in _down_keys(kb)
    assert engine.wait_done(0) is True


def test_invalid_song_is_rejected_without_entering_busy_state():
    kb = RecordingKeyboard()
    engine = PlayerEngine(key_backend=kb, countdown_s=0)
    for bad in (None, "not a dict", {"events": "bad"}, {"events": [(0, ["Y"])][:0] + ["bad"]}, {"events": [(0, [123])]}, {"events": [("x", ["Y"])]}):
        with pytest.raises(PlayerError) as excinfo:
            engine.play(bad)
        assert "曲谱数据无效" in str(excinfo.value)
        assert engine.status()["state"] == "idle"
    assert kb.snapshot() == []
    # 合法曲谱之后仍可正常 play
    engine.play(_song([(0, ["Y"])]))
    assert engine.wait_done(1.0) is True
    assert engine.status()["state"] == "finished"


def test_same_key_guard_drop_octave_off():
    from sky_helper.player import PlayerEngine
    pe = PlayerEngine(key_backend=object(), hold_ms=5)
    raw = [(0.0, ("Y",)), (250.0, ("Y",)), (500.0, ("Y", "U")), (750.0, ("Y",)), (1000.0, ("U",))]
    pe.same_key_mode = "drop"; pe.same_key_guard_ms = 300.0
    assert pe._apply_same_key_guard(raw) == [(0.0, ("Y",)), (500.0, ("Y", "U")), (1000.0, ("U",))]
    # 300ms 整允许（实测 300ms 7/7）
    pe.same_key_mode = "off"
    assert pe._apply_same_key_guard(raw) == raw
    pe.same_key_mode = "octave"
    out = pe._apply_same_key_guard([(0.0,("Y",)),(250.0,("Y",)),(500.0,("Y",)),(750.0,("Y",))])
    assert out == [(0.0, ("Y",)), (250.0, ("K",)), (500.0, ("Y",)), (750.0, ("K",))]
    # 八度替代键自身还在冷却时丢弃，且不覆盖原键
    out2 = pe._apply_same_key_guard([(0.0,("Y",)),(100.0,("K",)),(250.0,("Y",))])
    assert out2 == [(0.0, ("Y",)), (100.0, ("K",))]


def test_seek_start_offset_and_paused_restart():
    import time
    from sky_helper.player import PlayerEngine
    from sky_helper.keys import RecordingKeyboard
    rec = RecordingKeyboard()
    pe = PlayerEngine(key_backend=rec, countdown_s=0.0, hold_ms=10)
    song = {"id": "seek", "title": "seek", "events": [(0, ["Y"]), (700, ["U"]), (1400, ["I"]), (2100, ["O"])], "durationMs": 3000}
    try:
        pe.play(song, start_ms=0)
        time.sleep(0.12)
        assert pe.pause() is True
        assert pe.seek(500) is True
        assert pe.status()["state"] == "paused" and pe.status()["positionMs"] == 500
        time.sleep(0.1)
        assert pe.status()["positionMs"] == 500
        rec.events.clear()
        assert pe.resume() is True
        time.sleep(0.38)
        assert pe.status()["state"] == "playing"
        assert any(a == "down" and k == "U" for _, a, k in rec.events)
        assert pe.seek(1450) is True
        time.sleep(0.1)
        assert pe.status()["eventIndex"] >= 3
        assert pe.seek(99999) is True
        assert pe.status()["state"] == "finished"
    finally:
        pe.stop(); pe.wait_done(2)


def test_seek_rejects_nonfinite_and_inactive():
    from sky_helper.player import PlayerEngine
    from sky_helper.keys import RecordingKeyboard
    pe = PlayerEngine(key_backend=RecordingKeyboard(), countdown_s=0.0)
    assert pe.seek(100) is False
    pe.play({"id": "s", "title": "s", "events": [(0, ["Y"]), (500, ["U"])], "durationMs": 900})
    try:
        assert pe.seek(float("nan")) is False
        assert pe.seek(float("inf")) is False
    finally:
        pe.stop(); pe.wait_done(2)
