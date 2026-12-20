# -*- coding: utf-8 -*-
"""人声优先的伴奏编曲流水线（Sky弹琴助手，2026-12-17）。

流程：原音频 -> Demucs(htdemucs) 四轨分离 -> 各轨只用本机 Basic Pitch ONNX 提取
-> 人声主旋律优先的键位编排 -> SkyStudio .txt。
两种高音层风格：
  auto_chord      : 人声 + 低音 + 按低音根音生成的自动和弦高音（底色稳定，推荐）
  continuous_high : 人声 + 低音 + 独立伴奏轨里较可信的连续高音（贴合人声）
所有处理在本机完成；不向游戏发送任何按键。模型权重在 assets/models/demucs。
"""
from __future__ import annotations
import bisect
import collections
import json
import math
import os
import re
import shutil
import tempfile
import time
import wave
from pathlib import Path
from typing import Any, Callable

MODE_AUTO = "auto_chord"
MODE_CONT = "continuous_high"
MODE_INST_AUTO = "instrumental_auto_chord"
MODE_INST_CONT = "instrumental_continuous_high"
MODE_HYBRID = "hybrid_high"
MODE_INST_HYBRID = "instrumental_hybrid_high"
MODES = (MODE_AUTO, MODE_CONT, MODE_INST_AUTO, MODE_INST_CONT, MODE_HYBRID, MODE_INST_HYBRID)
TITLE_SUFFIX = {MODE_AUTO: "（自动和弦版）", MODE_CONT: "（连续原声高音版）", MODE_INST_AUTO: "（纯音乐·自动和弦版）", MODE_INST_CONT: "（纯音乐·连续高音版）", MODE_HYBRID: "（智能融合版）", MODE_INST_HYBRID: "（纯音乐·智能融合版）"}

class ArrangementError(RuntimeError):
    pass


def model_dir() -> Path:
    from . import paths
    return paths.resource_dir() / "assets" / "models" / "demucs"


def available() -> tuple[bool, str]:
    md = model_dir()
    if not (md / "htdemucs.yaml").is_file() or not (md / "955717e8-8726e21a.th").is_file():
        return False, "缺少人声分离模型文件（assets/models/demucs）"
    try:
        import torch  # noqa: F401
        import demucs.api  # noqa: F401
    except Exception as exc:
        return False, "本机人声分离组件不可用：%s" % exc
    return True, ""


def _q(t: float) -> int:
    return int(round(float(t) * 1000.0 / 125.0) * 125)


def _versioned_title(base_title: str, n: int) -> str:
    """为重复曲名生成可读版本后缀：指纹（自动和弦版）→ 指纹（自动和弦版·版本2）。"""
    if n <= 1: return base_title
    if base_title.endswith("）") and "（" in base_title:
        head, _sep, tag = base_title.rpartition("（")
        return "%s（%s·版本%d）" % (head, tag[:-1], n)
    return "%s（版本%d）" % (base_title, n)

def _unique_output_title(out_dir: Any, title: str) -> str:
    """输出文件与用户曲库已有同名谱时自动追加版本号，保留旧版本而不会覆盖。"""
    from pathlib import Path as _P
    roots = [_P(out_dir)]
    try:
        from . import paths as _paths
        roots.append(_paths.user_dir() / "library")
    except Exception:
        pass
    if not any((root / (title + ".txt")).exists() for root in roots): return title
    n = 2
    while True:
        cand = _versioned_title(title, n)
        if not any((root / (cand + ".txt")).exists() for root in roots): return cand
        n += 1
        if n > 9999: raise ArrangementError("无法为曲谱生成唯一文件名")


def _sanitize(name: str) -> str:
    s = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", str(name or "")).strip(" .")
    return (s[:120] or "未命名曲谱")


def _write_mono_wav(path: str, tensor: Any, sr: int) -> None:
    """把 Demucs 输出的 (channels, samples) torch.Tensor 写为 16-bit 单声道 WAV。"""
    import numpy as np
    arr = tensor.detach().cpu().numpy()
    if arr.ndim == 2:
        arr = arr.mean(axis=0)
    arr = np.asarray(arr, dtype=np.float32)
    peak = float(np.max(np.abs(arr))) if arr.size else 0.0
    if peak > 0.98:
        arr = arr * (0.98 / peak)
    pcm = (arr * 32767.0).clip(-32768, 32767).astype("<i2")
    with wave.open(path, "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(int(sr)); w.writeframes(pcm.tobytes())


def separate_stems(audio_path: str, work_dir: Path, on_log: Callable[[str], None] | None = None) -> dict[str, str]:
    """本机 Demucs 分离，返回 vocals/bass/other 的 WAV 路径；无需联网。"""
    md = model_dir()
    if not (md / "htdemucs.yaml").is_file() or not (md / "955717e8-8726e21a.th").is_file():
        raise ArrangementError("缺少人声分离模型文件（assets/models/demucs），请重新安装完整版")
    # 先加载 scipy/onnxruntime/pretty_midi，再导入 torch 与 numpy 兼容别名；避免冻结包中后置导入的递归问题。
    try:
        import scipy.signal as _ss  # noqa: F401
        import scipy.signal.windows as _ssw  # noqa: F401
        import scipy.ndimage as _snd  # noqa: F401
    except Exception as exc:
        raise ArrangementError("本地转谱组件 scipy 不可用：%s" % exc)
    try:
        # NumPy 2 的 pickle 兼容：torch 权重里引用旧模块名 numpy.core.multiarray；冻结环境需显式别名。
        import sys as _sys
        import numpy as _np
        try:
            import numpy._core.multiarray as _nma
            import numpy._core.numeric as _nnu
            _sys.modules.setdefault("numpy.core", _np._core)
            _sys.modules.setdefault("numpy.core.multiarray", _nma)
            _sys.modules.setdefault("numpy.core.numeric", _nnu)
        except Exception:
            pass
        import torch
        from demucs.api import Separator
    except Exception as exc:
        raise ArrangementError("人声分离组件不可用：%s" % exc)
    from . import gpu as _gpu
    ext_info = _gpu.external_runtime()
    if ext_info.get('available'):
        if on_log: on_log("[arrange] 检测到外部官方 CUDA 环境：%s；优先使用 NVIDIA GPU 分离…" % (ext_info.get('name') or ext_info.get('python')))
        try:
            return _gpu.run_external_separator(str(audio_path), work_dir, md, ext_info, on_log=on_log)
        except Exception as ext_exc:
            if on_log: on_log("[arrange] 外部 GPU 分离失败，自动回退本体 CPU：%s" % (str(ext_exc) or type(ext_exc).__name__))
    elif on_log:
        on_log("[arrange] 未启用外部 GPU 扩展环境：%s" % (ext_info.get('reason') or '未检测到'))
    gpu_info = _gpu.detect_gpu()
    prefer_cuda = bool(gpu_info.get('available'))
    if not prefer_cuda:
        try: torch.set_num_threads(_gpu.cpu_threads())
        except Exception: pass
    if on_log:
        if prefer_cuda:
            on_log("[arrange] loading bundled Demucs htdemucs (offline, CUDA GPU: %s)…" % gpu_info.get('name', 'NVIDIA'))
        else:
            on_log("[arrange] loading bundled Demucs htdemucs (offline, CPU %d threads)%s" % (_gpu.cpu_threads(), ('；GPU 不可用：' + str(gpu_info.get('reason') or '')) if gpu_info else ''))
    sep = None; original = None; stems = None; used_device = 'cpu'
    if prefer_cuda:
        try:
            sep = Separator(model="htdemucs", repo=md, device="cuda", shifts=1, overlap=0.25, split=True, progress=False)
            original, stems = sep.separate_audio_file(Path(audio_path)); used_device = 'cuda'
            if on_log: on_log("[arrange] CUDA 加速生效：%s" % gpu_info.get('name', 'NVIDIA'))
        except Exception as gpu_exc:
            if on_log: on_log("[arrange] CUDA 分离失败，自动回退 CPU：%s" % (str(gpu_exc) or type(gpu_exc).__name__))
            try: torch.cuda.empty_cache()
            except Exception: pass
            sep = None; stems = None
            try: torch.set_num_threads(_gpu.cpu_threads())
            except Exception: pass
    if stems is None:
        try:
            sep = Separator(model="htdemucs", repo=md, device="cpu", shifts=1, overlap=0.25, split=True, progress=False)
            original, stems = sep.separate_audio_file(Path(audio_path)); used_device = 'cpu'
        except Exception as exc:
            raise ArrangementError("人声分离失败：%s" % (str(exc) or type(exc).__name__))
    out: dict[str, str] = {}
    for name in ("vocals", "bass", "other"):
        if name not in stems:
            raise ArrangementError("人声分离未返回 %s 轨" % name)
        p = str(work_dir / ("stem_%s.wav" % name))
        _write_mono_wav(p, stems[name], int(sep.samplerate))
        out[name] = p
    if on_log:
        on_log("[arrange] separated stems: vocals/bass/other @ %dHz" % int(sep.samplerate))
    return out


def _midi_for(stem_wav: str, mid_path: str, *, kind: str, on_log=None) -> Any:
    from . import local_transcribe as LT
    import pretty_midi
    if kind == "vocals":
        res = LT.transcribe_local(stem_wav, melodia_trick=False, on_log=on_log)
    elif kind == "vocals_sensitive":
        # 女高音/假声/弱唱敏感补充：更低起音与帧阈值、更短音符；只用于补充标准人声漏掉的音
        res = LT.transcribe_local(stem_wav, onset_threshold=0.22, frame_threshold=0.15, minimum_note_length_ms=55.0, melodia_trick=False, on_log=on_log)
    else:
        res = LT.transcribe_local(stem_wav, onset_threshold=0.35, frame_threshold=0.25, minimum_note_length_ms=70.0, melodia_trick=False, on_log=on_log)
    with open(mid_path, "wb") as f:
        f.write(res["midi_bytes"])
    return pretty_midi.PrettyMIDI(mid_path)


def _vocal_notes(mid_path: str, work: Path, sheet_name: str, on_log=None, *, max_poly: int = 1, merge_ms: int = 350) -> tuple[list[tuple[int, int]], int]:
    """提取音符行。

    人声轨：单旋律（最高音线，max_poly=1）并合并 350ms 内同键碎音。
    器乐/钢琴轨：max_poly=3 的多声部转录，保留主奏同时保留左手低音与和声，
    不再只取最高音（此前纯钢琴曲会被剥成单旋律，低音几乎全丢）。
    """
    from m2s_skill import pipeline
    out_sheet = str(work / (sheet_name + ".txt"))
    pipeline.midi_to_sheet(mid_path, out_sheet, name=sheet_name, max_poly=int(max_poly), want_preview=False)
    raw = Path(out_sheet).read_bytes()
    txt = raw.decode("utf-16") if raw[:2] == b"\xff\xfe" else raw.decode("utf-8-sig")
    sheet = json.loads(txt)[0]
    notes = sheet.get("songNotes") or []
    out: list[tuple[int, int]] = []
    last: dict[int, int] = {}
    for n in notes:
        k = int(str(n["key"]).split("Key")[-1]); t = int(n["time"])
        if merge_ms and merge_ms > 0 and k in last and t - last[k] < int(merge_ms):
            continue
        out.append((t, k)); last[k] = t
    return out, len(notes)


def _filter_vocal_by_energy(notes: list[tuple[int, int]], vocal_wav: str, relative: float = 0.03) -> tuple[list[tuple[int, int]], int]:
    """用 Demucs 人声轨能量门控 Basic Pitch 结果：静音/纯伴奏前奏尾奏与间奏里，
    Basic Pitch 会把极低电平噪声幻觉成高音旋律；按人声轨 RMS 过滤这些假音符。
    返回(保留后的音符, 被过滤数量)。"""
    if not notes: return notes, 0
    try:
        import wave, numpy as np
        with wave.open(vocal_wav, "rb") as w:
            sr = w.getframerate(); nch = w.getnchannels(); sw = w.getsampwidth(); raw = w.readframes(w.getnframes())
        if sw != 2: return notes, 0
        x = np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0
        if nch > 1: x = x.reshape(-1, nch).mean(axis=1)
        hop = max(1, int(sr * 0.05)); win = max(hop * 2, int(sr * 0.10)); nf = max(1, (len(x) - win) // hop + 1)
        rms = np.zeros(nf, dtype=np.float32)
        for i in range(nf):
            seg = x[i * hop:i * hop + win]; rms[i] = float(np.sqrt(np.mean(seg * seg) + 1e-12))
        if nf == 0: return notes, 0
        peak = float(np.percentile(rms, 99.5))
        if peak < 1e-4: return [], len(notes)
        thresh = max(peak * float(relative), 1e-5)
        kept: list[tuple[int, int]] = []; dropped = 0
        for t, k in notes:
            center = int((int(t) / 1000.0) * sr / hop)
            a0 = max(0, center - 1); a1 = min(nf, center + 3)
            if a1 > a0 and float(rms[a0:a1].max()) >= thresh: kept.append((t, k))
            else: dropped += 1
        return kept, dropped
    except Exception:
        return notes, 0


def _vocal_gap_ranges(vocal_wav: str, relative: float = 0.04, min_gap_ms: int = 700) -> list[tuple[int, int]]:
    """返回人声轨中未演唱的区间（ms），用于在前奏/间奏/尾奏填入真实器乐伴奏。"""
    try:
        import wave, numpy as np
        with wave.open(vocal_wav, "rb") as w:
            sr = w.getframerate(); nch = w.getnchannels(); sw = w.getsampwidth(); raw = w.readframes(w.getnframes())
        if sw != 2: return []
        x = np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0
        if nch > 1: x = x.reshape(-1, nch).mean(axis=1)
        hop = max(1, int(sr * 0.05)); win = max(hop * 2, int(sr * 0.10)); nf = max(1, (len(x) - win) // hop + 1)
        rms = np.zeros(nf, dtype=np.float32)
        for i in range(nf):
            seg = x[i * hop:i * hop + win]; rms[i] = float(np.sqrt(np.mean(seg * seg) + 1e-12))
        peak = float(np.percentile(rms, 99.5))
        if peak < 1e-4: return [(0, int(len(x) / sr * 1000))]
        active = rms >= max(peak * float(relative), 1e-5)
        gaps: list[tuple[int, int]] = []; start = None
        for i, on in enumerate(active):
            if not on and start is None: start = i
            if on and start is not None:
                t0 = int(start * hop / sr * 1000); t1 = int(i * hop / sr * 1000)
                if t1 - t0 >= min_gap_ms: gaps.append((t0, t1))
                start = None
        if start is not None:
            t0 = int(start * hop / sr * 1000); t1 = int(len(x) / sr * 1000)
            if t1 - t0 >= min_gap_ms: gaps.append((t0, t1))
        return gaps
    except Exception:
        return []


def _merge_vocal_extra(primary: list[tuple[int, int]], extra: list[tuple[int, int]], near_ms: int = 150, merge_same_ms: int = 300) -> tuple[list[tuple[int, int]], int]:
    """把敏感阈值补充提取到的高音/弱唱音符保守并入标准人声旋律。
    只在标准结果没有相近起音的时间窗口内补音，避免把敏感阈值的噪声叠到已有主旋律上；
    同一琴键仍需满足约300ms冷却。返回(合并后列表, 实际补充数量)。"""
    base = sorted(primary, key=lambda x: (int(x[0]), int(x[1])))
    if not extra:
        return base, 0
    base_times = [int(t) for t, _k in base]
    last: dict[int, int] = {}
    for t, k in base:
        last[int(k)] = max(last.get(int(k), -10**9), int(t))
    added: list[tuple[int, int]] = []
    for t, k in sorted(extra, key=lambda x: (int(x[0]), int(x[1]))):
        t = int(t); k = int(k)
        if not base_times:
            near = False
        else:
            import bisect
            i = bisect.bisect_left(base_times, t)
            near = (i < len(base_times) and base_times[i] - t <= near_ms) or (i > 0 and t - base_times[i - 1] <= near_ms)
        if near:
            continue
        # 与已接受补充音也避免挤在一起
        if any(abs(t - at) <= 90 for at, _ak in added):
            continue
        if k in last and t - last[k] < merge_same_ms:
            continue
        added.append((t, k)); last[k] = max(last.get(k, -10**9), t)
    merged = sorted(base + added, key=lambda x: (int(x[0]), int(x[1])))
    return merged, len(added)


def _build_sheet(vocal_raw: list[tuple[int, int]], bass_notes: Any, other_notes: Any, mode: str, title: str, author: str, transcribed: str) -> tuple[list[tuple[int, int]], dict[str, Any]]:
    vocal: list[tuple[int, int, str]] = [(t, k, "vocal") for t, k in vocal_raw]
    # 修复旧映射：原实现只接收28–40且白键根音会被错误丢弃；现在覆盖28–52并把所有半音级吸附到最近的低音白键。
    pc2low = {0: 0, 1: 0, 2: 1, 3: 1, 4: 2, 5: 3, 6: 3, 7: 4, 8: 4, 9: 5, 10: 5, 11: 6}
    bass_rows: list[tuple[int, int, str]] = []
    for n in sorted(bass_notes, key=lambda x: x.start):
        if 28 <= int(n.pitch) <= 52:
            k = pc2low.get(int(n.pitch) % 12)
            if k is not None:
                bass_rows.append((_q(n.start), k, "bass"))
    _bass_before_budget = len(bass_rows)
    _vocal_mode_for_budget = mode in (MODE_AUTO, MODE_HYBRID, MODE_CONT)
    if _vocal_mode_for_budget and bass_rows:
        # 人声优先：同一时刻最多一个低音根音；并按主唱音符数给伴奏低音设上限（<=0.8×主旋律），
        # 避免出现实测中 bass 650–670 音反而多于 vocal 500 音的“伴奏盖过主唱”。
        _by_t: dict[int, int] = {}
        for _t, _k, _l in bass_rows:
            _by_t[_t] = min(int(_k), _by_t.get(_t, int(_k)))
        _dedup = [(t, k, "bass") for t, k in sorted(_by_t.items())]
        _budget = max(40, int(len(vocal_raw) * 0.8))
        if len(_dedup) > _budget:
            _step = len(_dedup) / float(_budget)
            _dedup = [_dedup[int(i * _step)] for i in range(_budget)]
        bass_rows = _dedup
        stats_bass_budget = {"before": _bass_before_budget, "after": len(bass_rows)}
    else:
        stats_bass_budget = None
    def guard(rows: list[tuple[int, int, str]], priority: dict[str, int]) -> tuple[list[tuple[int, int, str]], dict[str, int]]:
        out: list[tuple[int, int, str]] = []; last: dict[int, int] = {}; drop = collections.Counter()
        for t, k, layer in sorted(rows, key=lambda x: (x[0], priority[x[2]])):
            if k in last and t - last[k] < 300:
                drop[layer] += 1; continue
            out.append((t, k, layer)); last[k] = t
        return out, dict(drop)
    if mode == MODE_AUTO:
        kept, drop = guard(vocal + bass_rows, {"vocal": 0, "bass": 1, "harmony": 2})
        bass_kept = [(t, k) for t, k, layer in kept if layer == "bass"]
        chord_map = {0: [9, 11], 1: [10, 12], 2: [11, 13], 3: [10, 12, 14], 4: [11, 13], 5: [12, 14]}
        harmony: list[tuple[int, int, str]] = []; last_h = -10**9; hev = 0
        _vtimes = [t for t, k, l in kept if l == "vocal"]
        import bisect as _bisect
        def _near_vocal(t: int, win: int = 350) -> bool:
            i = _bisect.bisect_left(_vtimes, t)
            return (i < len(_vtimes) and _vtimes[i] - t <= win) or (i > 0 and t - _vtimes[i-1] <= win)
        for t, k in bass_kept:
            if t - last_h >= 800:
                # 人声正在演唱的区间不再叠自动和弦（只保留低音根音）；人声停顿/间奏处才铺和弦，
                # 保证完整编曲中主旋律始终是听觉主角。
                if _near_vocal(t, 450):
                    continue
                for hk in chord_map.get(k, []):
                    harmony.append((t, hk, "harmony"))
                last_h = t; hev += 1
        rows_b = sorted(kept + harmony, key=lambda x: (x[0], {"vocal": 0, "bass": 1, "harmony": 2}[x[2]]))
        seen: set[tuple[int, int]] = set(); final: list[tuple[int, int]] = []
        for t, k, layer in rows_b:
            if (t, k) in seen: continue
            seen.add((t, k)); final.append((t, k))
        layers = dict(collections.Counter(l for t, k, l in kept)); layers["harmony"] = len(harmony)
        stats = {"mode": mode, "layers": layers, "drop": drop, "harmony_events": hev, "harmony_notes": len(harmony)}
    elif mode == MODE_HYBRID:
        # 智能融合高音：以真实 other 轨高音为第一来源，先按当前和弦筛掉不属于和弦的噪声/经过音；
        # 真实伴奏缺失或过稀的和弦时段，再用自动和弦音补位；统一做同键冷却与密度控制。
        chord_map = {0: [9, 11], 1: [10, 12], 2: [11, 13], 3: [10, 12, 14], 4: [11, 13], 5: [12, 14]}
        kept0, drop0 = guard(vocal + bass_rows, {"vocal": 0, "bass": 1})
        bass_kept = [(t, k) for t, k, layer in kept0 if layer == "bass"]
        chord_events: list[tuple[int, int]] = []; last_h = -10**9
        for t, k in bass_kept:
            if t - last_h >= 625: chord_events.append((t, k)); last_h = t
        pc2 = {5: 10, 7: 11, 9: 12, 11: 13, 0: 14}
        raw_high: list[tuple[int, int]] = []
        for n in sorted(other_notes, key=lambda x: x.start):
            dur = float(n.end - n.start); vel = float(n.velocity) / 127.0
            if dur < 0.13 or vel < 0.30: continue
            qm = int(n.pitch) + 11
            while qm >= 86: qm -= 12
            while qm < 77: qm += 12
            k = pc2.get(qm % 12)
            if k is not None: raw_high.append((_q(n.start), k))
        def _chord_root_at(t: int) -> int | None:
            cur = None
            for ct, root in chord_events:
                if ct <= t + 125: cur = root
                else: break
            return cur
        _vt_all = [t for t, k, l in vocal]
        def _near_sing(t: int, win: int = 380) -> bool:
            import bisect as _b
            i = _b.bisect_left(_vt_all, t)
            return (i < len(_vt_all) and _vt_all[i] - t <= win) or (i > 0 and t - _vt_all[i-1] <= win)
        high_only: list[tuple[int, int]] = []; nonchord = 0; _last_sung_high = -10**9
        for t, k in sorted(set(raw_high)):
            root = _chord_root_at(t)
            if root is None: continue
            if k not in set(chord_map.get(root, [])):
                nonchord += 1; continue
            # 主唱演唱期间，真实高音伴奏大幅减薄：最多每 0.9 秒保留一个经过和弦筛选的高音，避免抢旋律；
            # 人声停顿/前奏/间奏时仍保留更完整的真实伴奏。
            if _near_sing(t):
                if t - _last_sung_high < 900:
                    continue
                _last_sung_high = t
            high_only.append((t, k))
        # 每个起音最多保留 2 个真实高音伴奏音；优先保留高音（更接近旋律色彩）
        high_capped: list[tuple[int, int, str]] = []; per_t: dict[int, int] = {}
        for t, k in sorted(high_only, key=lambda x: (x[0], -x[1])):
            if per_t.get(t, 0) >= 2: continue
            high_capped.append((t, k, "high")); per_t[t] = per_t.get(t, 0) + 1
        actual_high_times = [t for t, k in high_only]
        fill_rows: list[tuple[int, int, str]] = []; filled_events = 0
        _vt2 = [t for t, k, l in vocal]
        for ct, root in chord_events:
            # 人声演唱期间不补自动和弦；只在人声停顿处，用自动和弦补位真实高音伴奏缺失的时段。
            if any(abs(vt - ct) <= 450 for vt in _vt2): continue
            if any(abs(at - ct) <= 420 for at in actual_high_times): continue
            filled_events += 1
            for hk in chord_map.get(root, []): fill_rows.append((ct, hk, "harmony"))
        all_rows = vocal + high_capped + bass_rows + fill_rows
        kept, drop = guard(all_rows, {"vocal": 0, "high": 1, "bass": 2, "harmony": 3})
        rows_b = sorted(kept, key=lambda x: (x[0], {"vocal": 0, "high": 1, "bass": 2, "harmony": 3}[x[2]]))
        seen = set(); final = []
        for t, k, layer in rows_b:
            if (t, k) in seen: continue
            seen.add((t, k)); final.append((t, k))
        layers = dict(collections.Counter(l for t, k, l in kept))
        stats = {"mode": mode, "layers": layers, "drop": drop, "high_candidates": len(raw_high), "high_nonchord_dropped": nonchord, "fill_events": filled_events, "fill_notes": len(fill_rows)}

    else:
        pc2 = {5: 10, 7: 11, 9: 12, 11: 13, 0: 14}
        high_rows: list[tuple[int, int, str]] = []
        for n in sorted(other_notes, key=lambda x: x.start):
            dur = float(n.end - n.start); vel = float(n.velocity) / 127.0
            if dur < 0.13 or vel < 0.32:
                continue
            qm = int(n.pitch) + 11
            while qm >= 86: qm -= 12
            while qm < 77: qm += 12
            k = pc2.get(qm % 12)
            if k is not None:
                high_rows.append((_q(n.start), k, "high"))
        kept, drop = guard(vocal + high_rows + bass_rows, {"vocal": 0, "high": 1, "bass": 2})
        final = [(t, k) for t, k, layer in kept]
        stats = {"mode": mode, "layers": dict(collections.Counter(l for t, k, l in kept)), "drop": drop, "high_candidates": len(high_rows)}
    out = [{"time": int(t), "key": "1Key%d" % int(k)} for t, k in final]
    song = [{"name": title, "author": author or "", "arrangedBy": "", "transcribedBy": transcribed or "Demucs 分轨 + Basic Pitch + 人声优先编排",
             "permission": "", "isComposed": True, "bpm": 480, "bitsPerPage": 16, "pitchLevel": 0, "isEncrypted": False, "songNotes": out}]
    if "stats_bass_budget" in locals() and stats_bass_budget is not None:
        stats["bassBudget"] = stats_bass_budget
        stats["src_notes"] = len(vocal_raw) + len(bass_notes) + len(other_notes)
    stats["out_notes"] = len(out)
    stats["melody_total"] = len(vocal_raw)
    stats["melody_kept"] = stats["layers"].get("vocal", 0)
    stats["melody_rate"] = 100.0 * stats["melody_kept"] / max(1, stats["melody_total"])
    return final, {"song": song, "stats": stats}


def _wav_rms(path: str | Path) -> float:
    """读取 16-bit PCM 波形 RMS，用于判断 Demucs 人声轨是否几乎为空。"""
    import wave
    import numpy as np
    with wave.open(str(path), "rb") as w:
        raw = w.readframes(w.getnframes())
        if not raw:
            return 0.0
        x = np.frombuffer(raw, dtype="<i2").astype(np.float32)
        return float(np.sqrt(np.mean(x * x)))


DENSITY_LABELS = {"minimal": "极简（主旋律+根音）", "balanced": "适中（推荐）", "rich": "原样丰富"}
DENSITY_TARGET = {"minimal": (3.5, 2), "balanced": (5.8, 3)}


def _thin_instrumental_notes(final: list[tuple[int, int]], density: str) -> list[tuple[int, int]]:
    """纯器乐伴奏精简：按起音组保留旋律最高音/低音根音，并用令牌桶控制整体密度。
    - minimal(极简)：每组最多2键（最高+最低），目标约3.5音/秒
    - balanced(适中)：每组最多3键（最高+次高+最低），目标约7音/秒
    - rich(原样)：不处理。
    令牌桶先保证每组最高音（主旋律）优先，其次最低音（根音），最后中间音；稀疏段落令牌自动补满不丢音。
    """
    mode = str(density or "balanced").lower()
    if mode not in DENSITY_TARGET:
        return list(final)
    target, max_poly = DENSITY_TARGET[mode]
    groups: dict[int, list[int]] = {}
    for t, k in final:
        groups.setdefault(int(t), []).append(int(k))
    tokens = float(target)
    cap = float(target)
    capacity_ms = 1000.0
    last_t = None
    out: list[tuple[int, int]] = []
    for t in sorted(groups):
        keys = sorted(set(groups[t]), reverse=True)  # 高音优先
        if len(keys) > max_poly:
            if max_poly == 2:
                keys = [keys[0], keys[-1]]
            else:
                keys = [keys[0], keys[1], keys[-1]]
        keys = list(dict.fromkeys(keys))
        if last_t is not None:
            elapsed = max(0, int(t) - int(last_t))
            tokens = min(cap, tokens + elapsed / capacity_ms * target)
        last_t = t
        kept: list[int] = []
        for k in keys:
            if tokens >= 1.0:
                kept.append(k); tokens -= 1.0
            elif not kept:
                # 令牌耗尽时至少尽量保住高音主旋律（仅当令牌不低于0.25）
                if tokens >= 0.25:
                    kept.append(k); tokens = 0.0
                # 否则跳过该密集起音，给后续留出呼吸
        if kept:
            for k in kept: out.append((int(t), int(k)))
    return out

def arrange_song(audio_path: str, out_dir: str, name: str | None = None, author: str = "", transcribed: str = "", mode: str = MODE_AUTO, density: str = "balanced", melody_only: bool = False,
                 on_stage: Callable[[str], None] | None = None, on_progress: Callable[[Any, Any, Any], None] | None = None,
                 on_log: Callable[[str], None] | None = None) -> dict[str, Any]:
    """完整的人声优先编曲；返回与 m2s_skill.pipeline.run 包络相近的 dict 供 worker 上报。"""
    if mode not in MODES:
        raise ArrangementError("不支持的编曲风格：%s" % mode)
    instrumental = mode in (MODE_INST_AUTO, MODE_INST_CONT, MODE_INST_HYBRID)
    density_mode = str(density or "balanced").lower()
    if density_mode not in DENSITY_LABELS:
        density_mode = "balanced"
    effective_mode = MODE_HYBRID if mode in (MODE_HYBRID, MODE_INST_HYBRID) else (MODE_CONT if mode in (MODE_CONT, MODE_INST_CONT) else MODE_AUTO)
    lead_label = "器乐主奏" if instrumental else "人声"
    ok, reason = available()
    if not ok:
        raise ArrangementError(reason)
    t0 = time.time()
    work = Path(tempfile.mkdtemp(prefix="sky-arrange-"))
    try:
        if on_stage: on_stage(("正在分离低音与器乐伴奏（本机 Demucs，约需 1 分钟/首）…" if instrumental else "正在分离人声、低音与伴奏（本机 Demucs，约需 1 分钟/首）…"))
        if on_progress: on_progress(0, 100, "正在分离" + ("低音与器乐伴奏…" if instrumental else "人声、低音与伴奏…"))
        stems = separate_stems(str(audio_path), work, on_log=on_log)
        # 纯钢琴等无有效人声的音频：即使选了人声优先，也自动切换到器乐多声部路径，避免只抽到零星高音。
        inst_path = instrumental
        auto_fallback = False
        if not inst_path:
            try:
                _vr = _wav_rms(stems["vocals"]); _orr = _wav_rms(stems["other"]); _br = _wav_rms(stems["bass"])
                if _vr < 0.04 * max(_orr, _br, 1.0):
                    inst_path = True; auto_fallback = True; lead_label = "器乐主奏"
            except Exception:
                pass
        if on_progress: on_progress(55, 100, ("正在识别器乐主奏与低音伴奏…" if inst_path else ("正在提取" + lead_label + "旋律…")))
        if on_stage: on_stage(("正在多声部识别钢琴/器乐旋律与低音伴奏（保留左手和声）…" if inst_path else ("正在提取" + lead_label + "旋律（纯人声轨）…")))
        other_notes: list[Any] = []
        other_midi = None
        vocal_extra_added = 0
        vocal_energy_dropped = 0
        vocal_timbre_stats: dict[str, Any] = {}
        vocal_other_raw: list[tuple[int, int]] = []
        vocal_other_low: list[Any] = []
        if inst_path:
            mid_lead = str(work / "other_lead.mid")
            other_midi = _midi_for(stems["other"], mid_lead, kind="other", on_log=on_log)
            # 纯音乐（尤其独奏钢琴）：用多声部转录保留左手低音/伴奏；单旋律提取会漏掉大部分低音。
            vocal_raw, vocal_sheet_count = _vocal_notes(mid_lead, work, "other_lead", on_log=on_log, max_poly=3, merge_ms=0)
        else:
            mid_v = str(work / "vocals.mid")
            _midi_for(stems["vocals"], mid_v, kind="vocals", on_log=on_log)
            vocal_raw, vocal_sheet_count = _vocal_notes(mid_v, work, "vocals", on_log=on_log, merge_ms=280)
            vocal_extra_added = 0
            try:
                mid_sens = str(work / "vocals_sensitive.mid")
                _midi_for(stems["vocals"], mid_sens, kind="vocals_sensitive", on_log=on_log)
                sens_raw, _sens_count = _vocal_notes(mid_sens, work, "vocals_sensitive", on_log=on_log, merge_ms=280)
                vocal_raw, vocal_extra_added = _merge_vocal_extra(vocal_raw, sens_raw)
                if on_log: on_log("[arrange] 高音/弱唱敏感补充：标准人声 %d 音，额外补入 %d 音" % (vocal_sheet_count, vocal_extra_added))
            except Exception as exc:
                if on_log: on_log("[arrange] 敏感人声补充跳过：%s" % exc)
            try:
                vocal_raw, vocal_halluc = _filter_vocal_by_energy(vocal_raw, stems["vocals"])
                vocal_energy_dropped = int(vocal_halluc)
                if vocal_halluc and on_log: on_log("[arrange] 人声能量门控：过滤掉静音/纯伴奏段的 %d 个幻觉假音符，保留 %d 个真实人声候选" % (vocal_halluc, len(vocal_raw)))
            except Exception:
                vocal_energy_dropped = 0
            # 轻量音色聚类 + 重复旋律动机评分：消歧同时刻候选并保守剔除孤立异色低能音。
            try:
                from . import timbre_motif as _TM
                vocal_raw, _timbre_stats = _TM.refine_vocal_melody(vocal_raw, stems["vocals"], on_log=on_log)
                vocal_timbre_stats = dict(_timbre_stats or {})
            except Exception as exc:
                vocal_timbre_stats = {"error": str(exc)}
                if on_log: on_log("[arrange] 音色/动机增强跳过：%s" % exc)
            # 伴奏轨（other）多声部识别：用于人声停顿处的前奏/间奏真实伴奏，以及补充 other 里的低音/重音。
            try:
                mid_acc = str(work / "other_acc.mid")
                other_acc_midi = _midi_for(stems["other"], mid_acc, kind="other", on_log=on_log)
                other_acc_notes = list(other_acc_midi.instruments[0].notes) if other_acc_midi.instruments else []
                vocal_other_raw, _acc_cnt = _vocal_notes(mid_acc, work, "other_acc", on_log=on_log, max_poly=3, merge_ms=0)
                vocal_other_low = [n for n in other_acc_notes if 28 <= int(n.pitch) <= 46]
                if effective_mode == MODE_HYBRID: other_notes = list(other_acc_notes)
            except Exception as exc:
                if on_log: on_log("[arrange] 伴奏轨提取跳过：%s" % exc)
                vocal_other_raw = []; vocal_other_low = []
        if on_progress: on_progress(70, 100, "正在提取贝斯低音…")
        if on_stage: on_stage("正在提取贝斯低音（独立低音轨）…")
        m_b = _midi_for(stems["bass"], str(work / "bass.mid"), kind="bass", on_log=on_log)
        bass_notes = list(m_b.instruments[0].notes) if m_b.instruments else []
        if not inst_path and vocal_other_low:
            # 只补充低频经过音/重音：避免与独立 bass 轨重复叠加；每个新增音至少间隔 0.5s，且避开已有 bass 起音 0.28s。
            _bstarts = sorted(float(n.start) for n in bass_notes)
            _extra = []; _last_add = -10.0
            for _n in sorted(vocal_other_low, key=lambda x: float(x.start)):
                _st = float(_n.start)
                if _st - _last_add < 0.50: continue
                if any(abs(_st - _bs) <= 0.28 for _bs in _bstarts): continue
                _extra.append(_n); _last_add = _st
            bass_notes = list(bass_notes) + _extra
        if effective_mode in (MODE_CONT, MODE_HYBRID):
            if on_progress: on_progress(84, 100, ("正在分析真实伴奏高音与自动和弦补位素材…" if effective_mode == MODE_HYBRID else "正在提取连续高音伴奏…"))
            if on_stage: on_stage(("正在融合真实伴奏高音与自动和弦补位…" if effective_mode == MODE_HYBRID else "正在提取连续高音伴奏（独立伴奏轨）…"))
            if other_midi is None:
                other_midi = _midi_for(stems["other"], str(work / "other.mid"), kind="other", on_log=on_log)
            other_notes = list(other_midi.instruments[0].notes) if other_midi.instruments else []
        else:
            if on_progress: on_progress(84, 100, "正在整理低音根音与自动和弦素材…")
            if on_stage: on_stage("正在整理低音根音与自动和弦素材…")
        if on_progress: on_progress(94, 100, "正在编排" + lead_label + "旋律、低音与高音层…")
        if on_stage: on_stage("正在编排" + lead_label + "旋律、低音与高音伴奏…")
        base = _sanitize(name or Path(str(audio_path)).stem or "未命名曲谱")
        title = base + TITLE_SUFFIX[(MODE_INST_AUTO if effective_mode == MODE_AUTO else MODE_INST_CONT) if auto_fallback else mode]
        title = _unique_output_title(out_dir, title)
        final, built = _build_sheet(vocal_raw, bass_notes, other_notes, effective_mode, title, author, transcribed)
        built["stats"]["mode"] = mode
        built["stats"]["lead"] = lead_label
        # 人声优先完整编曲：在前奏/间奏/尾奏（人声轨静默期间）加入来自 other 轨的真实器乐伴奏，
        # 让前奏也能弹奏原曲器乐旋律；清唱优先（melody_only）仍严格只保留主旋律。
        if not inst_path and not melody_only and vocal_other_raw:
            try:
                _gaps = _vocal_gap_ranges(stems["vocals"])
                if _gaps:
                    _intro_notes = [(int(t), int(k)) for t, k in vocal_other_raw if any(g0 - 80 <= int(t) <= g1 + 80 for g0, g1 in _gaps)]
                    if _intro_notes:
                        _intro_notes = _thin_instrumental_notes(_intro_notes, "balanced")
                        _existing_by_key: dict[int, list[int]] = {}
                        for _t, _k in final:
                            _existing_by_key.setdefault(int(_k), []).append(int(_t))
                        _accepted: list[tuple[int, int]] = []
                        for _t, _k in sorted(_intro_notes, key=lambda x: (x[0], x[1])):
                            _times = _existing_by_key.get(int(_k), [])
                            if any(abs(_t - et) < 300 for et in _times):
                                continue
                            _accepted.append((int(_t), int(_k))); _existing_by_key.setdefault(int(_k), []).append(int(_t))
                        if _accepted:
                            _merged = sorted(list(final) + _accepted, key=lambda x: (int(x[0]), int(x[1])))
                            # 只保留每个起音最多3个音（旋律/根音优先已由_thin控制），避免前奏过密
                            _final_cap: list[tuple[int, int]] = []; _cnt_t: dict[int, int] = {}
                            for _t, _k in _merged:
                                if _cnt_t.get(_t, 0) < 3:
                                    _final_cap.append((_t, _k)); _cnt_t[_t] = _cnt_t.get(_t, 0) + 1
                            final = _final_cap
                            if built["stats"].get("layers"): built["stats"]["layers"]["intro"] = len(_accepted)
                            built["stats"]["out_notes"] = len(final)
                            built["stats"]["introNotes"] = len(_accepted)
                            built["song"][0]["songNotes"] = [{"time": int(t), "key": "1Key%d" % int(k)} for t, k in final]
                            if on_log: on_log("[arrange] 前奏/间奏真实伴奏：从器乐轨补入 %d 个音（人声静默区间 %d 段）" % (len(_accepted), len(_gaps)))
            except Exception as exc:
                if on_log: on_log("[arrange] 前奏真实伴奏合并跳过：%s" % exc)
        built["stats"]["vocalSensitiveAdded"] = int(vocal_extra_added)
        built["stats"]["vocalEnergyDropped"] = int(vocal_energy_dropped)
        built["stats"]["vocalTimbreMotif"] = vocal_timbre_stats
        built["stats"]["bassRange"] = "28-52"; built["stats"]["bassChromaticSnap"] = True
        if melody_only and not inst_path:
            # 清唱优先：只保留人声主旋律，去掉全部低音/自动和弦/高音伴奏，适合判断旋律线是否清晰。
            clean: list[tuple[int, int]] = []; lastk: dict[int, int] = {}
            for _t, _k in sorted(vocal_raw, key=lambda x: (int(x[0]), int(x[1]))):
                if int(_k) in lastk and int(_t) - lastk[int(_k)] < 300: continue
                clean.append((int(_t), int(_k))); lastk[int(_k)] = int(_t)
            final = clean
            built["stats"]["layers"] = {"vocal": len(clean)}
            built["stats"]["melodyOnly"] = True
            built["stats"]["out_notes"] = len(clean)
            built["song"][0]["songNotes"] = [{"time": int(t), "key": "1Key%d" % int(k)} for t, k in final]
        # 数据驱动音区校正：实验发现提取映射把大量中音区材料推到 key11–14（上层极高音），
        # 人工好谱该区仅占约2.3%。将这些超高音折叠下移一个八度（保持音级不变，key11–14 → 4–7），
        # 避免全曲重心发尖偏高；key10 保留少量自然高音。此步在纯音乐减薄之前执行，保证减薄不再被高音主导。
        _folded = 0; _folded_final: list[tuple[int, int]] = []
        for _t, _k in final:
            _k = int(_k)
            if _k >= 11: _k -= 7; _folded += 1
            _folded_final.append((int(_t), _k))
        final = sorted(_folded_final, key=lambda x: (x[0], x[1]))
        built["stats"]["registerFolded"] = int(_folded)
        built["stats"]["out_notes"] = len(final)
        built["song"][0]["songNotes"] = [{"time": int(t), "key": "1Key%d" % int(k)} for t, k in final]
        if _folded and on_log: on_log("[arrange] 音区校正：将 %d 个 key11–14 的极高音折叠下移一个八度，保留音级、降低整体尖锐感" % _folded)
        if inst_path:
            before_n = len(final)
            final = _thin_instrumental_notes(final, density_mode)
            built["stats"]["densityMode"] = density_mode
            built["stats"]["densityLabel"] = DENSITY_LABELS[density_mode]
            built["stats"]["notesBeforeDensity"] = before_n
            built["stats"]["notesAfterDensity"] = len(final)
            built["stats"]["out_notes"] = len(final)
            built["song"][0]["songNotes"] = [{"time": int(t), "key": "1Key%d" % int(k)} for t, k in final]
            # 若存在静态统计，修正器乐旋律保留统计（输出以精简后为准）
            lead_kept = sum(1 for t, k in final)
            if built["stats"].get("layers"):
                lyr = dict(built["stats"]["layers"]); lead_kept = max(0, lead_kept - sum(int(v) for kk, v in lyr.items() if kk in ("bass", "harmony", "high")))
        if inst_path and "vocal" in built["stats"]["layers"]:
            built["stats"]["layers"]["lead"] = built["stats"]["layers"].pop("vocal", 0)
        out_dirp = Path(out_dir); out_dirp.mkdir(parents=True, exist_ok=True)
        out_path = out_dirp / (title + ".txt")
        payload = b"\xff\xfe" + json.dumps(built["song"], ensure_ascii=False).encode("utf-16le")
        out_path.write_bytes(payload)
        stats = built["stats"]
        title_label = (("纯音乐优先 · " if inst_path else "人声优先 · ") + ("自动和弦高音" + ("（推荐）" if effective_mode == MODE_AUTO else "") if effective_mode == MODE_AUTO else ("连续原声高音" if effective_mode == MODE_CONT else "智能融合高音（真实伴奏+自动和弦补全）")))
        if on_progress: on_progress(100, 100, "正在写入并校验琴谱…")
        elapsed = round(time.time() - t0, 1)
        durations = [float(n.start) for n in list(bass_notes)] + [float(n.end) for n in list(bass_notes)]
        last_ms = final[-1][0] if final else 0
        info = {"src": int(stats.get("src_notes", 0)), "bpm": 480.0, "transpose": 11, "pitch_level": 0,
                "stat": {"exact": 0, "octave": 0, "snapped": 0, "merged": 0, "dropped": 0},
                "melody": {"total": int(stats.get("melody_total", 0)), "kept": int(stats.get("melody_kept", 0)), "rate": float(stats.get("melody_rate", 0))},
                "arrangement": stats}
        notes = [(int(t), "1Key%d" % int(k)) for t, k in final]
        _density_desc = ""
        if inst_path:
            if density_mode in DENSITY_TARGET:
                _density_desc = " · 伴奏精简：" + DENSITY_LABELS[density_mode] + "（每组≤%d音，约%.1f音/秒；精简前%d→%d音）" % (DENSITY_TARGET[density_mode][1], DENSITY_TARGET[density_mode][0], int(stats.get("notesBeforeDensity", len(notes))), int(stats.get("notesAfterDensity", len(notes))))
            else:
                _density_desc = " · 伴奏精简：原样丰富（不做密度减薄、保留全部提取多声部）"
        report_lines = ["已生成光遇琴谱（" + ("纯音乐优先编曲" if inst_path else "人声优先编曲") + "）：" + str(out_path), "", "编曲风格：" + title_label + _density_desc,
                        "原始音符 %d → 输出音符 %d" % (int(stats.get("src_notes", 0)), len(notes)),
                        "分层：" + ", ".join("%s=%s" % (k, v) for k, v in stats.get("layers", {}).items()),
                        ("器乐音符保留（含主奏与低音伴奏） %d/%d（%.1f%%）" if inst_path else (lead_label + "旋律保留 %d/%d（%.1f%%）")) % (stats.get("melody_kept", 0), stats.get("melody_total", 0), stats.get("melody_rate", 0)),
                        ("人声提取：标准阈值 + 高音/弱唱敏感补充（额外补入 %d 音）；低音轨 28–52 半音吸附\n" % int(stats.get("vocalSensitiveAdded", 0)) if not inst_path else "") + "引擎：本机 Demucs 分轨 + Basic Pitch ONNX + " + ("纯音乐优先编排" if inst_path else "人声优先编排") + "（未上传云端）", "总耗时 %.1f 秒" % elapsed] + (["自动检测：人声轨能量极低（未检测到有效人声），已自动改用纯音乐多声部编曲。"] if auto_fallback else [])
        return {"out": str(out_path), "info": info, "notes": notes, "elapsed_s": elapsed, "report": "\n".join(report_lines), "preview": "",
                "png": [], "png_skipped": True, "arrangement": stats, "verify": {"encoding": "UTF-16LE(BOM)", "noteCount": len(notes), "polyphony": max(collections.Counter(t for t, k in final).values()) if final else 0, "durationMs": last_ms}, "steps": []}
    finally:
        try: shutil.rmtree(work, ignore_errors=True)
        except Exception: pass
