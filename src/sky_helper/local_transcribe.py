# -*- coding: utf-8 -*-
"""本地音频 → MIDI：Basic Pitch（Spotify，Apache-2.0）ONNX 模型的轻量封装。

为什么单独实现：
- 官方 basic-pitch 包在 Windows + Python 3.11+ 会强依赖 tensorflow<2.15.1，且带
  librosa/numba/scikit-learn/mir_eval 等重依赖，难以装进 PyInstaller 便携包；
- 它的 ONNX 模型本体只有 230 KB，推理只需 onnxruntime + numpy；音频解码复用
  已内置的 ffmpeg；后处理只依赖 numpy/scipy/pretty_midi。

本文件中的模型推理与音符解码逻辑移植自 Spotify basic-pitch 0.4.0 的
basic_pitch/inference.py 与 basic_pitch/note_creation.py（Apache License 2.0；
许可与 NOTICE 见项目 licenses/basic_pitch/，模型文件见 assets/models/basic_pitch/nmp.onnx）。
为了轻量运行，做了这些调整：
- 用 ffmpeg + wave 读取并重采样到 22050Hz 单声道，替代 librosa.load；
- 不做 sonify（试听合成）与 pitch bend；
- 批处理多个 2 秒窗口（batch=8）提升 CPU 推理速度；
- 省略镜像环境不需要的依赖（tensorflow/librosa/numba/mir_eval/resampy）。
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
import time
import wave
from pathlib import Path
from typing import Any, Callable, Optional

from . import paths

# ---- Basic Pitch 常量（与上游 constants.py 一致） ----
AUDIO_SAMPLE_RATE = 22050
FFT_HOP = 256
AUDIO_WINDOW_LENGTH = 2
AUDIO_N_SAMPLES = AUDIO_SAMPLE_RATE * AUDIO_WINDOW_LENGTH - FFT_HOP  # 43844
ANNOTATIONS_FPS = AUDIO_SAMPLE_RATE // FFT_HOP  # 86
ANNOTATION_HOP = 1.0 / ANNOTATIONS_FPS
ANNOT_N_FRAMES = ANNOTATIONS_FPS * AUDIO_WINDOW_LENGTH  # 172
ANNOTATIONS_N_SEMITONES = 88
ANNOTATIONS_BASE_FREQUENCY = 27.5
CONTOURS_BINS_PER_SEMITONE = 3
N_FREQ_BINS_CONTOURS = ANNOTATIONS_N_SEMITONES * CONTOURS_BINS_PER_SEMITONE
N_FREQ_BINS_NOTES = ANNOTATIONS_N_SEMITONES
MIDI_OFFSET = 21
MAX_FREQ_IDX = 87
N_OVERLAPPING_FRAMES = 30

# 云端 MuScriptor 公共服务的时长上限（15 分钟）；超过则自动走本地转谱
CLOUD_DURATION_LIMIT_S = 15 * 60.0

ENGINE_ID = "basic-pitch-onnx"
ENGINE_LABEL = "本地 Basic Pitch（Basic Pitch ONNX，本机转谱）"


class LocalTranscribeError(RuntimeError):
    """本地转谱失败（组件缺失 / 解码失败 / 模型推理失败）。"""


# --------------------------------------------------------------------------- 组件状态
def model_path() -> Path:
    return paths.resource_dir() / "assets" / "models" / "basic_pitch" / "nmp.onnx"


def _find_ffmpeg() -> str | None:
    try:
        from m2s_skill import ffmpeg as FF
        p = FF.find_ffmpeg()
        if p and os.path.isfile(p):
            return p
    except Exception:
        pass
    try:
        import imageio_ffmpeg
        p = imageio_ffmpeg.get_ffmpeg_exe()
        if p and os.path.isfile(p):
            return p
    except Exception:
        pass
    return shutil.which("ffmpeg")


def local_engine_status() -> dict[str, Any]:
    """检查本地转谱是否可用；任何缺失都不抛异常，返回原因给 UI/错误提示。"""
    reasons: list[str] = []
    mp = model_path()
    if not mp.is_file():
        reasons.append("缺少本地模型文件 %s" % mp)
    try:
        import numpy  # noqa: F401
    except Exception as exc:
        reasons.append("缺少 numpy（%s）" % exc)
    try:
        import scipy.signal  # noqa: F401
    except Exception as exc:
        reasons.append("缺少 scipy（%s）" % exc)
    try:
        import pretty_midi  # noqa: F401
    except Exception as exc:
        reasons.append("缺少 pretty_midi（%s）" % exc)
    try:
        import onnxruntime  # noqa: F401
    except Exception as exc:
        reasons.append("缺少 onnxruntime（%s）" % exc)
    try:
        if not _find_ffmpeg():
            reasons.append("缺少 ffmpeg")
    except Exception:
        reasons.append("缺少 ffmpeg")
    return {
        "available": len(reasons) == 0,
        "engine": ENGINE_ID,
        "label": ENGINE_LABEL,
        "model": str(mp),
        "reason": "；".join(reasons) if reasons else "",
        "cloudLimitMinutes": 15,
    }


# --------------------------------------------------------------------------- 时长/错误识别
_DURATION_RE = re.compile(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)")
_LONG_ERR_RE = re.compile(r"(?:HTTP\s*413|audio file is\s*[0-9.]+\s*minutes?\s+long|limit is\s*[0-9.]+\s*minutes?|too long|时长上限|音频太长)", re.IGNORECASE)


def probe_duration_seconds(audio_path: str | os.PathLike[str]) -> float | None:
    """用 ffmpeg 读取媒体时长（秒）；失败返回 None。"""
    exe = _find_ffmpeg()
    if not exe:
        return None
    try:
        p = subprocess.run(
            [exe, "-hide_banner", "-i", str(audio_path)],
            capture_output=True, timeout=30, encoding="utf-8", errors="replace",
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0,
        )
        text = (p.stderr or "") + "\n" + (p.stdout or "")
        m = _DURATION_RE.search(text)
        if not m:
            return None
        return int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))
    except Exception:
        return None


def is_cloud_too_long_error(message: Any) -> bool:
    """云端错误是否属于「音频超过 15 分钟上限」（HTTP 413 / minutes long）。"""
    return bool(_LONG_ERR_RE.search(str(message or "")))


def choose_engine(duration_s: float | None, always_local: bool = False) -> str:
    """路由决策（纯函数，便于单测）。

    - always_local=True → 始终 local；
    - 否则音频时长超过 15 分钟（>900s）→ local（自动）；
    - 其余 → cloud；时长未知也先走 cloud（若云端返回 413 长音频错误，worker 会再回退 local）。
    """
    if always_local:
        return "local"
    if duration_s is not None and float(duration_s) > CLOUD_DURATION_LIMIT_S:
        return "local"
    return "cloud"


# --------------------------------------------------------------------------- 音频解码
def _decode_to_wav(audio_path: str, wav_path: str) -> None:
    exe = _find_ffmpeg()
    if not exe:
        raise LocalTranscribeError("本地转谱需要 ffmpeg，但未找到可用的 ffmpeg")
    cmd = [exe, "-hide_banner", "-loglevel", "error", "-y", "-i", audio_path, "-vn",
           "-ac", "1", "-ar", str(AUDIO_SAMPLE_RATE), "-sample_fmt", "s16", wav_path]
    p = subprocess.run(
        cmd, capture_output=True, timeout=1800, encoding="utf-8", errors="replace",
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0,
    )
    if p.returncode != 0 or not os.path.isfile(wav_path):
        tail = ((p.stderr or "") + (p.stdout or ""))[-600:]
        raise LocalTranscribeError("音频解码失败（ffmpeg 返回 %s）：%s" % (p.returncode, tail.strip()))


def _read_wav_float32(wav_path: str):
    import numpy as np
    with wave.open(wav_path, "rb") as wf:
        n_channels = wf.getnchannels()
        sampwidth = wf.getsampwidth()
        n_frames = wf.getnframes()
        raw = wf.readframes(n_frames)
    if sampwidth != 2:
        raise LocalTranscribeError("内部解码格式异常（sample width=%s）" % sampwidth)
    data = np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0
    if n_channels > 1:
        data = data.reshape(-1, n_channels).mean(axis=1)
    return np.ascontiguousarray(data, dtype=np.float32)


# --------------------------------------------------------------------------- 模型推理
def _build_windows(audio, overlap_len: int, hop_size: int):
    """按 Basic Pitch 规范把音频切成 2 秒窗口（与官方 get_audio_input/window_audio_file 等价）。"""
    import numpy as np
    original_length = int(audio.shape[0])
    padded = np.concatenate([np.zeros(int(overlap_len / 2), dtype=np.float32), audio])
    windows = []
    for i in range(0, padded.shape[0], hop_size):
        w = padded[i:i + AUDIO_N_SAMPLES]
        if w.shape[0] < AUDIO_N_SAMPLES:
            w = np.pad(w, (0, AUDIO_N_SAMPLES - w.shape[0]))
        windows.append(w.astype(np.float32))
    return windows, original_length


def _unwrap_output(output, audio_original_length: int, n_overlapping_frames: int):
    """移植自 basic_pitch.inference.unwrap_output。"""
    import numpy as np
    if output.ndim != 3:
        return None
    n_olap = int(0.5 * n_overlapping_frames)
    if n_olap > 0:
        output = output[:, n_olap:-n_olap, :]
    n_output_frames_original = int(np.floor(audio_original_length * (ANNOTATIONS_FPS / AUDIO_SAMPLE_RATE)))
    unwrapped = output.reshape(output.shape[0] * output.shape[1], output.shape[2])
    return unwrapped[:n_output_frames_original, :]


def run_model(audio, batch_size: int = 8, on_progress: Callable[[int, int, str], None] | None = None, on_log: Callable[[str], None] | None = None):
    """对 float32 单声道 22050Hz 音频跑 Basic Pitch ONNX，返回 {"note","onset","contour"} 激活矩阵。"""
    import numpy as np
    import onnxruntime as ort

    mp = model_path()
    if not mp.is_file():
        raise LocalTranscribeError("缺少本地转谱模型文件：%s" % mp)
    overlap_len = N_OVERLAPPING_FRAMES * FFT_HOP
    hop_size = AUDIO_N_SAMPLES - overlap_len
    windows, original_length = _build_windows(audio, overlap_len, hop_size)
    total = len(windows)
    if total == 0:
        raise LocalTranscribeError("音频为空，无法转谱")
    if on_log:
        on_log("[local] Basic Pitch ONNX: audio=%.1fs windows=%d batch=%d" % (original_length / AUDIO_SAMPLE_RATE, total, batch_size))
    so = ort.SessionOptions()
    try:
        so.intra_op_num_threads = max(1, min(8, (os.cpu_count() or 4)))
    except Exception:
        pass
    session = ort.InferenceSession(str(mp), sess_options=so, providers=["CPUExecutionProvider"])
    in_name = session.get_inputs()[0].name
    out_names = ["StatefulPartitionedCall:1", "StatefulPartitionedCall:2", "StatefulPartitionedCall:0"]
    out_keys = ("note", "onset", "contour")
    collected: dict[str, list[Any]] = {k: [] for k in out_keys}
    t0 = time.time()
    done = 0
    while done < total:
        chunk = windows[done:done + max(1, int(batch_size))]
        x = np.expand_dims(np.stack(chunk, axis=0), axis=-1).astype(np.float32)
        ys = session.run(out_names, {in_name: x})
        got = int(ys[0].shape[0])
        for k, v in zip(out_keys, ys):
            collected[k].append(v)
        done += got
        if on_progress:
            try:
                on_progress(done, total, "本地转谱中 %d/%d" % (done, total))
            except Exception:
                pass
    if on_log:
        on_log("[local] inference done in %.2fs" % (time.time() - t0))
    unwrapped: dict[str, Any] = {}
    for k in out_keys:
        arr = np.concatenate(collected[k], axis=0)
        unwrapped[k] = _unwrap_output(arr, original_length, N_OVERLAPPING_FRAMES)
    return unwrapped


# --------------------------------------------------------------------------- 后处理（移植自 basic_pitch.note_creation）
def _hz_to_midi(hz):
    import numpy as np
    return 69.0 + 12.0 * np.log2(np.asarray(hz, dtype=np.float64) / 440.0)


def _model_frames_to_time(n_frames: int):
    import numpy as np
    original_times = np.arange(n_frames) * (FFT_HOP / AUDIO_SAMPLE_RATE)
    window_numbers = np.floor(np.arange(n_frames) / ANNOT_N_FRAMES)
    window_offset = (FFT_HOP / AUDIO_SAMPLE_RATE) * (ANNOT_N_FRAMES - (AUDIO_N_SAMPLES / FFT_HOP)) + 0.0018
    return original_times - (window_offset * window_numbers)


def _get_infered_onsets(onsets, frames, n_diff: int = 2):
    import numpy as np
    diffs = []
    for n in range(1, n_diff + 1):
        frames_appended = np.concatenate([np.zeros((n, frames.shape[1])), frames])
        diffs.append(frames_appended[n:, :] - frames_appended[:-n, :])
    frame_diff = np.min(diffs, axis=0)
    frame_diff[frame_diff < 0] = 0
    frame_diff[:n_diff, :] = 0
    mx = float(np.max(frame_diff)) if frame_diff.size else 0.0
    if mx > 0:
        frame_diff = np.max(onsets) * frame_diff / mx
    return np.max([onsets, frame_diff], axis=0)


def output_to_notes_polyphonic(frames, onsets, onset_thresh: float, frame_thresh: float, min_note_len: int, infer_onsets: bool, melodia_trick: bool = True, energy_tol: int = 11):
    """移植自 basic_pitch.note_creation.output_to_notes_polyphonic（max/min freq 固定为 None）。"""
    import numpy as np
    import scipy.signal
    n_frames = frames.shape[0]
    if infer_onsets:
        onsets = _get_infered_onsets(onsets, frames)
    peak_thresh_mat = np.zeros(onsets.shape)
    peaks = scipy.signal.argrelmax(onsets, axis=0)
    peak_thresh_mat[peaks] = onsets[peaks]
    onset_idx = np.where(peak_thresh_mat >= onset_thresh)
    onset_time_idx = onset_idx[0][::-1]
    onset_freq_idx = onset_idx[1][::-1]
    remaining_energy = np.zeros(frames.shape)
    remaining_energy[:, :] = frames[:, :]
    note_events: list[tuple[int, int, int, float]] = []
    for note_start_idx, freq_idx in zip(onset_time_idx, onset_freq_idx):
        if note_start_idx >= n_frames - 1:
            continue
        i = note_start_idx + 1
        k = 0
        while i < n_frames - 1 and k < energy_tol:
            if remaining_energy[i, freq_idx] < frame_thresh:
                k += 1
            else:
                k = 0
            i += 1
        i -= k
        if i - note_start_idx <= min_note_len:
            continue
        remaining_energy[note_start_idx:i, freq_idx] = 0
        if freq_idx < MAX_FREQ_IDX:
            remaining_energy[note_start_idx:i, freq_idx + 1] = 0
        if freq_idx > 0:
            remaining_energy[note_start_idx:i, freq_idx - 1] = 0
        amplitude = float(np.mean(frames[note_start_idx:i, freq_idx]))
        note_events.append((int(note_start_idx), int(i), int(freq_idx) + MIDI_OFFSET, amplitude))
    if melodia_trick:
        energy_shape = remaining_energy.shape
        while np.max(remaining_energy) > frame_thresh:
            i_mid, freq_idx = np.unravel_index(np.argmax(remaining_energy), energy_shape)
            remaining_energy[i_mid, freq_idx] = 0
            i = i_mid + 1
            k = 0
            while i < n_frames - 1 and k < energy_tol:
                if remaining_energy[i, freq_idx] < frame_thresh:
                    k += 1
                else:
                    k = 0
                remaining_energy[i, freq_idx] = 0
                if freq_idx < MAX_FREQ_IDX:
                    remaining_energy[i, freq_idx + 1] = 0
                if freq_idx > 0:
                    remaining_energy[i, freq_idx - 1] = 0
                i += 1
            i_end = i - 1 - k
            i = i_mid - 1
            k = 0
            while i > 0 and k < energy_tol:
                if remaining_energy[i, freq_idx] < frame_thresh:
                    k += 1
                else:
                    k = 0
                remaining_energy[i, freq_idx] = 0
                if freq_idx < MAX_FREQ_IDX:
                    remaining_energy[i, freq_idx + 1] = 0
                if freq_idx > 0:
                    remaining_energy[i, freq_idx - 1] = 0
                i -= 1
            i_start = i + 1 + k
            if i_start < 0 or i_end >= n_frames:
                continue
            if i_end - i_start <= min_note_len:
                continue
            amplitude = float(np.mean(frames[i_start:i_end, freq_idx]))
            note_events.append((int(i_start), int(i_end), int(freq_idx) + MIDI_OFFSET, amplitude))
    return note_events


def model_output_to_note_events(output: dict[str, Any], onset_thresh: float = 0.5, frame_thresh: float = 0.3, min_note_len: int = 11, infer_onsets: bool = True, melodia_trick: bool = True) -> list[tuple[float, float, int, float]]:
    frames = output["note"]
    onsets = output["onset"]
    events = output_to_notes_polyphonic(frames, onsets, onset_thresh=onset_thresh, frame_thresh=frame_thresh, min_note_len=min_note_len, infer_onsets=infer_onsets, melodia_trick=melodia_trick)
    times = _model_frames_to_time(frames.shape[0])
    out: list[tuple[float, float, int, float]] = []
    for start_idx, end_idx, pitch, amp in events:
        try:
            start = float(times[start_idx])
            end = float(times[min(end_idx, len(times) - 1)])
        except Exception:
            continue
        if end <= start:
            continue
        out.append((max(0.0, start), max(0.0, end), int(pitch), float(amp)))
    out.sort(key=lambda x: (x[0], x[2]))
    return out


def note_events_to_midi_file(note_events, midi_path: str, tempo: float = 120.0) -> int:
    """把音符事件写成标准 MIDI 文件（pretty_midi）。返回写入音符数。"""
    import pretty_midi
    mid = pretty_midi.PrettyMIDI(initial_tempo=float(tempo))
    program = pretty_midi.instrument_name_to_program("Electric Piano 1")
    inst = pretty_midi.Instrument(program=program)
    n = 0
    for start, end, pitch, amp in note_events:
        vel = int(min(127, max(1, round(127 * float(amp)))))
        inst.notes.append(pretty_midi.Note(velocity=vel, pitch=int(pitch), start=float(start), end=float(end)))
        n += 1
    mid.instruments.append(inst)
    mid.write(str(midi_path))
    return n


# --------------------------------------------------------------------------- 对外接口
def transcribe_local(
    audio_path: str | os.PathLike[str],
    on_progress: Callable[[int, int, str], None] | None = None,
    on_log: Callable[[str], None] | None = None,
    onset_threshold: float = 0.5,
    frame_threshold: float = 0.3,
    minimum_note_length_ms: float = 127.7,
    melodia_trick: bool = True,
    batch_size: int = 8,
) -> dict[str, Any]:
    """本地转谱主入口：音频文件 → MIDI 字节。

    返回 {"midi_bytes": bytes, "note_events": int, "duration_s": float, "elapsed_s": float, "engine": "local", "model": "basic-pitch-onnx"}。
    失败抛 LocalTranscribeError。
    """
    import numpy as np

    status = local_engine_status()
    if not status.get("available"):
        raise LocalTranscribeError("本地转谱组件不可用：" + (status.get("reason") or "未知原因"))
    t0 = time.time()
    tmp_dir = tempfile.mkdtemp(prefix="sky-local-")
    try:
        wav_path = os.path.join(tmp_dir, "decoded.wav")
        _decode_to_wav(str(audio_path), wav_path)
        audio = _read_wav_float32(wav_path)
        original_length = int(audio.shape[0])
        duration_s = original_length / float(AUDIO_SAMPLE_RATE)
        if original_length < AUDIO_SAMPLE_RATE // 4:
            raise LocalTranscribeError("音频太短或为空（%.2f 秒），无法转谱" % duration_s)
        if on_log:
            on_log("[local] decoded %.1fs audio (%d samples @ %dHz)" % (duration_s, original_length, AUDIO_SAMPLE_RATE))
        if on_progress:
            try:
                on_progress(0, max(1, 1), "本地转谱准备中…")
            except Exception:
                pass
        output = run_model(audio, batch_size=batch_size, on_progress=on_progress, on_log=on_log)
        if on_log:
            on_log("[local] post-processing note events…")
        min_note_len = max(1, int(round(float(minimum_note_length_ms) * ANNOTATIONS_FPS / 1000.0)))
        events = model_output_to_note_events(output, onset_thresh=float(onset_threshold), frame_thresh=float(frame_threshold), min_note_len=min_note_len, infer_onsets=True, melodia_trick=bool(melodia_trick))
        if not events:
            raise LocalTranscribeError("本地转谱没有识别到任何音符（音频可能是静音或过于嘈杂）")
        midi_path = os.path.join(tmp_dir, "local.mid")
        count = note_events_to_midi_file(events, midi_path)
        with open(midi_path, "rb") as f:
            midi_bytes = f.read()
        elapsed = round(time.time() - t0, 2)
        if on_log:
            on_log("[local] done: %d notes, %.2fs" % (count, elapsed))
        return {
            "midi_bytes": midi_bytes,
            "note_events": int(count),
            "duration_s": float(duration_s),
            "elapsed_s": float(elapsed),
            "engine": "local",
            "model": ENGINE_ID,
        }
    finally:
        try:
            shutil.rmtree(tmp_dir, ignore_errors=True)
        except Exception:
            pass
