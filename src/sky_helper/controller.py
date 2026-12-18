# -*- coding: utf-8 -*-
"""应用控制器：把曲库、转谱任务、播放引擎、热键、窗口检测、文件对话框串起来。

server.py 的 HTTP 路由只做参数转发，所有业务逻辑都在这里，便于直接单测。
"""
from __future__ import annotations

import copy
import os
import re
import subprocess
import threading
import time
import uuid
from pathlib import Path
from typing import Any, BinaryIO

from . import paths, winutil
from .hotkeys import HotkeyManager
from .jobs import JobError, TranscriptionJobs
from .library import Library
from .player import PlayerEngine, PlayerError

PLAY_MODES = ("once", "sequence", "shuffle", "repeat_one")
SKY_NOT_FOUND_MSG = "未检测到光遇游戏窗口，请先打开电脑端《光·遇》并进入游戏"

_KIND_FILETYPES: dict[str, list[tuple[str, str]]] = {
    "media": [("音频 / 视频文件", "*.mp3 *.wav *.m4a *.flac *.ogg *.aac *.wma *.mp4 *.mkv *.webm *.mov *.avi *.flv *.ts *.m4s"), ("所有文件", "*.*")],
    "midi": [("MIDI 文件", "*.mid *.midi"), ("所有文件", "*.*")],
    "sheet": [("光遇琴谱", "*.txt *.json"), ("所有文件", "*.*")],
    "any": [("所有文件", "*.*")],
}
_KIND_TITLES = {"media": "选择音频或视频文件", "midi": "选择 MIDI 文件", "sheet": "选择光遇琴谱", "any": "选择文件"}
_BAD_FILE_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


def _err(code: str, message: str) -> dict[str, Any]:
    return {"ok": False, "error": {"code": code, "message": message}}


def _safe_upload_name(name: str) -> str:
    base = os.path.basename(str(name or "").replace("\\", "/")).strip()
    base = _BAD_FILE_CHARS.sub("_", base)
    base = base.strip(" .")
    if not base:
        base = "upload.bin"
    if len(base) > 120:
        stem, ext = os.path.splitext(base)
        base = stem[: 120 - len(ext)] + ext
    return base


class AppController:
    def __init__(self, library: Any = None, jobs: Any = None, player: Any = None, hotkeys: Any = None, auto_hotkeys: bool = False, data_dir: str | os.PathLike | None = None):
        if data_dir is not None:
            os.environ["SKY_HELPER_USER_DIR"] = str(data_dir)
        self._lock = threading.RLock()
        self._play_lock = threading.Lock()
        self._hotkeys_lock = threading.Lock()
        self.selected_id: str | None = None
        self._notice: dict[str, Any] | None = None
        # 发布默认：后台演奏默认打开；同键保护默认关闭（好的原谱尽量原样弹，仅在漏音严重时再开启智能合并）。
        self._background_play: bool = True
        self._same_key_guard: str = "off"
        self._play_mode: str = "once"
        self._long_hold: bool = False
        self._precise_timing: bool = False
        self._focus_loss_pause: bool = False
        self._playback_speed: float = 1.0
        self._overlay_enabled: bool = False
        self._overlay_hook: Any = None
        try:
            _cfg = paths.load_config()
            self._background_play = bool(_cfg.get("backgroundPlay", True))
            _guard = str(_cfg.get("sameKeyGuard", "off") or "off").lower()
            self._same_key_guard = _guard if _guard in ("drop", "octave", "off") else "off"
            _pmode = str(_cfg.get("playMode", "once") or "once").strip().lower()
            self._play_mode = _pmode if _pmode in PLAY_MODES else "once"
            self._long_hold = bool(_cfg.get("longHold", False))
            self._precise_timing = bool(_cfg.get("preciseTiming", False))
            self._focus_loss_pause = bool(_cfg.get("focusLossPause", False))
            try:
                _speed = float(_cfg.get("playbackSpeed", 1.0))
                self._playback_speed = _speed if (_speed == _speed and 0.5 <= _speed <= 1.5) else 1.0
            except Exception:
                self._playback_speed = 1.0
            self._overlay_enabled = bool(_cfg.get("overlayEnabled", False))
        except Exception:
            self._background_play = True
            self._same_key_guard = "off"
            self._play_mode = "once"
            self._long_hold = False
            self._precise_timing = False
            self._focus_loss_pause = False
            self._playback_speed = 1.0
            self._overlay_enabled = False
        self.library = library or Library(str(paths.builtin_library_dir()), str(paths.user_library_dir()), str(paths.favorites_path()))
        self.player = player or PlayerEngine()
        self._foreground_backend = self.player.key_backend
        try:
            self._foreground_hold_ms = float(getattr(self.player, "hold_ms", 45.0))
        except Exception:
            self._foreground_hold_ms = 45.0
        try:
            self._foreground_hold_cap_ratio = float(getattr(self.player, "hold_cap_ratio", 0.8))
        except Exception:
            self._foreground_hold_cap_ratio = 0.8
        self.jobs = jobs or TranscriptionJobs(library=self.library)
        self.hotkeys = hotkeys or HotkeyManager()
        self._hotkeys_ok: bool | None = None
        self._hotkey_error: str | None = None
        self._guard_lock = threading.Lock()
        self._guard_stop: threading.Event | None = None
        if auto_hotkeys:
            self.register_hotkeys()

    # ------------------------------------------------------------------ 基础状态
    def _counts(self) -> dict[str, int]:
        try:
            c = self.library.counts()
        except Exception:
            c = {}
        return {"all": int(c.get("all", 0)), "mine": int(c.get("mine", 0)), "favorites": int(c.get("favorites", 0)), "skipped": int(c.get("skipped", 0))}

    def _gpu_probe_worker(self) -> None:
        try:
            from . import gpu as _gpu_mod
            info = dict(_gpu_mod.detect_gpu())
            try: info['external'] = _gpu_mod.external_runtime()
            except Exception: info['external'] = {'available': False, 'reason': '外部环境探测失败'}
        except Exception:
            info = None
        with self._lock:
            self._gpu_cache = info
            self._gpu_checking = False
            self._gpu_last_done = time.monotonic()

    def _gpu_status_fast(self) -> dict[str, Any] | None:
        """不阻塞 API：首次在后台线程探测 CUDA/外部环境，之后缓存并限频刷新。"""
        now = time.monotonic()
        with self._lock:
            cache = getattr(self, '_gpu_cache', None)
            checking = bool(getattr(self, '_gpu_checking', False))
            last_done = float(getattr(self, '_gpu_last_done', 0.0) or 0.0)
            should = (not checking) and (cache is None or (now - last_done) > 3.0)
            if should:
                self._gpu_checking = True
                self._gpu_last_started = now
            out = dict(cache) if isinstance(cache, dict) else None
        if should:
            threading.Thread(target=self._gpu_probe_worker, name='sky-gpu-probe', daemon=True).start()
        if out is None:
            return {'available': False, 'backend': 'cpu', 'checking': True, 'reason': '正在后台检测显卡/CUDA 环境…', 'external': {'available': False, 'checking': True, 'reason': '正在后台检测外部 CUDA 环境…'}}
        if getattr(self, '_gpu_checking', False):
            out['checking'] = True
            ext = dict(out.get('external') or {}); ext['checking'] = True; out['external'] = ext
        return out

    def bootstrap(self) -> dict[str, Any]:
        local_info: dict[str, Any] = {"available": False, "engine": "basic-pitch-onnx", "label": "本地 Basic Pitch（本机转谱）", "reason": "本地转谱组件不可用"}
        try:
            from . import local_transcribe as LT
            st = LT.local_engine_status()
            local_info = {"available": bool(st.get("available")), "engine": str(st.get("engine") or "basic-pitch-onnx"), "label": str(st.get("label") or "本地 Basic Pitch（本机转谱）"), "reason": str(st.get("reason") or "")}
        except Exception as exc:
            local_info["reason"] = str(exc)
        _gpu_info = self._gpu_status_fast()
        return {
            "ok": True,
            "app": {"name": paths.APP_NAME, "version": paths.VERSION},
            "hotkeys": {"start": "F5", "pause": "F6", "stop": "F7"},
            "library": self._counts(),
            "engine": {"cloudLimitMinutes": 15, "local": local_info, "gpu": _gpu_info},
            "gpuPackUrl": "https://github.com/YintaTriss/sky-piano-assistant/releases/tag/v1.0.0",
            "backgroundPlay": bool(self._background_play),
            "sameKeyGuard": str(self._same_key_guard),
            "sameKeyGuardMs": 300,
            "playMode": str(self._play_mode),
            "longHold": bool(self._long_hold),
            "preciseTiming": bool(self._precise_timing),
            "focusLossPause": bool(self._focus_loss_pause),
            "playbackSpeed": float(self._playback_speed),
            "overlayEnabled": bool(self._overlay_enabled),
        }

    def _sky_info(self) -> dict[str, Any]:
        try:
            info = winutil.get_sky_window_info()
            if isinstance(info, dict):
                return {"detected": bool(info.get("detected")), "title": str(info.get("title") or "")}
        except Exception:
            pass
        return {"detected": False, "title": ""}

    def _set_notice(self, text: str, level: str = "info") -> None:
        with self._lock:
            self._notice = {"text": str(text), "level": level, "at": int(time.time() * 1000)}

    def _get_notice(self) -> dict[str, Any] | None:
        with self._lock:
            return copy.deepcopy(self._notice)

    # ------------------------------------------------------------------ 曲库
    def library_list(self, scope: str = "all", q: str = "") -> dict[str, Any]:
        scope = scope if scope in ("all", "mine", "favorites") else "all"
        try:
            items = self.library.list(scope=scope, q=q or "")
        except Exception as exc:
            return _err("INTERNAL", "读取曲库失败：%s" % exc)
        counts = self._counts()
        return {"ok": True, "total": len(items), "counts": counts, "items": items}

    def update_library_meta(self, body: Any = None) -> dict[str, Any]:
        """修改曲库里的曲名/作者备注（本地覆盖，不改内置文件/音频）。"""
        body = body if isinstance(body, dict) else {}
        sid = body.get("id")
        if not isinstance(sid, str) or not sid:
            return _err("BAD_REQUEST", "缺少曲谱 id")
        try:
            item = self.library.set_meta(sid, body.get("title"), body.get("author"))
        except KeyError:
            return _err("NOT_FOUND", "这首曲谱已不在曲库中")
        except ValueError as exc:
            return _err("BAD_REQUEST", str(exc))
        except Exception as exc:
            return _err("INTERNAL", "保存曲目信息失败：%s" % exc)
        return {"ok": True, "item": item}

    def reorder_library(self, body: Any = None) -> dict[str, Any]:
        """保存当前视图的拖动顺序（scope=all/mine/favorites；ids 为完整列表顺序，未知 id 忽略）并返回新列表。"""
        body = body if isinstance(body, dict) else {}
        scope = str(body.get("scope") or "all").strip().lower()
        ids = body.get("ids")
        if scope not in ("all", "mine", "favorites"):
            return _err("BAD_REQUEST", "scope 只能是 all、mine 或 favorites")
        if not isinstance(ids, list):
            return _err("BAD_REQUEST", "ids 应为曲谱 id 数组")
        try:
            items = self.library.set_order(scope, ids)
        except ValueError as exc:
            return _err("BAD_REQUEST", str(exc))
        except Exception as exc:
            return _err("INTERNAL", "保存曲库顺序失败：%s" % exc)
        return {"ok": True, "scope": scope, "items": items, "counts": self._counts()}

    def favorite(self, body: Any) -> dict[str, Any]:
        if not isinstance(body, dict):
            return _err("BAD_REQUEST", "请求格式不正确")
        song_id = body.get("id")
        fav = bool(body.get("favorite"))
        if not isinstance(song_id, str) or not song_id:
            return _err("BAD_REQUEST", "缺少曲谱 id")
        try:
            val = bool(self.library.set_favorite(song_id, fav))
        except KeyError:
            return _err("NOT_FOUND", "这首曲谱不存在或已被移除")
        except Exception as exc:
            return _err("INTERNAL", "收藏失败：%s" % exc)
        return {"ok": True, "favorite": val, "counts": self._counts()}

    def select(self, body: Any) -> dict[str, Any]:
        if not isinstance(body, dict):
            return _err("BAD_REQUEST", "请求格式不正确")
        song_id = body.get("id")
        if song_id in (None, ""):
            self.selected_id = None
            return {"ok": True, "selectedId": None}
        if not isinstance(song_id, str):
            return _err("BAD_REQUEST", "曲谱 id 格式不正确")
        try:
            self.library.get(song_id)
        except Exception:
            return _err("NOT_FOUND", "这首曲谱不存在或已被移除")
        self.selected_id = song_id
        return {"ok": True, "selectedId": song_id}

    # ------------------------------------------------------------------ 转谱任务
    def delete_song(self, body: Any = None) -> dict[str, Any]:
        """从“我的曲谱”删除用户曲谱；内置曲谱只读，正在演奏该曲时拒绝删除。"""
        body = body if isinstance(body, dict) else {}
        target = body.get("id")
        if not isinstance(target, str) or not target:
            return _err("BAD_REQUEST", "缺少要删除的曲谱 id")
        try:
            st = self.player.status()
            if st.get("state") in ("counting", "playing", "paused") and str(st.get("songId")) == target:
                return _err("PLAYER_BUSY", "正在演奏这首曲谱，请先停止演奏再删除")
        except Exception:
            pass
        try:
            item = self.library.delete_user(target)
        except PermissionError as exc:
            return _err("FORBIDDEN", str(exc))
        except KeyError:
            return _err("NOT_FOUND", "这首曲谱已不在曲库中")
        except Exception as exc:
            return _err("DELETE_FAILED", "删除曲谱失败：%s" % exc)
        if self.selected_id == target:
            self.selected_id = None
        return {"ok": True, "deleted": item, "selectedId": self.selected_id, "counts": self._counts()}

    def transcribe(self, body: Any) -> dict[str, Any]:
        try:
            job = self.jobs.enqueue(body if isinstance(body, dict) else {})
        except JobError as exc:
            return _err(exc.code, exc.message)
        except Exception as exc:
            return _err("INTERNAL", "启动转谱失败：%s" % exc)
        return {"ok": True, "job": job}

    def job_status(self) -> dict[str, Any]:
        return {"ok": True, "job": self.jobs.status(), "queue": self.jobs.queue_info()}

    def job_cancel(self) -> dict[str, Any]:
        try:
            job = self.jobs.cancel()
        except Exception as exc:
            return _err("INTERNAL", "取消任务失败：%s" % exc)
        return {"ok": True, "job": job}

    # ------------------------------------------------------------------ 演奏期间的焦点守护
    def _stop_focus_guard(self) -> None:
        with self._guard_lock:
            ev = self._guard_stop
            self._guard_stop = None
        if ev is not None:
            ev.set()

    def _start_focus_guard(self, hwnd: int) -> None:
        """演奏期间每 ~120ms 检查一次前台窗口，被抢焦点时把光遇重新切回前台。

        只在 counting/playing 状态工作；暂停/结束/停止后自动退出。
        """
        if not hwnd:
            return
        self._stop_focus_guard()
        stop = threading.Event()
        with self._guard_lock:
            self._guard_stop = stop

        def _loop() -> None:
            while not stop.wait(0.12):
                try:
                    state = self.player.status().get("state")
                except Exception:
                    break
                if state not in ("counting", "playing"):
                    if state in ("idle", "finished", "stopped", "error"):
                        break
                    continue
                try:
                    if winutil.get_foreground_window() != int(hwnd):
                        winutil.focus_sky_window(hwnd)
                except Exception:
                    pass

        threading.Thread(target=_loop, name="sky-focus-guard", daemon=True).start()

    def _start_focus_monitor(self, hwnd: int) -> None:
        """可选失焦保护（前台模式）：检测到光遇不再前台时自动暂停并松开按键；不自动抢焦点、不自动恢复。"""
        if not hwnd:
            return
        self._stop_focus_guard()
        stop = threading.Event()
        with self._guard_lock:
            self._guard_stop = stop

        def _loop() -> None:
            while not stop.wait(0.08):
                try:
                    state = self.player.status().get("state")
                except Exception:
                    break
                if state in ("idle", "finished", "stopped", "error"):
                    break
                if state != "playing":
                    continue
                try:
                    fg = winutil.get_foreground_window()
                except Exception:
                    continue
                if fg != int(hwnd):
                    try:
                        if self.player.pause():
                            self._set_notice("检测到光遇窗口失去焦点，已自动暂停并松开按键。切回游戏后按 F5 或 F6 继续。", "warn")
                    except Exception:
                        pass

        threading.Thread(target=_loop, name="sky-focus-monitor", daemon=True).start()

    def _ensure_focus_guard(self) -> None:
        if getattr(self, "_background_play", False):
            return
        try:
            state = self.player.status().get("state")
        except Exception:
            return
        if state not in ("counting", "playing"):
            return
        try:
            hwnd = winutil.find_sky_window()
        except Exception:
            hwnd = None
        if hwnd:
            if self._focus_loss_pause:
                self._start_focus_monitor(int(hwnd))
            else:
                self._start_focus_guard(int(hwnd))

    # ------------------------------------------------------------------ 演奏
    def _playback_settings(self) -> dict[str, Any]:
        return {"longHold": bool(self._long_hold), "preciseTiming": bool(self._precise_timing), "focusLossPause": bool(self._focus_loss_pause), "playbackSpeed": float(self._playback_speed), "overlayEnabled": bool(self._overlay_enabled)}

    def _status_payload(self) -> dict[str, Any]:
        st = self.player.status()
        fn = getattr(self.player, "diagnostics", None)
        if callable(fn):
            try:
                st = dict(st); st["diagnostics"] = fn()
            except Exception:
                pass
        return st

    def set_overlay_hook(self, hook: Any) -> None:
        self._overlay_hook = hook
        try:
            if callable(hook): hook(bool(self._overlay_enabled))
        except Exception:
            pass

    def player_state(self) -> dict[str, Any]:
        try:
            status = self.player.status()
        except Exception as exc:
            status = {"state": "error", "songId": None, "title": "", "positionMs": 0, "durationMs": 0, "eventIndex": 0, "eventCount": 0, "countdownMs": 0, "message": "状态读取失败", "error": str(exc)}
        try:
            _diag = self.player.diagnostics() if callable(getattr(self.player, "diagnostics", None)) else None
        except Exception:
            _diag = None
        if _diag is not None:
            status = dict(status); status["diagnostics"] = _diag
        out = {"ok": True, "player": status, "sky": self._sky_info(), "notice": self._get_notice(), "selectedId": self.selected_id, "playMode": str(self._play_mode), "backgroundPlay": bool(self._background_play), "sameKeyGuard": str(self._same_key_guard), "sameKeyGuardMs": 300}
        out.update(self._playback_settings())
        return out

    def _player_mode_payload(self) -> dict[str, Any]:
        out = {"ok": True, "backgroundPlay": bool(self._background_play), "sameKeyGuard": str(self._same_key_guard), "sameKeyGuardMs": 300, "playMode": str(self._play_mode), "player": self._status_payload(), "sky": self._sky_info(), "notice": self._get_notice(), "selectedId": self.selected_id}
        out.update(self._playback_settings())
        return out

    def set_player_mode(self, body: Any = None) -> dict[str, Any]:
        """切换并持久化演奏选项：后台/同键保护/播放模式/长按/高精度/失焦保护/倍速/悬浮条。"""
        body = body if isinstance(body, dict) else {}
        has_bg = "background" in body; has_guard = "sameKeyGuard" in body; has_order = "playMode" in body
        bool_keys = ("longHold", "preciseTiming", "focusLossPause", "overlayEnabled")
        has_speed = "playbackSpeed" in body
        has_new_bool = any(k in body for k in bool_keys)
        if not (has_bg or has_guard or has_order or has_speed or has_new_bool):
            return _err("BAD_REQUEST", "缺少演奏设置参数")
        try:
            active_state = str(self.player.status().get("state") or "")
        except Exception:
            active_state = ""
        if active_state in ("counting", "playing", "paused") and any(k in body for k in ("longHold", "preciseTiming", "focusLossPause")):
            return _err("PLAYER_BUSY", "正在演奏中，请先停止后再调整长按模式、高精度计时或失焦保护")
        if active_state in ("counting", "playing") and has_guard:
            return _err("PLAYER_BUSY", "演奏进行中，请先按 F6 暂停后再调整同键快连保护")
        updates: dict[str, Any] = {}
        if has_order:
            order = str(body.get("playMode") or "").strip().lower()
            if order not in PLAY_MODES:
                return _err("BAD_REQUEST", "playMode 只能是 once、sequence、shuffle 或 repeat_one")
            updates["playMode"] = order
        if has_guard:
            mode = str(body.get("sameKeyGuard") or "").strip().lower()
            if mode not in ("drop", "octave", "off"):
                return _err("BAD_REQUEST", "sameKeyGuard 只能是 drop、octave 或 off")
            updates["sameKeyGuard"] = mode
        if has_speed:
            raw_speed = body.get("playbackSpeed")
            if isinstance(raw_speed, bool) or not isinstance(raw_speed, (int, float)):
                return _err("BAD_REQUEST", "playbackSpeed 应为 0.5–1.5 的数字")
            speed = float(raw_speed)
            if not (speed == speed and 0.5 <= speed <= 1.5):
                return _err("BAD_REQUEST", "playbackSpeed 应在 0.5–1.5 之间")
            updates["playModeSpeed"] = round(speed, 3)
        for k in bool_keys:
            if k in body:
                updates[k] = bool(body.get(k))
        overlay_before = bool(self._overlay_enabled)
        with self._lock:
            if "playMode" in updates: self._play_mode = updates["playMode"]
            if "sameKeyGuard" in updates: self._same_key_guard = updates["sameKeyGuard"]
            if "playModeSpeed" in updates: self._playback_speed = float(updates["playModeSpeed"])
            if "longHold" in updates: self._long_hold = bool(updates["longHold"])
            if "preciseTiming" in updates: self._precise_timing = bool(updates["preciseTiming"])
            if "focusLossPause" in updates: self._focus_loss_pause = bool(updates["focusLossPause"])
            if "overlayEnabled" in updates: self._overlay_enabled = bool(updates["overlayEnabled"])
            if has_bg:
                self._background_play = bool(body.get("background"))
        if has_bg and bool(self._background_play):
            try:
                hwnd = winutil.find_sky_window()
            except Exception:
                hwnd = None
            if hwnd:
                try: winutil.clear_topmost(int(hwnd))
                except Exception: pass
        try:
            cfg = paths.load_config()
            if has_bg: cfg["backgroundPlay"] = bool(self._background_play)
            if "sameKeyGuard" in updates: cfg["sameKeyGuard"] = self._same_key_guard
            if "playMode" in updates: cfg["playMode"] = self._play_mode
            if "playModeSpeed" in updates: cfg["playbackSpeed"] = float(self._playback_speed)
            if "longHold" in updates: cfg["longHold"] = bool(self._long_hold)
            if "preciseTiming" in updates: cfg["preciseTiming"] = bool(self._precise_timing)
            if "focusLossPause" in updates: cfg["focusLossPause"] = bool(self._focus_loss_pause)
            if "overlayEnabled" in updates: cfg["overlayEnabled"] = bool(self._overlay_enabled)
            paths.save_config(cfg)
        except Exception:
            pass
        if has_speed and active_state in ("counting", "playing", "paused"):
            fn = getattr(self.player, "set_speed_live", None)
            if callable(fn):
                try: fn(float(self._playback_speed))
                except Exception: pass
        elif has_speed:
            try: self.player.speed = float(self._playback_speed)
            except Exception: pass
        if "sameKeyGuard" in updates and active_state == "paused":
            fn2 = getattr(self.player, "apply_same_key_guard_while_paused", None)
            if callable(fn2):
                try: fn2(str(self._same_key_guard), 300.0)
                except Exception: pass
        if "overlayEnabled" in updates and bool(self._overlay_enabled) != overlay_before:
            try:
                if callable(self._overlay_hook): self._overlay_hook(bool(self._overlay_enabled))
            except Exception:
                pass
        return self._player_mode_payload()

    def preview_song(self, body: Any = None) -> dict[str, Any]:
        """试听原谱：只读取原始曲谱事件给前端本机合成钢琴声，不启动播放器、不发送任何按键、不应用同键保护。"""
        body = body if isinstance(body, dict) else {}
        target = body.get("id") or self.selected_id
        if not target:
            return _err("NO_SELECTION", "请先在曲库中选择一首曲谱")
        if not isinstance(target, str):
            return _err("BAD_REQUEST", "曲谱 id 格式不正确")
        try:
            song = self.library.get_player_song(target)
        except KeyError:
            return _err("NOT_FOUND", "这首曲谱已不在曲库中，请重新选择")
        except Exception as exc:
            return _err("PLAYER_ERROR", "曲谱解析失败：%s" % exc)
        events = song.get("events") or []
        notes: list[list[Any]] = []
        if events:
            first_ms = float(events[0][0])
            for time_ms, keys in events:
                offset = int(round(float(time_ms) - first_ms))
                for key in keys:
                    notes.append([offset, str(key)])
            last_offset = int(round(float(events[-1][0]) - first_ms))
        else:
            last_offset = 0
        if not notes:
            return _err("EMPTY_SONG", "这首曲谱没有可试听的音符")
        try:
            duration_ms = int(song.get("durationMs") or 0)
        except Exception:
            duration_ms = 0
        duration_ms = max(duration_ms, last_offset)
        return {"ok": True, "id": str(target), "title": str(song.get("title") or ""), "author": str(song.get("author") or ""), "notes": notes, "noteCount": len(notes), "durationMs": duration_ms}

    def play(self, body: Any = None) -> dict[str, Any]:
        body = body if isinstance(body, dict) else {}
        with self._play_lock:
            target = body.get("id") or self.selected_id
            if not target:
                return _err("NO_SELECTION", "请先在曲库中选择一首曲谱")
            if not isinstance(target, str):
                return _err("BAD_REQUEST", "曲谱 id 格式不正确")
            try:
                state = self.player.status().get("state")
            except Exception:
                state = "idle"
            if state == "paused":
                try:
                    self.player.resume()
                except Exception as exc:
                    return _err("PLAYER_ERROR", "继续演奏失败：%s" % exc)
                self._ensure_focus_guard()
                return {"ok": True, "player": self.player.status(), "sky": self._sky_info(), "notice": self._get_notice(), "selectedId": self.selected_id}
            if state in ("counting", "playing"):
                return _err("ALREADY_PLAYING", "正在演奏中，按 F7 可停止")
            try:
                song = self.library.get_player_song(target)
            except KeyError:
                return _err("NOT_FOUND", "这首曲谱已不在曲库中，请重新选择")
            except Exception as exc:
                return _err("PLAYER_ERROR", "曲谱解析失败：%s" % exc)
            try:
                hwnd = winutil.find_sky_window()
            except Exception:
                hwnd = None
            if not hwnd:
                self._set_notice(SKY_NOT_FOUND_MSG, "warn")
                return _err("SKY_NOT_FOUND", SKY_NOT_FOUND_MSG)
            background = bool(self._background_play)
            try:
                # 后台/失焦时游戏帧率会被系统压低，45ms 的短按可能整个落在两帧之间被漏掉；
                # 实测真实光遇：后台模式把保持时间提高到 140ms（仍受下一音间隔 0.8 倍上限约束）后，
                # 自动扒出的 30 分钟长谱在游戏未聚焦时也能逐音发声。前台模式保持原 45ms。
                self.player.hold_ms = 180.0 if background else self._foreground_hold_ms
                self.player.hold_cap_ratio = 0.95 if background else self._foreground_hold_cap_ratio
            except Exception:
                pass
            if background:
                # 后台模式：不置顶、不切前台；直接向光遇窗口 PostMessage 按键（后台窗口也能收到）
                try:
                    from . import keys as _keys
                    self.player.set_key_backend(_keys.PostMessageKeyboard(int(hwnd), min_hold_ms=0.0))
                except Exception as exc:
                    return _err("PLAYER_ERROR", "无法启用后台演奏：%s" % exc)
                try:
                    winutil.clear_topmost(int(hwnd))
                except Exception:
                    pass
                focused = True
            else:
                try:
                    if self.player.key_backend is not self._foreground_backend:
                        self.player.set_key_backend(self._foreground_backend)
                except Exception:
                    pass
                try:
                    focused = bool(winutil.focus_sky_window(hwnd))
                except Exception:
                    focused = False
                if not focused:
                    msg = "找到了光遇窗口，但没能把它切到前台。请手动点一下游戏窗口再试（或尝试以管理员身份运行本软件）。"
                    self._set_notice(msg, "warn")
                    return _err("PLAYER_ERROR", msg)
            try:
                self.player.same_key_mode = str(self._same_key_guard)
                self.player.same_key_guard_ms = 300.0
                try:
                    self.player.long_hold = bool(self._long_hold)
                    self.player.precise_timing = bool(self._precise_timing)
                    self.player.speed = float(self._playback_speed)
                except Exception:
                    pass
                self.player.play(song, start_ms=body.get("startMs", 0.0))
            except PlayerError as exc:
                text = str(exc)
                code = "ALREADY_PLAYING" if "演奏中" in text else "PLAYER_ERROR"
                return _err(code, text)
            except Exception as exc:
                return _err("PLAYER_ERROR", "无法开始演奏：%s" % exc)
            self.selected_id = target
            if not background:
                if self._focus_loss_pause:
                    self._start_focus_monitor(int(hwnd))
                else:
                    self._start_focus_guard(int(hwnd))
            with self._lock:
                if self._notice and self._notice.get("level") in ("warn", "error"):
                    self._notice = None
            return {"ok": True, "player": self._status_payload(), "sky": self._sky_info(), "notice": self._get_notice(), "selectedId": self.selected_id}

    def _step_track(self, direction: int) -> dict[str, Any]:
        """悬浮条/下一首上一首：按全部曲库顺序循环切换并开始播放。"""
        try:
            items = self.library.list(scope="all", q="")
        except Exception as exc:
            return _err("INTERNAL", "读取曲库失败：%s" % exc)
        ids: list[str] = []
        for it in items or []:
            sid = it.get("id") if isinstance(it, dict) else getattr(it, "id", None)
            if sid is not None: ids.append(str(sid))
        if not ids:
            return _err("NOT_FOUND", "曲库为空，无法切换曲目")
        try:
            st = self.player.status()
        except Exception:
            st = {}
        current = st.get("songId") if st.get("songId") is not None else self.selected_id
        idx = ids.index(str(current)) if current is not None and str(current) in ids else -1
        target = ids[(idx + (1 if direction >= 0 else -1)) % len(ids)] if idx >= 0 else (ids[0] if direction >= 0 else ids[-1])
        if st.get("state") in ("counting", "playing", "paused"):
            try:
                self.player.stop()
            except Exception:
                pass
            self._stop_focus_guard()
        res = self.play({"id": target})
        if isinstance(res, dict) and res.get("ok"):
            res["trackStep"] = {"direction": "next" if direction >= 0 else "previous", "id": target, "index": ids.index(target), "total": len(ids)}
        return res

    def next_track(self, body: Any = None) -> dict[str, Any]:
        return self._step_track(1)

    def previous_track(self, body: Any = None) -> dict[str, Any]:
        return self._step_track(-1)

    def seek(self, body: Any = None) -> dict[str, Any]:
        """拖动游戏演奏进度：支持 playing/paused/counting；不存在活动演奏时返回错误。"""
        body = body if isinstance(body, dict) else {}
        raw = body.get("positionMs")
        if isinstance(raw, bool) or not isinstance(raw, (int, float)):
            return _err("BAD_REQUEST", "缺少有效的 positionMs 参数")
        try:
            ok = self.player.seek(float(raw))
        except Exception as exc:
            return _err("PLAYER_ERROR", "跳转演奏位置失败：%s" % exc)
        if not ok:
            return _err("NOT_PLAYING", "当前没有正在演奏的曲目，无法跳转进度")
        return {"ok": True, "player": self.player.status(), "sky": self._sky_info(), "notice": self._get_notice(), "selectedId": self.selected_id}

    def pause(self) -> dict[str, Any]:
        self._stop_focus_guard()
        try:
            self.player.pause()
        except Exception:
            pass
        return {"ok": True, "player": self.player.status()}

    def resume(self) -> dict[str, Any]:
        try:
            self.player.resume()
        except Exception:
            pass
        self._ensure_focus_guard()
        return {"ok": True, "player": self.player.status()}

    def stop(self) -> dict[str, Any]:
        self._stop_focus_guard()
        try:
            self.player.stop()
        except Exception:
            pass
        return {"ok": True, "player": self.player.status()}

    # ------------------------------------------------------------------ 热键
    def register_hotkeys(self) -> tuple[bool, str | None]:
        with self._hotkeys_lock:
            if self._hotkeys_ok:
                return True, None
            try:
                ok, err = self.hotkeys.register(self._on_hotkey_start, self._on_hotkey_stop, "F5", "F7", pause_cb=self._on_hotkey_pause, pause_key="F6")
            except Exception as exc:
                ok, err = False, str(exc)
            self._hotkeys_ok = bool(ok)
            self._hotkey_error = None if ok else (err or "全局热键注册失败")
            return bool(ok), self._hotkey_error

    def _on_hotkey_start(self) -> None:
        """F5：始终从头开始/重新演奏当前曲目（暂停中也重新开始，恢复由 F6 负责）。"""
        try:
            try:
                st = str(self.player.status().get("state") or "")
            except Exception:
                st = ""
            if st in ("counting", "playing", "paused"):
                try: self.player.stop()
                except Exception: pass
                self._stop_focus_guard()
            res = self.play({"startMs": 0})
            if not res.get("ok"):
                self._set_notice(str((res.get("error") or {}).get("message") or "无法开始演奏"), "warn")
        except Exception as exc:
            self._set_notice("开始演奏失败：%s" % exc, "error")

    def _on_hotkey_pause(self) -> None:
        """F6：演奏中暂停；暂停中继续（等价于点击暂停/继续按钮）。"""
        try:
            st = str(self.player.status().get("state") or "")
            if st == "playing":
                self.pause()
            elif st == "paused":
                self.resume()
        except Exception:
            pass

    def _on_hotkey_stop(self) -> None:
        try:
            self.stop()
        except Exception:
            pass

    # ------------------------------------------------------------------ 文件/对话框
    def setup_gpu_bridge(self, body: Any = None) -> dict[str, Any]:
        """在独立 PowerShell 窗口运行轻量 GPU 环境安装脚本（用户自选；不改本体、不影响当前任务）。"""
        import sys as _sys
        from pathlib import Path as _Path
        cands = []
        try:
            if getattr(_sys, 'frozen', False):
                cands.append(_Path(_sys.executable).resolve().parent / 'setup_gpu_bridge.ps1')
            else:
                cands.append(paths.resource_dir() / 'scripts' / 'setup_gpu_bridge.ps1')
                cands.append(paths.resource_dir().parent / 'scripts' / 'setup_gpu_bridge.ps1')
        except Exception:
            pass
        cands.append(_Path(__file__).resolve().parents[2] / 'scripts' / 'setup_gpu_bridge.ps1')
        script = next((p for p in cands if p.is_file()), None)
        if script is None:
            return _err('NOT_FOUND', '未找到 setup_gpu_bridge.ps1 安装脚本，请重新解压完整安装包')
        try:
            flags = getattr(subprocess, 'CREATE_NEW_CONSOLE', 0)
            subprocess.Popen(['powershell.exe', '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', str(script)], creationflags=flags)
        except Exception as exc:
            return _err('INTERNAL', '启动 GPU 环境安装脚本失败：%s' % exc)
        return {'ok': True, 'message': '已打开安装窗口；按窗口提示等待下载与验证完成，完成后重启助手即可。'}

    def open_url(self, body: Any = None) -> dict[str, Any]:
        """打开外部下载页（仅允许 http/https；GPU 扩展包只保存链接，不打包进本体）。"""
        body = body if isinstance(body, dict) else {}
        url = str(body.get("url") or "").strip()
        if not (url.startswith("https://") or url.startswith("http://")):
            return _err("BAD_REQUEST", "只允许打开 http/https 链接")
        try:
            import webbrowser
            webbrowser.open(url)
        except Exception as exc:
            return _err("INTERNAL", "打开下载页失败：%s" % exc)
        return {"ok": True, "url": url}

    def open_path(self, body: Any) -> dict[str, Any]:
        if not isinstance(body, dict):
            return _err("BAD_REQUEST", "请求格式不正确")
        raw = body.get("path")
        reveal = bool(body.get("reveal"))
        if not isinstance(raw, str) or not raw.strip():
            return _err("BAD_REQUEST", "缺少路径")
        p = Path(raw).expanduser()
        try:
            exists = p.exists()
        except OSError:
            exists = False
        if not exists:
            return _err("NOT_FOUND", "路径不存在：%s" % raw)
        try:
            if reveal:
                if os.name == "nt":
                    subprocess.Popen(["explorer", "/select,", str(p)])
                else:
                    subprocess.Popen(["xdg-open", str(p.parent if p.is_file() else p)])
            else:
                if os.name == "nt":
                    os.startfile(str(p))  # type: ignore[attr-defined]
                else:
                    subprocess.Popen(["xdg-open", str(p)])
        except Exception as exc:
            return _err("OPEN_FAILED", "无法打开：%s" % exc)
        return {"ok": True}

    def pick_file(self, kind: str = "media") -> dict[str, Any]:
        kind = kind if kind in _KIND_FILETYPES else "media"
        try:
            import tkinter as tk
            from tkinter import filedialog
            root = tk.Tk()
            root.withdraw()
            try:
                root.attributes("-topmost", True)
                root.update()
            except Exception:
                pass
            try:
                selected = filedialog.askopenfilename(parent=root, title=_KIND_TITLES[kind], filetypes=_KIND_FILETYPES[kind])
            finally:
                try:
                    root.destroy()
                except Exception:
                    pass
            return {"ok": True, "path": str(selected) if selected else None}
        except Exception as exc:
            return _err("PICK_FAILED", "无法打开文件选择框：%s" % exc)

    def pick_folder(self) -> dict[str, Any]:
        try:
            import tkinter as tk
            from tkinter import filedialog
            root = tk.Tk()
            root.withdraw()
            try:
                root.attributes("-topmost", True)
                root.update()
            except Exception:
                pass
            try:
                selected = filedialog.askdirectory(parent=root, title="选择输出文件夹", mustexist=True)
            finally:
                try:
                    root.destroy()
                except Exception:
                    pass
            return {"ok": True, "path": str(selected) if selected else None}
        except Exception as exc:
            return _err("PICK_FAILED", "无法打开文件夹选择框：%s" % exc)

    def save_upload(self, name: str, stream: BinaryIO, length: int) -> dict[str, Any]:
        """把拖拽上传的文件流保存到上传目录。"""
        try:
            length = int(length)
        except Exception:
            return _err("BAD_REQUEST", "缺少文件大小")
        if length <= 0:
            return _err("BAD_REQUEST", "文件内容为空")
        safe = _safe_upload_name(name)
        dest = paths.uploads_dir() / ("%d-%s-%s" % (int(time.time()), uuid.uuid4().hex[:6], safe))
        size = 0
        try:
            with open(dest, "wb") as f:
                remaining = length
                while remaining > 0:
                    chunk = stream.read(min(1024 * 1024, remaining))
                    if not chunk:
                        break
                    f.write(chunk)
                    size += len(chunk)
                    remaining -= len(chunk)
        except Exception as exc:
            try:
                dest.unlink(missing_ok=True)
            except Exception:
                pass
            return _err("UPLOAD_FAILED", "文件上传保存失败：%s" % exc)
        if size != length:
            try:
                dest.unlink(missing_ok=True)
            except Exception:
                pass
            return _err("UPLOAD_FAILED", "文件没有完整上传（%d/%d 字节），请重试" % (size, length))
        return {"ok": True, "path": str(dest), "name": safe, "size": size}

    # ------------------------------------------------------------------ 收尾
    def shutdown(self) -> None:
        self._stop_focus_guard()
        try:
            self.hotkeys.unregister()
        except Exception:
            pass
        try:
            self.player.stop()
        except Exception:
            pass
        try:
            self.jobs.shutdown()
        except Exception:
            pass
