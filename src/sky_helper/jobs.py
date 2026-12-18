# -*- coding: utf-8 -*-
"""转谱任务管理：参数校验、启动 worker 子进程、读取 JSONL 事件、取消、结果入库。"""
from __future__ import annotations

import copy
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Callable

from . import paths

_URL_RE = re.compile(r"^https?://", re.IGNORECASE)
_BAD_NAME_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_RESERVED_NAMES = {"CON", "PRN", "AUX", "NUL", "COM1", "COM2", "COM3", "COM4", "COM5", "COM6", "COM7", "COM8", "COM9", "LPT1", "LPT2", "LPT3", "LPT4", "LPT5", "LPT6", "LPT7", "LPT8", "LPT9"}


# 从整段分享文案里提取链接：B站/抖音/小红书等 App 的「分享 → 复制链接」常常是
# 【标题】 + 链接 + 跟踪参数 甚至一段说明文字，不能直接当成本地文件路径。
_URL_IN_TEXT_RE = re.compile(r"https?://[^\s<>\"'\u3000\u00a0]+", re.IGNORECASE)
_URL_TRAILING_CHARS = ".,;:!?)]}>，。；：！？、）】」』》〉”’"


def extract_url(text: Any) -> str | None:
    """从任意文本中提取第一个 http(s) 链接；没有则返回 None。

    例：'【测试歌单｜…】 https://www.bilibili.com/video/BV1TestExample/?share_source=copy_web&vd_source=…'
    → 'https://www.bilibili.com/video/BV1TestExample/?share_source=copy_web&vd_source=…'
    """
    if text is None:
        return None
    m = _URL_IN_TEXT_RE.search(str(text))
    if not m:
        return None
    url = m.group(0)
    while url and url[-1] in _URL_TRAILING_CHARS:
        url = url[:-1]
    if not re.match(r"^https?://[^/\s]+", url, re.IGNORECASE):
        return None
    return url


class JobError(Exception):
    """带错误码的请求/任务异常（由 controller 转成 {ok:false,error}）。"""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


class BusyError(JobError):
    def __init__(self):
        super().__init__("BUSY", "当前已有转谱任务在进行中，请等它完成或先取消")


def _as_bool(v: Any, default: bool = False) -> bool:
    if v is None:
        return default
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float)):
        return bool(v)
    if isinstance(v, str):
        return v.strip().lower() in ("1", "true", "yes", "on", "y")
    return default


def _as_int(v: Any, default: int, lo: int, hi: int, label: str) -> int:
    if v is None or v == "":
        return default
    try:
        n = int(float(v))
    except Exception:
        raise JobError("BAD_REQUEST", "%s 必须是数字" % label)
    if n < lo or n > hi:
        raise JobError("BAD_REQUEST", "%s 需要在 %s–%s 之间" % (label, lo, hi))
    return n


def _as_float(v: Any, default: float, lo: float, hi: float, label: str) -> float:
    if v is None or v == "":
        return default
    try:
        n = float(v)
    except Exception:
        raise JobError("BAD_REQUEST", "%s 必须是数字" % label)
    if n != n or n < lo or n > hi:
        raise JobError("BAD_REQUEST", "%s 需要在 %s–%s 之间" % (label, lo, hi))
    return n


def _clean_text(v: Any, max_len: int) -> str:
    if v is None:
        return ""
    s = str(v)
    s = "".join(ch for ch in s if ch == "\t" or ord(ch) >= 32)
    s = re.sub(r"\s+", " ", s).strip()
    return s[:max_len]


def _normalize_clip_ms(v: Any) -> int | None:
    if v is None or v == "": return None
    try:
        x = float(v)
        if x != x or x < 0: return None
        return int(round(x))
    except Exception:
        return None


def normalize_request(req: Any) -> dict[str, Any]:
    """把 HTTP 请求体校验/归一化成 worker 可用的 payload。抛 JobError。"""
    if not isinstance(req, dict):
        raise JobError("BAD_REQUEST", "请求格式不正确")
    raw_source = req.get("source")
    if raw_source is None:
        raise JobError("SOURCE_REQUIRED", "请先粘贴视频链接，或选择本地音频 / 视频 / MIDI 文件")
    source = str(raw_source).strip()
    if len(source) >= 2 and source[0] == source[-1] and source[0] in ("\"", "'"):
        source = source[1:-1].strip()
    if not source:
        raise JobError("SOURCE_REQUIRED", "请先粘贴视频链接，或选择本地音频 / 视频 / MIDI 文件")
    embedded_url = extract_url(source)
    if embedded_url:
        # 整段分享文案/带标题的链接：自动提取其中的 http(s) 链接
        source = embedded_url
    else:
        p = Path(source).expanduser()
        try:
            exists = p.exists()
        except OSError:
            exists = False
        if not exists:
            raise JobError("SOURCE_NOT_FOUND", "找不到这个文件：%s" % source)
        if not p.is_file():
            raise JobError("SOURCE_NOT_FOUND", "这个路径不是文件：%s" % source)
        source = str(p.resolve())
    name = _clean_text(req.get("name"), 80)
    if name:
        if _BAD_NAME_RE.search(name):
            raise JobError("INVALID_NAME", '曲名不能包含 < > : " / \\ | ? * 这些字符')
        name = name.strip(" .")
        if name.upper() in _RESERVED_NAMES:
            name = name + "_"
    author = _clean_text(req.get("author"), 100)
    transcribed = _clean_text(req.get("transcribed"), 100)
    piano_only = _as_bool(req.get("pianoOnly"), False)
    always_local = _as_bool(req.get("alwaysLocal"), False)
    arrangement_density = str(req.get("arrangementDensity") or "balanced").strip().lower()
    if arrangement_density not in ("minimal", "balanced", "rich"):
        raise JobError("BAD_REQUEST", "arrangementDensity 只能是 minimal、balanced 或 rich")
    arrangement = str(req.get("arrangement") or "off").strip().lower()
    if arrangement not in ("off", "auto_chord", "continuous_high", "instrumental_auto_chord", "instrumental_continuous_high", "hybrid_high", "instrumental_hybrid_high"):
        raise JobError("BAD_REQUEST", "编曲风格只能是 auto_chord、continuous_high、hybrid_high、instrumental_auto_chord、instrumental_continuous_high、instrumental_hybrid_high 或 off")
    export_png = _as_bool(req.get("exportPng"), False)
    png_mode = str(req.get("pngMode") or "keys").strip().lower()
    if png_mode not in ("keys", "numbers"):
        png_mode = "keys"
    png_light = _as_bool(req.get("pngLight"), False)
    png_max_rows = _as_int(req.get("pngMaxRows"), 8, 0, 200, "每张图最多行数")
    preview = _as_bool(req.get("preview"), False)
    pitch_level = _as_int(req.get("pitchLevel"), 0, 0, 11, "定调")
    max_poly = _as_int(req.get("maxPoly"), 0, 0, 15, "同时发音上限")
    grid = _as_float(req.get("grid"), 0.25, 0.0625, 4.0, "量化网格")
    raw_out = str(req.get("outDir") or "").strip()
    if raw_out:
        if re.search(r'[<>"|?*\x00-\x1f]', raw_out):
            raise JobError("INVALID_OUTDIR", "输出文件夹路径包含非法字符")
        try:
            out_p = Path(raw_out).expanduser()
            if out_p.exists() and not out_p.is_dir():
                raise JobError("INVALID_OUTDIR", "输出位置不是文件夹：%s" % raw_out)
            out_dir = str(out_p.resolve()) if out_p.is_absolute() else str((paths.home_dir() / out_p).resolve())
        except JobError:
            raise
        except Exception:
            raise JobError("INVALID_OUTDIR", "输出文件夹路径无效：%s" % raw_out)
    else:
        out_dir = str(paths.default_output_dir())
    return {
        "source": source,
        "name": name,
        "author": author,
        "transcribed": transcribed,
        "pitchLevel": pitch_level,
        "maxPoly": max_poly,
        "grid": grid,
        "instruments": ["acoustic_piano"] if piano_only else None,
        "outDir": out_dir,
        "png": export_png,
        "pngMode": png_mode,
        "pngLight": png_light,
        "pngMaxRows": png_max_rows,
        "preview": preview,
        "alwaysLocal": always_local,
        "arrangement": arrangement,
        "arrangementDensity": arrangement_density,
        "autoClipLong": _as_bool(req.get("autoClipLong")),
        "allowLongArrangement": _as_bool(req.get("allowLongArrangement")),
        "clipStartMs": _normalize_clip_ms(req.get("clipStartMs")),
        "clipEndMs": _normalize_clip_ms(req.get("clipEndMs")),
        "vocalClean": _as_bool(req.get("vocalClean")),
    }


def _log_tail(log_path: Path, limit: int = 1200) -> str:
    try:
        text = log_path.read_text(encoding="utf-8", errors="replace")
    except Exception:
        return ""
    text = text.strip()
    return text[-limit:]


def _taskkill(pid: int) -> None:
    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True, timeout=8, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        else:
            os.kill(pid, 9)
    except Exception:
        pass


class TranscriptionJobs:
    """同一时刻只跑一个转谱任务；保留最近一次任务的状态供前端轮询。"""

    def __init__(self, library: Any = None, launcher: Callable[[Path, Path, Path], subprocess.Popen] | None = None, poll_interval: float = 0.06):
        self._lock = threading.RLock()
        self._job: dict[str, Any] | None = None
        self._proc: subprocess.Popen | None = None
        self._library = library
        self._launcher = launcher or self._default_spawn
        self._poll_interval = poll_interval
        self._done = threading.Event()
        self._done.set()
        self._watcher: threading.Thread | None = None
        self._pending: list[dict[str, Any]] = []
        self._shutting_down = False
        self._queue_delay = 0.8

    # ------------------------------------------------------------------ 启动
    def _default_spawn(self, payload_path: Path, log_path: Path, job_dir: Path) -> subprocess.Popen:
        env = os.environ.copy()
        env["PYTHONUNBUFFERED"] = "1"
        env["PYTHONIOENCODING"] = "utf-8"
        if not paths.is_frozen():
            src = str(paths.dev_src_dir())
            old = env.get("PYTHONPATH")
            env["PYTHONPATH"] = src + ((os.pathsep + old) if old else "")
            cmd = [sys.executable, str(paths.resource_dir() / "run.py"), "--worker", str(payload_path)]
        else:
            cmd = [sys.executable, "--worker", str(payload_path)]
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
        log_fh = open(log_path, "ab")
        try:
            proc = subprocess.Popen(
                cmd,
                stdout=log_fh,
                stderr=subprocess.STDOUT,
                stdin=subprocess.DEVNULL,
                cwd=str(paths.user_data_dir()),
                env=env,
                creationflags=creationflags,
                close_fds=True,
            )
        finally:
            log_fh.close()
        return proc

    def enqueue(self, req: Any) -> dict[str, Any]:
        """提交任务：空闲时立即开始，正在运行时进入 FIFO 队列依次自动执行。"""
        if not isinstance(req, dict):
            raise JobError("BAD_REQUEST", "请求格式不正确")
        req_copy = copy.deepcopy(req)
        normalize_request(req_copy)  # 提前校验，排队失败立即反馈
        with self._lock:
            if self._job is not None and self._job["state"] == "running":
                qid = time.strftime("%Y%m%d-%H%M%S") + "-q-" + uuid.uuid4().hex[:6]
                name = str(req_copy.get("name") or "").strip() or "未命名曲谱"
                item = {"id": qid, "state": "queued", "name": name, "title": name, "stage": "prepare", "stageMessage": "排队等待中…", "createdAt": int(time.time() * 1000)}
                self._pending.append({"id": qid, "req": req_copy, "public": item})
                return copy.deepcopy(item)
        return self.start(req_copy)

    def queue_info(self) -> dict[str, Any]:
        with self._lock:
            running = self._job is not None and self._job["state"] == "running"
            pending = [copy.deepcopy(p["public"]) for p in self._pending]
            active = self._public(self._job) if running else None
            return {"running": running, "active": active, "activeName": (active or {}).get("name") or "", "pending": pending, "pendingCount": len(pending), "remaining": len(pending) + (1 if running else 0)}

    def _start_next_pending(self) -> None:
        if self._shutting_down:
            return
        time.sleep(self._queue_delay)
        with self._lock:
            if self._shutting_down or (self._job is not None and self._job["state"] == "running"):
                return
            if not self._pending:
                return
            nxt = self._pending.pop(0)
            req = nxt["req"]
        try:
            self.start(req)
        except Exception as exc:
            # 下一个任务启动器异常时记录为失败占位，继续尝试后续任务
            failed = {"id": nxt.get("id") or "queued", "state": "error", "name": nxt["public"].get("name") or "未命名曲谱", "stageMessage": "无法启动转谱进程", "error": {"message": "无法启动排队的转谱任务：%s" % exc, "hints": [], "detail": ""}}
            with self._lock:
                self._job = failed; self._proc = None; self._done.set()
            self._start_next_pending()

    def start(self, req: Any) -> dict[str, Any]:
        payload = normalize_request(req)
        with self._lock:
            if self._job is not None and self._job["state"] == "running":
                raise BusyError()
            old = self._job
            self._job = None
            if old is not None:
                old_dir = old.get("_jobDir")
                watcher = old.get("_watcher")
                if watcher is not None and watcher.is_alive():
                    watcher.join(timeout=1.5)
                if old_dir:
                    shutil.rmtree(str(old_dir), ignore_errors=True)
            job_id = time.strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:8]
            job_dir = paths.jobs_dir() / job_id
            job_dir.mkdir(parents=True, exist_ok=True)
            event_path = job_dir / "events.jsonl"
            log_path = job_dir / "worker.log"
            payload_path = job_dir / "payload.json"
            payload["eventPath"] = str(event_path)
            payload["logPath"] = str(log_path)
            payload_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            job: dict[str, Any] = {
                "id": job_id,
                "state": "running",
                "stage": "prepare",
                "stageMessage": "正在准备转谱…",
                "progress": None,
                "logs": [],
                "startedAt": int(time.time() * 1000),
                "elapsedS": 0.0,
                "result": None,
                "error": None,
                "_eventPath": str(event_path),
                "_logPath": str(log_path),
                "_jobDir": str(job_dir),
                "_payload": payload,
                "_t0": time.monotonic(),
                "_cancel": False,
                "_proc": None,
                "_watcher": None,
            }
            self._job = job
            self._done.clear()
            try:
                proc = self._launcher(payload_path, log_path, job_dir)
            except Exception as exc:
                job["state"] = "error"
                job["stageMessage"] = "无法启动转谱进程"
                job["error"] = {"message": "无法启动转谱进程：%s" % exc, "hints": ["请重新启动软件后再试；若仍失败，请重新解压/安装完整的软件包。"], "detail": ""}
                self._done.set()
                raise JobError("WORKER_START_FAILED", "无法启动转谱进程：%s" % exc)
            job["_proc"] = proc
            self._proc = proc
            watcher = threading.Thread(target=self._watch, args=(job, proc, event_path, log_path), name="sky-job-watcher", daemon=True)
            job["_watcher"] = watcher
            self._watcher = watcher
            watcher.start()
            return self._public(job)

    # ------------------------------------------------------------------ 事件读取
    def _apply_event(self, job: dict[str, Any], ev: Any) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
        """把 worker 事件合并进 job，返回 (result, error) 若出现。调用方已持锁。"""
        if not isinstance(ev, dict):
            return None, None
        typ = ev.get("type")
        if typ == "stage":
            stage = str(ev.get("stage") or job["stage"])
            job["stage"] = stage
            job["stageMessage"] = str(ev.get("message") or job["stageMessage"])
            if stage != "transcribe":
                job["progress"] = None
        elif typ == "progress":
            try:
                done = int(ev.get("done") or 0)
                total = int(ev.get("total") or 0)
            except Exception:
                done, total = 0, 0
            job["progress"] = {"done": max(0, done), "total": max(0, total)}
            msg = str(ev.get("message") or "")
            if msg:
                job["stageMessage"] = msg
        elif typ == "log":
            msg = str(ev.get("message") or "")
            if msg:
                logs = job["logs"]
                logs.append(msg[:2000])
                if len(logs) > 400:
                    del logs[: len(logs) - 300]
        elif typ == "result":
            res = ev.get("result")
            if isinstance(res, dict):
                return res, None
        elif typ == "error":
            err = {
                "message": str(ev.get("message") or "转换失败"),
                "hints": [str(h) for h in (ev.get("hints") or []) if h],
                "detail": str(ev.get("detail") or ""),
            }
            if ev.get("code"):
                err["code"] = str(ev.get("code"))
            if ev.get("durationMs") is not None:
                err["durationMs"] = ev.get("durationMs")
            return None, err
        return None, None

    def _read_lines(self, path: Path, offset: int, buf: str) -> tuple[int, str, list[str]]:
        try:
            with open(path, "rb") as f:
                f.seek(offset)
                chunk = f.read()
        except FileNotFoundError:
            return offset, buf, []
        except Exception:
            return offset, buf, []
        if not chunk:
            return offset, buf, []
        offset += len(chunk)
        buf += chunk.decode("utf-8", errors="replace")
        lines: list[str] = []
        while "\n" in buf:
            line, buf = buf.split("\n", 1)
            line = line.strip()
            if line:
                lines.append(line)
        return offset, buf, lines

    def _watch(self, job: dict[str, Any], proc: subprocess.Popen, event_path: Path, log_path: Path) -> None:
        offset = 0
        buf = ""
        result: dict[str, Any] | None = None
        error: dict[str, Any] | None = None
        try:
            while True:
                offset, buf, lines = self._read_lines(event_path, offset, buf)
                for line in lines:
                    try:
                        ev = json.loads(line)
                    except Exception:
                        with self._lock:
                            job["logs"].append("[协议] " + line[:300])
                        continue
                    r, e = self._apply_event(job, ev)
                    if r is not None:
                        result = r
                    if e is not None:
                        error = e
                if proc.poll() is not None:
                    offset, buf, lines = self._read_lines(event_path, offset, buf)
                    for line in lines:
                        try:
                            ev = json.loads(line)
                        except Exception:
                            continue
                        r, e = self._apply_event(job, ev)
                        if r is not None:
                            result = r
                        if e is not None:
                            error = e
                    break
                time.sleep(self._poll_interval)
        except Exception as exc:  # pragma: no cover - 守护线程兜底
            error = {"message": "读取转谱进程状态失败：%s" % exc, "hints": ["请重试；如果一直失败，可以重启软件后再试。"], "detail": ""}
        self._finalize(job, proc, result, error, log_path)

    def _finalize(self, job: dict[str, Any], proc: subprocess.Popen, result: dict[str, Any] | None, error: dict[str, Any] | None, log_path: Path) -> None:
        with self._lock:
            elapsed = round(time.monotonic() - job["_t0"], 1)
            job["elapsedS"] = elapsed
            job["progress"] = None
            if job.get("_cancel"):
                job["state"] = "cancelled"
                job["stageMessage"] = "已取消"
                job["result"] = None
                job["error"] = None
                job["logs"].append("任务已取消")
            elif result is not None:
                title = str(result.get("title") or "未命名曲谱")
                if self._library is not None:
                    try:
                        item = self._library.add_generated(result.get("outPath") or "", title)
                        result["songId"] = item["id"]
                        result["title"] = item["title"]
                    except Exception as exc:
                        job["logs"].append("[入库失败] 琴谱已生成，但加入曲库失败：%s" % exc)
                job["state"] = "done"
                job["stage"] = "done"
                job["stageMessage"] = "转谱完成"
                job["result"] = result
                job["error"] = None
                job["elapsedS"] = max(elapsed, float(result.get("elapsedS") or 0))
            elif error is not None:
                job["state"] = "error"
                job["stageMessage"] = "转换失败"
                job["error"] = error
                job["result"] = None
                tail = _log_tail(log_path)
                if tail:
                    job["logs"].append("[进程日志] " + tail[-600:])
            else:
                rc = proc.poll()
                tail = _log_tail(log_path)
                job["state"] = "error"
                job["stageMessage"] = "转换失败"
                job["error"] = {
                    "message": "转谱进程异常退出（退出码 %s）" % rc,
                    "hints": ["可以重试一次；如果一直失败，展开详情或日志看看原因，也可以重启软件后再试。"],
                    "detail": tail,
                }
                if tail:
                    job["logs"].append("[进程日志] " + tail[-600:])
                job["result"] = None
            self._proc = None
        self._done.set()
        # 队列自动衔接：当前任务结束后（留一点轮询时间让界面读到 done/error）自动开始下一个
        if not self._shutting_down and self._pending:
            threading.Thread(target=self._start_next_pending, name="sky-job-next", daemon=True).start()

    # ------------------------------------------------------------------ 查询/取消
    def _public(self, job: dict[str, Any] | None) -> dict[str, Any] | None:
        if job is None:
            return None
        pub = {k: copy.deepcopy(v) for k, v in job.items() if not k.startswith("_")}
        if job["state"] == "running":
            pub["elapsedS"] = round(time.monotonic() - job["_t0"], 1)
        return pub

    def status(self) -> dict[str, Any] | None:
        with self._lock:
            return self._public(self._job)

    def is_running(self) -> bool:
        with self._lock:
            return self._job is not None and self._job["state"] == "running"

    def cancel(self) -> dict[str, Any] | None:
        with self._lock:
            job = self._job
            if job is None or job["state"] != "running":
                return self._public(job)
            job["_cancel"] = True
            proc = job.get("_proc")
        if proc is not None and proc.poll() is None:
            _taskkill(proc.pid)
            try:
                proc.wait(timeout=4)
            except Exception:
                pass
        self._done.wait(timeout=4.0)
        with self._lock:
            return self._public(self._job)

    def wait(self, timeout: float | None = None) -> dict[str, Any] | None:
        """阻塞等待任务结束（测试/脚本用）。"""
        self._done.wait(timeout)
        return self.status()

    def shutdown(self) -> None:
        with self._lock:
            self._shutting_down = True
            job = self._job
            proc = job.get("_proc") if job else None
            if job is not None and job["state"] == "running":
                job["_cancel"] = True
        if proc is not None and proc.poll() is None:
            _taskkill(proc.pid)
            try:
                proc.wait(timeout=3)
            except Exception:
                pass
        self._done.wait(timeout=2.0)
