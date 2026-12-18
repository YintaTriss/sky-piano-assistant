# -*- coding: utf-8 -*-
"""转谱子进程：调用 m2s_skill.pipeline 跑完整链路，把进度/结果写成 JSONL 事件文件。

由 jobs.TranscriptionJobs 启动，父进程通过轮询事件文件获取进度；取消 = 杀掉本进程树。
"""
from __future__ import annotations

import json
import os
import shutil
import re
import sys
import time
import traceback
from pathlib import Path
from typing import Any

from . import paths


def _emit(event_path: str, event: dict[str, Any]) -> None:
    line = json.dumps(event, ensure_ascii=False, default=str)
    with open(event_path, "a", encoding="utf-8") as f:
        f.write(line + "\n")
        f.flush()


def classify_step(message: str, current: str | None = None) -> str:
    """把 m2s_skill.pipeline 的 on_step 文案映射到前端步骤条 stage。"""
    m = str(message or "")
    if m.strip() == "完成":
        return "done"
    if "已经是 MIDI" in m or "转换成光遇" in m or ("琴谱" in m and "迁移" not in m):
        return "sheet"
    if "转谱" in m:
        return "transcribe"
    if "导出图片" in m or "图片" in m:
        return "png"
    if any(k in m for k in ("下载", "视频", "音频", "音轨", "转码", "提取", "抽取", "m4a", "mp3", "wav")):
        return "audio"
    if current:
        return current
    return "audio"


def friendly_error_message(message: str) -> str:
    """把上游常见英文错误翻译成用户能看懂的中文；无法识别时原样返回。"""
    msg = str(message or "")
    low = msg.lower()
    if "413" in msg or "minutes long" in low or "limit is" in low or "audio file is" in low:
        dur = re.search(r"([0-9]+(?:\.[0-9]+)?)\s*minutes?\s+long", msg, re.IGNORECASE)
        lim = re.search(r"limit is\s*([0-9]+(?:\.[0-9]+)?)\s*minutes?", msg, re.IGNORECASE)
        if dur and lim:
            return "音频太长了：这段音频约 %s 分钟，超过了公共转谱服务的单次时长上限（%s 分钟）。" % (dur.group(1), lim.group(1))
        if dur:
            return "音频太长了：这段音频约 %s 分钟，超过了公共转谱服务的单次时长上限（约 15 分钟）。" % dur.group(1)
        if lim:
            return "音频太长了：超过了公共转谱服务的单次时长上限（%s 分钟）。" % lim.group(1)
        return "音频太长了，超过了公共转谱服务的单次时长上限（约 15 分钟）。"
    return msg


def build_hints(message: str) -> list[str]:
    msg = str(message or "")
    low = msg.lower()
    hints: list[str] = []
    if "413" in msg or "minutes long" in low or "limit is" in low or "audio file is" in low or "太长" in msg or "时长上限" in msg or "单次时长" in msg:
        hints.append("MuScriptor 公共转谱服务单次最多处理约 15 分钟的音频。这个视频/音频太长了：请换一个单曲版或较短的视频（≤15 分钟），或者把音频剪辑到 15 分钟以内后，用「选择本地文件」转换。")
    if "本地转谱" in msg or "basic pitch" in low or "onnxruntime" in low or "本地模型" in msg or "本地引擎" in msg:
        hints.append("本地转谱全部在本机完成，不需要联网。若反复失败：可关闭「始终使用本地转谱」改回云端（仅适用于 ≤15 分钟音频），或重新解压/安装完整软件包（本地转谱模型与运行时随包提供）。")
    if any(k in low for k in ("login", "sign in", "signin", "cookie", "登录", "会员", "私密", "private", "paywall", "premium")):
        hints.append("这个视频可能需要登录、会员或已受限。可以换一个公开链接，或自己导出音频后用「选择本地文件」转换。")
    if any(k in low for k in ("429", "too many", "rate limit", "限流", "繁忙", "503", "502", "service unavailable", "overloaded", "bad gateway", "busy")):
        hints.append("转谱服务（MuScriptor 公共接口）繁忙或被限流了，等几分钟再点一次重试。")
    if any(k in low for k in ("timed out", "timeout", "connection", "getaddrinfo", "network", "网络", "urlerror", "ssl", "proxy", "refused", "unreachable", "remote end closed", "connectionerror", "connecterror")):
        hints.append("网络连接失败，请检查网络后重试。转谱需要联网访问 muscriptor.kyutai.org。")
    if "unsupported url" in low or "不支持的" in msg or "无效的" in msg or "invalid url" in low:
        hints.append("这个链接暂时无法识别，试试换一个公开的视频链接，或直接把本地音频文件拖进来。")
    if "yt-dlp" in low or "yt_dlp" in low:
        hints.append("视频下载组件不可用，请确认软件完整解压/安装后重试。")
    if "ffmpeg" in low:
        hints.append("音频转码组件不可用，请确认软件完整解压/安装后重试。")
    if "muscriptor2sky" in low and ("没有找到" in msg or "modulenotfound" in low or "no module" in low):
        hints.append("琴谱转换组件缺失，请重新安装/解压完整的软件包。")
    if ("下载" in msg or "download" in low) and not hints:
        hints.append("视频下载失败：可能是平台限制、需要登录或链接失效。可以换一个公开链接，或自己导出音频后选择本地文件。")
    if ("超时" in msg or "timeout" in low) and len(hints) < 3:
        hints.append("请求超时了：公共转谱服务有时比较慢，可以稍后重试；长歌曲耗时 1–5 分钟属于正常。")
    if not hints:
        hints.append("可以检查输入后重试；如果一直失败，展开下方详情看看具体原因。")
    return hints[:3]


def _make_result(r: dict[str, Any], payload: dict[str, Any], t0: float) -> dict[str, Any]:
    info = r.get("info") or {}
    mel = info.get("melody") or {}
    st = info.get("stat") or {}
    out_path = str(r.get("out") or "")
    if not out_path:
        raise RuntimeError("转换结束但没有生成琴谱文件")
    out_name = os.path.basename(out_path)
    stem = os.path.splitext(out_name)[0]
    title = payload.get("name") or stem
    try:
        bpm = round(float(info.get("bpm", 0) or 0), 2)
    except Exception:
        bpm = 0.0
    try:
        pitch_level = int(info.get("pitch_level", payload.get("pitchLevel", 0)) or 0)
    except Exception:
        pitch_level = 0
    verify = r.get("verify")
    if not isinstance(verify, dict):
        verify = None
    stat = {str(k): (v if isinstance(v, (int, float, str, bool)) or v is None else str(v)) for k, v in st.items()} if isinstance(st, dict) else None
    png_paths = [str(p) for p in (r.get("png") or [])]
    result: dict[str, Any] = {
        "outPath": out_path,
        "outName": out_name,
        "outDir": os.path.dirname(out_path),
        "title": str(title),
        "pngPaths": png_paths,
        "pngSkipped": bool(r.get("png_skipped")),
        "preview": str(r.get("preview") or ""),
        "report": str(r.get("report") or ""),
        "songId": None,
        "elapsedS": float(r.get("elapsed_s") or round(time.time() - t0, 1)),
        "metrics": {
            "srcNotes": int(info.get("src", 0) or 0),
            "outNotes": int(len(r.get("notes") or [])),
            "transpose": int(info.get("transpose", 0) or 0),
            "bpm": bpm,
            "pitchLevel": pitch_level,
            "melodyKept": int(mel.get("kept", 0) or 0),
            "melodyTotal": int(mel.get("total", 0) or 0),
            "melodyRate": float(mel.get("rate", 0) or 0),
            "verify": verify,
            "stat": stat,
        },
    }
    tm = r.get("transcribe_meta") or {}
    if isinstance(tm, dict) and tm.get("engine") == "local":
        engine = "local"
        local_notes = tm.get("note_events")
    elif tm:
        engine = "cloud"
        local_notes = None
    else:
        engine = "midi"
        local_notes = None
    result["engine"] = engine
    result["metrics"]["engine"] = engine
    if local_notes is not None:
        try:
            result["metrics"]["localNotes"] = int(local_notes)
        except Exception:
            pass
    return result


def main(payload_path: str) -> int:
    try:
        payload = json.loads(Path(payload_path).read_text(encoding="utf-8"))
    except Exception as exc:  # pragma: no cover - 启动参数损坏
        sys.stderr.write("无法读取任务参数: %s\n" % exc)
        return 2

    event_path = str(payload.get("eventPath") or "")
    log_path = str(payload.get("logPath") or "")
    if log_path:
        try:
            log_fh = open(log_path, "a", encoding="utf-8", buffering=1, errors="replace")
            sys.stdout = log_fh
            sys.stderr = log_fh
        except Exception:
            pass

    def emit(event: dict[str, Any]) -> None:
        try:
            _emit(event_path, event)
        except Exception:
            pass

    t0 = time.time()
    last_stage = "prepare"
    emit({"type": "stage", "stage": "prepare", "message": "正在准备转谱…"})
    try:
        from m2s_skill import pipeline
    except Exception as exc:
        emit({"type": "error", "message": friendly_error_message("转谱组件加载失败：" + str(exc)), "rawMessage": str(exc), "kind": type(exc).__name__, "detail": traceback.format_exc(), "hints": build_hints(str(exc))})
        return 1
    try:
        from . import local_transcribe as LT
    except Exception:  # pragma: no cover - 理论上随包提供
        LT = None  # type: ignore

    always_local = bool(payload.get("alwaysLocal"))

    def on_step(msg: Any) -> None:
        nonlocal last_stage
        text = str(msg)
        stage = classify_step(text, last_stage)
        last_stage = stage
        emit({"type": "stage", "stage": stage, "message": text})

    def on_progress(done: Any, total: Any, msg: Any = "") -> None:
        nonlocal last_stage
        if last_stage != "transcribe":
            last_stage = "transcribe"
            emit({"type": "stage", "stage": "transcribe", "message": "正在转谱（音频 → MIDI）…"})
        try:
            d = int(done or 0)
        except Exception:
            d = 0
        try:
            t = int(total or 0)
        except Exception:
            t = 0
        emit({"type": "progress", "done": max(0, d), "total": max(0, t), "message": str(msg or "")})

    def on_log(msg: Any) -> None:
        emit({"type": "log", "message": str(msg)})

    def _local_run(audio: str, intro_message: str, duration_s: float | None):
        """跑本地 Basic Pitch 转谱并返回 (midi_bytes, meta) 供 pipeline.run 继续做琴谱。"""
        nonlocal last_stage
        if LT is None:
            raise RuntimeError("本地转谱组件加载失败")
        last_stage = "transcribe"
        emit({"type": "stage", "stage": "transcribe", "message": intro_message})
        emit({"type": "log", "message": "[engine] " + intro_message})
        if duration_s is not None:
            emit({"type": "log", "message": "[engine] audio duration %.1f min; engine=local (basic-pitch-onnx)" % (duration_s / 60.0)})
        def _local_progress(done: Any, total: Any, msg: Any = "") -> None:
            try:
                d = int(done or 0)
            except Exception:
                d = 0
            try:
                t = int(total or 0)
            except Exception:
                t = 0
            emit({"type": "progress", "done": max(0, d), "total": max(0, t), "message": str(msg or "")})
        try:
            res = LT.transcribe_local(audio, on_progress=_local_progress, on_log=lambda m: emit({"type": "log", "message": str(m)}))
        except LT.LocalTranscribeError as exc:
            raise LT.LocalTranscribeError("本地转谱失败：" + str(exc))
        except Exception as exc:
            raise LT.LocalTranscribeError("本地转谱失败：" + (str(exc) or type(exc).__name__))
        meta = {
            "engine": "local",
            "model": res.get("model") or "basic-pitch-onnx",
            "note_events": res.get("note_events"),
            "duration_s": res.get("duration_s"),
            "elapsed_s": res.get("elapsed_s"),
        }
        emit({"type": "log", "message": "[engine] local transcription done: %s notes in %ss" % (res.get("note_events"), res.get("elapsed_s"))})
        return res["midi_bytes"], meta

    # 冻结包内 sys.executable 是本软件 exe，不能再用 `python -m yt_dlp`；
    # 改为同一 exe 的 --run-ytdlp 子命令（由 app.py 分派给打包进来的 yt-dlp）。
    if paths.is_frozen():
        try:
            import m2s_skill.fetch as _m2s_fetch
            def _frozen_ytdlp_cmd():
                return [sys.executable, "--run-ytdlp"]
            _m2s_fetch._ytdlp_cmd = _frozen_ytdlp_cmd
            try:
                pipeline.F._ytdlp_cmd = _frozen_ytdlp_cmd
            except Exception:
                pass
            emit({"type": "log", "message": "[engine] frozen mode: yt-dlp via `%s --run-ytdlp`" % os.path.basename(sys.executable)})
        except Exception as exc:
            emit({"type": "log", "message": "[engine] patch yt-dlp comd failed: %s" % exc})

    original_transcribe = pipeline.T.transcribe

    def routed_transcribe(audio: str, instruments: Any = None, on_progress: Any = None, **kwargs: Any):
        """引擎路由：始终本地 / 超过 15 分钟自动本地 / 其余云端（云端 413 时回退本地）。"""
        if LT is None:
            return original_transcribe(audio, instruments=instruments, on_progress=on_progress)
        status = LT.local_engine_status()
        duration_s = LT.probe_duration_seconds(audio)
        if duration_s is not None:
            emit({"type": "log", "message": "[engine] probed duration %.1f s" % duration_s})
        decision = LT.choose_engine(duration_s, always_local=always_local)
        if decision == "local":
            if not status.get("available"):
                raise LT.LocalTranscribeError("需要本地转谱，但本地转谱组件不可用：" + (status.get("reason") or "未知原因"))
            if always_local:
                msg = "已开启「始终使用本地转谱」，正在本机转谱（不会上传云端）…"
            else:
                mins = ("%.1f" % (duration_s / 60.0)) if duration_s else "?"
                msg = "音频约 %s 分钟，超过云端转谱 15 分钟上限，自动改用本地转谱（本机处理，不会上传云端）…" % mins
            return _local_run(audio, msg, duration_s)
        try:
            return original_transcribe(audio, instruments=instruments, on_progress=on_progress)
        except Exception as exc:
            if LT.is_cloud_too_long_error(str(exc)) and status.get("available"):
                emit({"type": "log", "message": "[engine] cloud rejected as too long; falling back to local"})
                return _local_run(audio, "云端转谱提示音频过长，自动改用本地转谱（本机处理，不会上传云端）…", duration_s)
            raise

    arrangement_mode = str(payload.get("arrangement") or "off").strip().lower()
    if arrangement_mode in ("auto_chord", "continuous_high", "instrumental_auto_chord", "instrumental_continuous_high", "hybrid_high", "instrumental_hybrid_high"):
        # 人声优先编曲：本机 Demucs 分轨 -> Basic Pitch 各轨提取 -> 自动和弦/连续高音编排；不走上行云端。
        from . import arrangement as ARR
        import tempfile as _tempfile
        from m2s_skill import fetch as _fetch
        _tmp = _tempfile.mkdtemp(prefix="sky-arrange-src-")
        _clip_info = ""
        try:
            emit({"type": "stage", "stage": "prepare", "message": "正在获取音频（人声优先编曲）…"})
            # 网络偶发被代理/防火墙临时拒绝（WinError 10013）时自动重试，避免一次抖动就整任务失败。
            _audio_try = 0
            while True:
                _audio_try += 1
                try:
                    audio = _fetch.prepare_audio(payload.get("source") or "", _tmp, on_log=on_log, on_note=lambda m: on_step(m))
                    break
                except Exception as _dl_exc:
                    _dl_txt = str(_dl_exc)
                    _transient = any(_kw in _dl_txt for _kw in ("10013", "WinError 10013", "ConnectionReset", "Connection reset", "RemoteDisconnected", "timed out", "Timeout", "Temporary failure", "getaddrinfo failed", "10054"))
                    if _transient and _audio_try < 3:
                        emit({"type": "log", "message": "[network] 获取音频时网络暂时失败，%d 秒后自动重试（第 %d/3 次）…" % (2 * _audio_try, _audio_try + 1)})
                        on_step("网络连接暂时被拒绝，正在自动重试（第 %d/3 次）…" % (_audio_try + 1))
                        time.sleep(2.0 * _audio_try)
                        continue
                    if "10013" in _dl_txt or "WinError 10013" in _dl_txt:
                        raise RuntimeError("获取音频失败：网络连接被系统、防火墙或代理软件暂时拒绝（WinError 10013）。已自动重试 3 次。请检查代理/VPN 是否开启或切换节点，稍后再试；也可以先把视频音频下载成 mp3/本地文件，选择本地文件导入扒谱。原始错误：%s" % _dl_txt[-500:])
                    raise
            out_base = payload.get("outDir") or str(paths.default_output_dir())
            # 长歌单/循环纯享合集保护：用内置 ffmpeg 探测时长并支持自动裁剪单曲片段（不依赖 soundfile）。
            try:
                import re as _re, shutil as _shutil, subprocess as _sp
                def _ffmpeg_exe():
                    try:
                        import imageio_ffmpeg as _iff
                        return _iff.get_ffmpeg_exe()
                    except Exception:
                        return _shutil.which("ffmpeg") or "ffmpeg"
                def _probe_audio_duration(_path):
                    _cmd = [_ffmpeg_exe(), "-hide_banner", "-i", str(_path)]
                    _pr = _sp.run(_cmd, stdout=_sp.PIPE, stderr=_sp.PIPE, timeout=25, creationflags=getattr(_sp, "CREATE_NO_WINDOW", 0))
                    _txt = (_pr.stderr or b"").decode("utf-8", errors="replace")
                    _m = _re.search(r"Duration: (\d+):(\d+):(\d+(?:\.\d+)?)", _txt)
                    if _m: return int(_m.group(1)) * 3600 + int(_m.group(2)) * 60 + float(_m.group(3))
                    return None
                _dur_s = _probe_audio_duration(audio)
                _clip_info = ""
                if _dur_s and _dur_s > 12.0 * 60.0:
                    _cust_s = payload.get("clipStartMs"); _cust_e = payload.get("clipEndMs")
                    if _cust_s is not None or _cust_e is not None:
                        try:
                            _ff = _ffmpeg_exe()
                            _start_s = max(0.0, (float(_cust_s) if _cust_s is not None else 0.0) / 1000.0)
                            _end_s = min(float(_dur_s), (float(_cust_e) if _cust_e is not None else (_start_s + 250.0)) / 1000.0)
                            if _end_s - _start_s < 10.0: raise RuntimeError("结束时间必须比开始时间至少晚 10 秒")
                            if _start_s >= float(_dur_s) - 5.0: raise RuntimeError("开始时间超出了音频总时长")
                            _target_s = _end_s - _start_s
                            _clip_path = str(Path(str(audio)).with_name("auto_clip_single.wav"))
                            _cp = _sp.run([_ff, "-hide_banner", "-loglevel", "error", "-y", "-ss", "%.3f" % _start_s, "-t", "%.3f" % _target_s, "-i", str(audio), "-vn", "-ac", "2", "-ar", "44100", "-c:a", "pcm_s16le", _clip_path], stdout=_sp.PIPE, stderr=_sp.PIPE, timeout=180, creationflags=getattr(_sp, "CREATE_NO_WINDOW", 0))
                            if _cp.returncode != 0 or not os.path.isfile(_clip_path) or os.path.getsize(_clip_path) < 4096: raise RuntimeError("ffmpeg 裁剪失败：" + (_cp.stderr or b"").decode("utf-8", errors="replace")[-300:])
                            audio = _clip_path
                            def _fmt_ts(_s):
                                _s = int(round(_s)); return "%02d:%02d" % (_s // 60, _s % 60)
                            _clip_info = "超长音频按指定时间段裁剪：原 %s（%.1f 分钟）→ 截取 %s–%s 的 %s 片段重新编曲（超长视频，串烧目前扒谱效果无法保证）" % (_fmt_ts(_dur_s), _dur_s / 60.0, _fmt_ts(_start_s), _fmt_ts(_end_s), _fmt_ts(_target_s))
                            emit({"type": "log", "message": "[arrange] " + _clip_info})
                        except Exception as clip_exc:
                            raise RuntimeError("按指定时间段裁剪超长音频失败：%s。请检查填写的时间范围（超长视频，串烧目前扒谱效果无法保证）。" % clip_exc)
                    elif bool(payload.get("allowLongArrangement")):
                        _clip_info = "超长音频：按你的选择整段编曲（约 %.1f 分钟；超长视频，串烧目前扒谱效果无法保证）" % (_dur_s / 60.0)
                        emit({"type": "log", "message": "[arrange] " + _clip_info})
                    elif bool(payload.get("autoClipLong")):
                        on_step("正在把超长音频剪成单曲片段…")
                        try:
                            _ff = _ffmpeg_exe()
                            # 先做旋律重复周期检测（色度自相似度）：单曲循环则截取一个完整周期。
                            _loop = {}
                            try:
                                from . import loop_detect as _LD
                                _loop = _LD.detect_loop_period(str(audio))
                                emit({"type": "log", "message": "[arrange] 旋律循环检测：%s" % ("周期约 %.1f 秒，自相似度 %.2f" % (float(_loop.get("period_s") or 0.0), float(_loop.get("score") or 0.0)) if _loop.get("detected") else str(_loop.get("reason") or "未检测到"))})
                            except Exception as _le:
                                _loop = {"detected": False, "reason": str(_le)}
                            _lfmt = lambda _s: "%02d:%02d" % (int(round(max(0.0, _s))) // 60, int(round(max(0.0, _s))) % 60)
                            if _loop.get("detected") and _loop.get("period_s"):
                                _start_s = float(_loop.get("start_s") or 0.0); _target_s = min(float(_loop["period_s"]), max(10.0, _dur_s - _start_s))
                                _loop_reason = "检测到单曲循环：旋律/和声重复周期约 %s（自相似度 %.2f），已按一个完整循环截取" % (_lfmt(float(_loop["period_s"])), float(_loop.get("score") or 0.0))
                            else:
                                # 未检测到稳定的单曲重复：退回静默前奏检测，仅截取开头约4分10秒，并明确标记低置信度。
                                _sd = _sp.run([_ff, "-hide_banner", "-nostats", "-ss", "0", "-t", "90", "-i", str(audio), "-af", "silencedetect=noise=-38dB:d=1.0", "-f", "null", "-"], stdout=_sp.PIPE, stderr=_sp.PIPE, timeout=40, creationflags=getattr(_sp, "CREATE_NO_WINDOW", 0))
                                _stxt = (_sd.stderr or b"").decode("utf-8", errors="replace")
                                _ends = _re.findall(r"silence_end: ([0-9.]+)", _stxt)
                                _start_s = float(_ends[0]) if _ends else 0.0
                                if _start_s < 0.2 or _start_s > 35.0: _start_s = 0.0
                                _target_s = min(250.0, max(30.0, _dur_s - _start_s))
                                if _dur_s - _start_s < 30.0: _start_s = 0.0; _target_s = min(250.0, _dur_s)
                                _loop_reason = "未检测到明显单曲循环（%s）；可能是多曲歌单/串烧，仅截取开头约 %s，很可能不是目标歌（效果无法保证）" % (str(_loop.get("reason") or "相似度不足"), _lfmt(_target_s))
                            _clip_path = str(Path(str(audio)).with_name("auto_clip_single.wav"))
                            _cp = _sp.run([_ff, "-hide_banner", "-loglevel", "error", "-y", "-ss", "%.3f" % _start_s, "-t", "%.3f" % _target_s, "-i", str(audio), "-vn", "-ac", "2", "-ar", "44100", "-c:a", "pcm_s16le", _clip_path], stdout=_sp.PIPE, stderr=_sp.PIPE, timeout=120, creationflags=getattr(_sp, "CREATE_NO_WINDOW", 0))
                            if _cp.returncode != 0 or not os.path.isfile(_clip_path) or os.path.getsize(_clip_path) < 4096:
                                raise RuntimeError("ffmpeg 裁剪失败：" + (_cp.stderr or b"").decode("utf-8", errors="replace")[-300:])
                            audio = _clip_path
                            def _fmt_ts(_s):
                                _s = int(round(_s)); return "%02d:%02d" % (_s // 60, _s % 60)
                            _clip_info = "超长音频自动裁剪：原 %s（%.1f 分钟）→ 截取 %s–%s 的 %s 片段重新编曲；%s。如需指定片段请在长音频弹窗填写起止时间，或手动剪出单首 3–6 分钟后再导入（超长视频，串烧目前扒谱效果无法保证）" % (_fmt_ts(_dur_s), _dur_s / 60.0, _fmt_ts(_start_s), _fmt_ts(_start_s + _target_s), _fmt_ts(_target_s), _loop_reason)
                            emit({"type": "log", "message": "[arrange] " + _clip_info})
                        except Exception as clip_exc:
                            raise RuntimeError("自动裁剪超长音频失败：%s。请手动剪出单首 3–6 分钟片段后再试（超长视频，串烧目前扒谱效果无法保证）。" % clip_exc)
                    else:
                        _emsg = "检测到音频约 %.1f 分钟，超过单曲建议时长 12 分钟。可以点下方“让软件帮我剪成单曲”自动截取一段再扒谱，或手动剪出单首 3–6 分钟片段；也可以选择仍然整段继续。（超长视频，串烧目前扒谱效果无法保证）" % (_dur_s / 60.0)
                        emit({"type": "error", "message": _emsg, "rawMessage": _emsg, "kind": "LongAudioError", "detail": "", "hints": ["单曲循环很久：建议让软件自动剪出单曲片段，效果通常较好。", "串烧/纯享歌单：软件只能截取其中一段，效果无法保证；建议手动剪出你要扒的那一首。"], "code": "LONG_AUDIO", "durationMs": int(_dur_s * 1000)})
                        return 1
            except Exception:
                raise
            _arr_name = payload.get("name") or ("长音频单曲片段" if _clip_info else None)
            r = ARR.arrange_song(str(audio), out_dir=out_base, name=_arr_name, author=str(payload.get("author") or ""), transcribed=str(payload.get("transcribed") or ""), mode=arrangement_mode, density=str(payload.get("arrangementDensity") or "balanced"), melody_only=bool(payload.get("vocalClean")), on_stage=on_step, on_progress=on_progress, on_log=on_log)
        finally:
            try: shutil.rmtree(_tmp, ignore_errors=True)
            except Exception: pass
        result = _make_result(r, payload, t0)
        result["title"] = os.path.splitext(os.path.basename(str(r.get("out") or "")))[0]
        result["engine"] = "vocal-first"
        result["metrics"]["engine"] = "vocal-first"
        result["report"] = str(r.get("report") or "")
        result["arrangement"] = r.get("arrangement") or {}
        if _clip_info:
            result["report"] = str(result.get("report") or "").rstrip() + "\n" + _clip_info
            try: result.setdefault("metrics", {})["autoClip"] = _clip_info
            except Exception: pass
        emit({"type": "stage", "stage": "done", "message": "完成"})
        emit({"type": "result", "result": result})
        return 0

    # 让 m2s_skill.pipeline.run 在「音频 -> MIDI」这一步走我们的路由；其余链路原样复用
    pipeline.T.transcribe = routed_transcribe

    try:
        r = pipeline.run(
            payload.get("source") or "",
            out_dir=payload.get("outDir") or None,
            name=payload.get("name") or None,
            author=payload.get("author") or None,
            transcribed=payload.get("transcribed") or None,
            pitch_level=int(payload.get("pitchLevel", 0) or 0),
            max_poly=int(payload.get("maxPoly", 0) or 0),
            grid=float(payload.get("grid", 0.25) or 0.25),
            instruments=payload.get("instruments") or None,
            on_step=on_step,
            on_progress=on_progress,
            on_log=on_log,
            png=bool(payload.get("png")),
            png_mode=payload.get("pngMode") or "keys",
            png_light=bool(payload.get("pngLight")),
            png_max_rows=int(payload.get("pngMaxRows", 8) if payload.get("pngMaxRows") is not None else 8),
            preview=bool(payload.get("preview")),
        )
        result = _make_result(r, payload, t0)
        try:
            result["report"] = pipeline.format_report(r)
        except Exception:
            result["report"] = ""
        try:
            eng = result.get("engine")
            if eng == "local":
                result["report"] = result["report"].rstrip() + "\n转谱引擎：本地 Basic Pitch（本机转谱，音频未上传云端）"
            elif eng == "cloud":
                result["report"] = result["report"].rstrip() + "\n转谱引擎：云端 MuScriptor 公共转谱服务"
            elif eng == "midi":
                result["report"] = result["report"].rstrip() + "\n转谱引擎：输入已是 MIDI（跳过转谱）"
        except Exception:
            pass
    except Exception as exc:
        detail = traceback.format_exc()
        try:
            sys.stderr.write(detail + "\n")
        except Exception:
            pass
        message = str(exc) or type(exc).__name__
        emit({"type": "error", "message": friendly_error_message(message), "rawMessage": message, "kind": type(exc).__name__, "detail": detail, "hints": build_hints(message)})
        return 1
    except SystemExit as exc:  # pragma: no cover
        emit({"type": "error", "message": "转谱进程提前退出（code=%s）" % getattr(exc, "code", "?"), "kind": "SystemExit", "detail": "", "hints": build_hints("")})
        return 1

    emit({"type": "stage", "stage": "done", "message": "完成"})
    emit({"type": "result", "result": result})
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1] if len(sys.argv) > 1 else ""))
