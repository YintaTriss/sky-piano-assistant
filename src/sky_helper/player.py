# -*- coding: utf-8 -*-
"""自动弹琴引擎：基于 time.monotonic() 的绝对时间轴状态机。

状态流转：
    idle ──play──▶ counting（可 stop）──倒计时结束──▶ playing
    playing ──pause──▶ paused ──resume──▶ playing
    counting / playing / paused ──stop──▶ stopped
    playing（全部事件完成）──▶ finished
    任意运行期异常 ──▶ error（先释放已按下的键）

排程使用 单调时钟原点 + 累计暂停时长，不依赖相对 sleep 累加；
暂停时已按下的键会被立即释放且时间轴冻结，恢复后按剩余时间继续。
"""
from __future__ import annotations

import math
import threading
import time
from typing import Any

from .keys import SystemKeyboard

MSG_COUNTING = "准备演奏…"
MSG_PLAYING = "演奏中…"
MSG_PAUSED = "已暂停"
MSG_STOPPED = "已停止"
MSG_FINISHED = "演奏结束！"

_IDLE_STATES = ("idle", "finished", "stopped", "error")


class PlayerError(Exception):
    """演奏器对外抛出的业务错误（如正在演奏中再次 play、曲谱数据无效）。"""


class PlayerEngine:
    """非阻塞自动弹琴引擎；所有公开方法线程安全。"""

    def __init__(
        self,
        key_backend: Any | None = None,
        hold_ms: float = 45,
        countdown_s: float = 3.0,
    ) -> None:
        self._cond = threading.Condition(threading.RLock())
        self.key_backend = key_backend if key_backend is not None else SystemKeyboard()
        self.hold_ms: float = max(0.0, float(hold_ms))
        # 相邻音间隔对保持时间的上限比例：默认 0.8（留 20% 间隔确保抬起/下一次按下分离）；
        # 后台模式可提高到 0.95，让短间隔音符也能尽量保持更久，避免失焦低帧率漏采。
        self.hold_cap_ratio: float = 0.8
        # 同键快连保护：游戏对同一琴键约 300ms 内难以再次触发。
        # off=原谱原样；drop=丢弃/合并过快同键（默认由控制器启用）；octave=用相邻八度键补节奏。
        self.same_key_mode: str = "off"
        self.same_key_guard_ms: float = 300.0
        self.countdown_s: float = max(0.0, float(countdown_s))

        self._generation: int = 0
        self._thread: threading.Thread | None = None
        self._state: str = "idle"
        self._song_id: Any = None
        self._title: str = ""
        self._events: list[tuple[float, tuple[str, ...]]] = []
        self._t0: float = 0.0
        self._event_count: int = 0
        self._event_index: int = 0
        self._start_index: int = 0
        self._paused_restart: bool = False
        self._duration_ms: int = 0
        # 时间轴原点（monotonic 秒，对应首个事件的预定时刻）。
        self._origin: float | None = None
        self._paused_total: float = 0.0
        self._paused_at: float | None = None
        self._countdown_end: float | None = None
        self._frozen_position_ms: int = 0
        self._message: str = ""
        self._error: str | None = None
        # 当前由本引擎按下且尚未释放的物理键（保持按下顺序）。
        self._pressed: list[str] = []

    # ------------------------------------------------------------------ 曲谱预处理
    _OCTAVE_PAIR = {"Y": "K", "U": "L", "I": ";", "O": "N", "P": "M", "H": ",", "J": ".", "K": "/",
                    "L": "Y", ";": "U", "N": "I", "M": "O", ",": "P", ".": "H", "/": "J"}

    def _apply_same_key_guard(self, events: list[tuple[float, tuple[str, ...]]]) -> list[tuple[float, tuple[str, ...]]]:
        """按物理琴键冷却过滤事件：同键重复间隔小于 guard_ms 时丢弃或换到相邻八度。

        游戏实测（同一 C4 连续重复）：<220ms 基本无法可靠重触发，250ms 约 5/7，>=300ms 稳定 7/7。
        这里只改变“要发送的按键事件”，不改写曲谱文件；其他不重复的键/和弦音照常保留。
        """
        mode = str(getattr(self, "same_key_mode", "off") or "off").lower()
        guard = float(getattr(self, "same_key_guard_ms", 300.0) or 0.0)
        if mode not in ("drop", "octave") or guard <= 0.0 or not events:
            return events
        last_kept: dict[str, float] = {}
        out: list[tuple[float, tuple[str, ...]]] = []
        for tm, keys in events:
            kept: list[str] = []
            for k in keys:
                prev = last_kept.get(k)
                too_fast = prev is not None and (float(tm) - prev) < guard
                if not too_fast:
                    if k not in kept:
                        kept.append(k)
                    continue
                if mode == "drop":
                    continue
                # octave 模式：换到相邻八度补节奏；若替代键也在冷却中/本和弦已用，则只能丢弃。
                alt = self._OCTAVE_PAIR.get(k)
                if not alt or alt in kept:
                    continue
                alt_prev = last_kept.get(alt)
                if alt_prev is not None and (float(tm) - alt_prev) < guard:
                    continue
                kept.append(alt)
            if kept:
                out.append((tm, tuple(kept)))
                for k in kept:
                    last_kept[k] = float(tm)
        return out

    @staticmethod
    def _prepare_song(song: Any) -> tuple[list[tuple[float, tuple[str, ...]]], int]:
        if not isinstance(song, dict):
            raise PlayerError("曲谱数据无效：歌曲信息应为字典")
        raw_events = song.get("events")
        if raw_events is None:
            raw_events = []
        if not isinstance(raw_events, (list, tuple)):
            raise PlayerError("曲谱数据无效：events 应为事件列表")
        events: list[tuple[float, tuple[str, ...]]] = []
        for idx, item in enumerate(raw_events):
            if not isinstance(item, (list, tuple)) or len(item) < 2:
                raise PlayerError(f"曲谱数据无效：第 {idx + 1} 个音符事件格式错误")
            raw_time, raw_keys = item[0], item[1]
            if (
                isinstance(raw_time, bool)
                or not isinstance(raw_time, (int, float))
                or not math.isfinite(float(raw_time))
            ):
                raise PlayerError(f"曲谱数据无效：第 {idx + 1} 个音符事件的时间不是有效数字")
            keys: list[str] = []
            if isinstance(raw_keys, str):
                if raw_keys:
                    keys.append(raw_keys)
            elif isinstance(raw_keys, (list, tuple)):
                for key in raw_keys:
                    if not isinstance(key, str):
                        raise PlayerError(f"曲谱数据无效：第 {idx + 1} 个音符事件包含非法按键")
                    if key:
                        keys.append(key)
            else:
                raise PlayerError(f"曲谱数据无效：第 {idx + 1} 个音符事件的按键列表格式错误")
            if not keys:
                continue
            events.append((float(raw_time), tuple(keys)))
        events.sort(key=lambda event: event[0])

        computed_duration = 0
        if len(events) >= 2:
            computed_duration = int(round(max(0.0, events[-1][0] - events[0][0])))
        raw_duration = song.get("durationMs")
        duration_ms = computed_duration
        if (
            not isinstance(raw_duration, bool)
            and isinstance(raw_duration, (int, float))
            and math.isfinite(float(raw_duration))
            and float(raw_duration) >= 0
        ):
            duration_ms = max(int(round(float(raw_duration))), computed_duration)
        return events, duration_ms

    # ------------------------------------------------------------------ 对外 API
    def set_key_backend(self, backend: Any) -> None:
        """在空闲状态下切换按键后端（前台 SystemKeyboard / 后台 PostMessageKeyboard）。

        演奏进行中（counting/playing/paused）禁止切换，避免半途换后端导致按键卡住。
        """
        with self._cond:
            if backend is self.key_backend:
                return
            if self._state not in _IDLE_STATES:
                raise PlayerError("正在演奏中，无法切换按键方式")
            self.key_backend = backend

    def play(self, song: dict[str, Any], start_ms: float = 0.0) -> None:
        """非阻塞开始演奏；start_ms>0 时从该毫秒位置开始（跳过更早的事件）。若正在 counting/playing/paused 抛 PlayerError。"""
        with self._cond:
            if self._state not in _IDLE_STATES:
                raise PlayerError("正在演奏中")
            events, duration_ms = self._prepare_song(song)
            events = self._apply_same_key_guard(events)
            self._generation += 1
            generation = self._generation
            song_title = song.get("title")
            self._song_id = song.get("id")
            self._title = song_title if isinstance(song_title, str) else ("" if song_title is None else str(song_title))
            self._events = events
            self._t0 = events[0][0] if events else 0.0
            self._event_count = len(events)
            self._duration_ms = duration_ms
            try:
                start_pos = float(start_ms)
            except Exception:
                start_pos = 0.0
            if not math.isfinite(start_pos):
                start_pos = 0.0
            start_pos = max(0.0, min(float(duration_ms), start_pos))
            self._start_index = len(events)
            for _i, (_tm, _ks) in enumerate(events):
                if (float(_tm) - float(self._t0)) >= start_pos - 0.5:
                    self._start_index = _i
                    break
            self._event_index = self._start_index
            self._origin = None
            self._paused_total = 0.0
            self._paused_at = None
            self._countdown_end = None
            self._paused_restart = False
            self._frozen_position_ms = float(start_pos)
            self._error = None
            self._pressed = []
            self._message = MSG_PLAYING
            now = time.monotonic()
            if self.countdown_s <= 0:
                # 0 秒倒计时：同步进入 playing，避免调用方看到一闪而过的 counting。
                self._state = "playing"
                self._origin = now - start_pos / 1000.0
            else:
                self._state = "counting"
                self._message = MSG_COUNTING
                self._countdown_end = now + self.countdown_s
            thread = threading.Thread(
                target=self._run, args=(generation,), name="SkyHelperPlayer", daemon=True
            )
            self._thread = thread
            try:
                thread.start()
            except Exception as exc:
                self._thread = None
                self._origin = None
                self._state = "error"
                self._error = f"无法启动演奏线程：{exc}"
                self._message = self._error

    def pause(self) -> bool:
        """仅 playing 时生效：释放当前按下的键并冻结排程。"""
        with self._cond:
            if self._state != "playing":
                return False
            now = time.monotonic()
            self._frozen_position_ms = self._compute_position_locked(now)
            self._paused_at = now
            self._state = "paused"
            self._message = MSG_PAUSED
            self._release_all_locked(raise_errors=False)
            self._pressed.clear()
            self._cond.notify_all()
            return True

    def resume(self) -> bool:
        """仅 paused 时生效：暂停时长不计入进度，继续排程。"""
        with self._cond:
            if self._state != "paused":
                return False
            now = time.monotonic()
            if getattr(self, "_paused_restart", False):
                # 暂停期间 seek 已取消旧排程线程；恢复时从新的冻结位置启动新线程。
                self._paused_restart = False
                self._state = "playing"
                self._message = MSG_PLAYING
                self._origin = now - float(self._frozen_position_ms) / 1000.0
                self._paused_total = 0.0
                self._paused_at = None
                gen = self._generation
                thread = threading.Thread(target=self._run, args=(gen,), name="SkyHelperPlayer", daemon=True)
                self._thread = thread
                self._cond.notify_all()
                thread.start()
                return True
            if self._paused_at is not None:
                self._paused_total += max(0.0, now - self._paused_at)
                self._paused_at = None
            self._state = "playing"
            self._message = MSG_PLAYING
            self._cond.notify_all()
            return True

    def stop(self) -> bool:
        """counting/playing/paused 时生效：立即停止并释放所有按键。"""
        with self._cond:
            state = self._state
            if state not in ("counting", "playing", "paused"):
                return False
            now = time.monotonic()
            if state == "playing":
                self._frozen_position_ms = self._compute_position_locked(now)
            elif state == "counting":
                self._frozen_position_ms = 0
            # paused 时冻结进度已在 pause() 时记录。
            self._state = "stopped"
            self._message = MSG_STOPPED
            self._error = None
            self._paused_at = None
            self._countdown_end = None
            self._paused_restart = False
            self._release_all_locked(raise_errors=False)
            self._pressed.clear()
            self._cond.notify_all()
            return True

    def seek(self, position_ms: float) -> bool:
        """在 counting/playing/paused 时跳到指定毫秒位置。playing 立即从新位置继续；paused 保持暂停并在恢复后从新位置继续。"""
        with self._cond:
            state = self._state
            if state not in ("counting", "playing", "paused"):
                return False
            try:
                pos = float(position_ms)
            except Exception:
                return False
            if not math.isfinite(pos):
                return False
            pos = max(0.0, min(float(self._duration_ms), pos))
            self._generation += 1
            gen = self._generation
            try:
                self._release_all_locked(raise_errors=False)
            except Exception:
                pass
            self._pressed.clear()
            self._paused_restart = False
            self._paused_total = 0.0
            self._paused_at = None
            self._countdown_end = None
            self._error = None
            self._frozen_position_ms = pos
            self._start_index = len(self._events)
            for i, (tm, _keys) in enumerate(self._events):
                if (float(tm) - float(self._t0)) >= pos - 0.5:
                    self._start_index = i
                    break
            self._event_index = self._start_index
            now = time.monotonic()
            if pos >= float(self._duration_ms):
                self._state = "finished"
                self._message = MSG_FINISHED
                self._origin = None
                self._frozen_position_ms = float(self._duration_ms)
                self._event_index = len(self._events)
                self._cond.notify_all()
                return True
            if state == "paused":
                self._state = "paused"
                self._message = MSG_PAUSED
                self._origin = None
                self._paused_restart = True
                self._cond.notify_all()
                return True
            self._state = "playing"
            self._message = MSG_PLAYING
            self._origin = now - pos / 1000.0
            thread = threading.Thread(target=self._run, args=(gen,), name="SkyHelperPlayer", daemon=True)
            self._thread = thread
            try:
                thread.start()
            except Exception as exc:
                self._state = "error"
                self._error = str(exc)
                self._thread = None
                return False
            self._cond.notify_all()
            return True

    def status(self) -> dict[str, Any]:
        """返回当前演奏状态快照（字段见接口契约）。"""
        with self._cond:
            state = self._state
            now = time.monotonic()
            countdown_ms = 0
            if state == "counting":
                if self._countdown_end is not None:
                    remaining = max(0.0, self._countdown_end - now)
                    countdown_ms = int(math.ceil(remaining * 1000.0))
                position_ms = self._clamp_position(self._frozen_position_ms)
            elif state == "playing":
                position_ms = self._compute_position_locked(now)
            elif state == "finished":
                position_ms = self._duration_ms
            elif state in ("paused", "stopped", "error"):
                position_ms = self._clamp_position(self._frozen_position_ms)
            else:
                position_ms = 0
            return {
                "state": state,
                "songId": self._song_id,
                "title": self._title,
                "positionMs": int(position_ms),
                "durationMs": int(self._duration_ms) if state != "idle" else 0,
                "eventIndex": int(self._event_index),
                "eventCount": int(self._event_count),
                "countdownMs": int(countdown_ms),
                "message": self._message,
                "error": self._error if state == "error" else None,
            }

    def wait_done(self, timeout: float | None = None) -> bool:
        """等待演奏线程结束；线程已结束时立刻返回 True，超时返回 False。"""
        with self._cond:
            thread = self._thread
        if thread is None:
            return True
        if thread is threading.current_thread():
            return False
        thread.join(timeout)
        return not thread.is_alive()

    # ------------------------------------------------------------------ 内部工具
    def _clamp_position(self, value_ms: float) -> int:
        if not math.isfinite(value_ms):
            value_ms = 0.0
        return int(max(0.0, min(float(self._duration_ms), value_ms)))

    def _compute_position_locked(self, now: float) -> int:
        if self._state == "paused":
            return self._clamp_position(self._frozen_position_ms)
        origin = self._origin
        if origin is None:
            return self._clamp_position(self._frozen_position_ms)
        elapsed_s = now - origin - self._paused_total
        return self._clamp_position(elapsed_s * 1000.0)

    def _release_all_locked(self, *, raise_errors: bool) -> None:
        """释放当前记录的全部已按键；单个键释放失败不妨碍释放其余键。"""
        first_error: Exception | None = None
        for key in list(self._pressed):
            try:
                self.key_backend.release(key)
            except Exception as exc:
                if first_error is None:
                    first_error = exc
                # 保留在 _pressed 中，异常路径可再尝试一次。
                continue
            try:
                self._pressed.remove(key)
            except ValueError:
                pass
        if raise_errors and first_error is not None:
            raise first_error

    def _handle_error(self, generation: int, exc: Exception) -> None:
        with self._cond:
            if self._generation != generation:
                return
            try:
                self._release_all_locked(raise_errors=False)
            except Exception:
                pass
            self._pressed.clear()
            now = time.monotonic()
            if self._origin is not None and self._state in ("playing", "paused"):
                position_ms = self._compute_position_locked(now)
            else:
                position_ms = self._frozen_position_ms
            message = str(exc) or exc.__class__.__name__
            self._frozen_position_ms = position_ms
            self._state = "error"
            self._error = message
            self._message = message
            self._paused_at = None
            self._countdown_end = None
            self._cond.notify_all()

    # ------------------------------------------------------------------ 演奏线程
    def _run(self, generation: int) -> None:
        try:
            with self._cond:
                if self._generation != generation:
                    return
                # ---- 倒计时阶段 ----
                if self._state == "counting":
                    while True:
                        end = self._countdown_end
                        now = time.monotonic()
                        if end is None or now >= end:
                            break
                        self._cond.wait(end - now)
                        if self._generation != generation or self._state != "counting":
                            break
                    if self._generation != generation or self._state != "counting":
                        return
                    now = time.monotonic()
                    start_pos = max(0.0, float(self._frozen_position_ms or 0.0))
                    self._state = "playing"
                    self._message = MSG_PLAYING
                    self._origin = now - start_pos / 1000.0
                    self._countdown_end = None
                    self._paused_total = 0.0
                    self._paused_at = None
                elif self._state != "playing":
                    # 例如 0 秒倒计时下在启动前就被 stop。
                    return

                # ---- 演奏阶段：按绝对时间轴逐个事件处理 ----
                t0 = self._t0
                total = self._event_count
                for index in range(int(getattr(self, "_start_index", 0)), total):
                    if self._generation != generation:
                        return
                    time_ms, keys = self._events[index]
                    offset_s = max(0.0, (time_ms - t0) / 1000.0)

                    # 1) 等到该事件的目标时刻；暂停期间时间轴冻结。
                    while True:
                        if self._generation != generation or self._state not in ("playing", "paused"):
                            return
                        if self._state == "paused":
                            self._cond.wait()
                            continue
                        origin = self._origin
                        if origin is None:
                            origin = time.monotonic()
                            self._origin = origin
                        due = origin + self._paused_total + offset_s
                        now = time.monotonic()
                        if now >= due:
                            break
                        self._cond.wait(due - now)

                    # 2) 在目标时刻按下整组键。先让后端做事件级同步激活（后台模式）。
                    begin_event = getattr(self.key_backend, "begin_event", None)
                    if callable(begin_event):
                        try:
                            begin_event()
                        except Exception:
                            pass
                    for key in keys:
                        self.key_backend.press(key)
                        self._pressed.append(key)
                    self._event_index = index + 1

                    # 3) 保持时长：min(hold_ms, max(8, gap_to_next*0.8))；最后一组用 hold_ms。
                    if index + 1 < total:
                        gap_ms = max(0.0, self._events[index + 1][0] - time_ms)
                        hold_ms = min(self.hold_ms, max(8.0, gap_ms * float(self.hold_cap_ratio)))
                    else:
                        hold_ms = self.hold_ms
                    hold_end = time.monotonic() + max(0.0, hold_ms) / 1000.0
                    while self._state == "playing" and self._generation == generation:
                        remaining = hold_end - time.monotonic()
                        if remaining <= 0:
                            break
                        self._cond.wait(remaining)
                    if self._generation != generation:
                        return
                    # 4) 释放本组键。若等待期间被 pause/stop 打断，控制线程已释放并清空，
                    #    这里对剩余已按键再释放一次（正常保持结束时真正执行释放）。
                    self._release_all_locked(raise_errors=True)
                    if self._state not in ("playing", "paused"):
                        return
                    if self._generation != generation:
                        return

                # ---- 收尾：若最后一组保持期间被暂停，等恢复后再标记结束 ----
                while True:
                    if self._generation != generation or self._state not in ("playing", "paused"):
                        return
                    if self._state == "playing":
                        break
                    self._cond.wait()
                self._state = "finished"
                self._message = MSG_FINISHED
                self._error = None
                self._event_index = total
                self._frozen_position_ms = self._duration_ms
                self._paused_at = None
                self._cond.notify_all()
        except Exception as exc:
            self._handle_error(generation, exc)
        finally:
            with self._cond:
                if self._thread is threading.current_thread():
                    self._thread = None
