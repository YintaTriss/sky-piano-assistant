# -*- coding: utf-8 -*-
"""单曲循环自动检测：用色度（chroma）自相似度寻找 90–480 秒的重复周期。"""
from __future__ import annotations
import os, subprocess
from pathlib import Path

def _ffmpeg():
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        return "ffmpeg"

def detect_loop_period(audio_path: str, min_s: float = 90.0, max_s: float = 480.0, block_s: float = 2.0) -> dict:
    """返回 {detected, period_s, score, baseline, start_s, reason}；只分析音频，不改文件。"""
    out = {"detected": False, "period_s": None, "score": 0.0, "start_s": 0.0, "reason": ""}
    try:
        import numpy as np
        sr = 11025
        cp = subprocess.run([_ffmpeg(), "-hide_banner", "-loglevel", "error", "-i", str(audio_path), "-vn", "-ac", "1", "-ar", str(sr), "-f", "f32le", "-"], stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=180, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        if cp.returncode != 0: raise RuntimeError((cp.stderr or b"").decode("utf-8", errors="replace")[-200:])
        y = np.frombuffer(cp.stdout, dtype="<f4")
        if y.size < sr * (min_s + 20.0): out["reason"] = "音频不够长"; return out
        win = 4096; hop = 2048; n_frames = 1 + (len(y) - win) // hop
        freqs = np.fft.rfftfreq(win, 1.0 / sr)
        mask = np.zeros((12, len(freqs)), dtype=np.float32)
        for fi, f in enumerate(freqs):
            if 65.0 <= f <= 2000.0:
                midi = 69.0 + 12.0 * np.log2(f / 440.0)
                mask[int(round(midi)) % 12, fi] = 1.0 / (1.0 + abs(midi - round(midi)) * 2.0)
        chroma = np.zeros((n_frames, 12), dtype=np.float32); rms = np.zeros(n_frames, dtype=np.float32)
        window = np.hanning(win).astype(np.float32)
        step = 512
        for a in range(0, n_frames, step):
            b = min(n_frames, a + step)
            idx = (np.arange(a, b)[:, None] * hop + np.arange(win)[None, :])
            seg = y[idx] * window
            spec = np.abs(np.fft.rfft(seg, axis=1)) ** 2
            chroma[a:b] = np.log1p(spec @ mask.T)
            rms[a:b] = np.sqrt(np.mean(seg ** 2, axis=1) + 1e-12)
        frame_s = hop / float(sr); per_block = max(1, int(round(block_s / frame_s)))
        n_blocks = n_frames // per_block
        if n_blocks < 30: out["reason"] = "音频太短"; return out
        C = chroma[:n_blocks * per_block].reshape(n_blocks, per_block, 12).mean(axis=1)
        R = rms[:n_blocks * per_block].reshape(n_blocks, per_block).mean(axis=1)
        active = np.where(R >= max(float(R.max()) * 0.06, 1e-5))[0]
        start_block = int(active[0]) if active.size else 0; out["start_s"] = round(start_block * block_s, 2)
        C = C[start_block:]; R = R[start_block:]; M = len(C)
        # 去除全局平均色度并归一化，降低常见和声基底造成的虚假相似
        F = C - C.mean(axis=0, keepdims=True)
        norm = np.linalg.norm(F, axis=1, keepdims=True); F = F / np.maximum(norm, 1e-6)
        w = np.sqrt(np.maximum(R, 1e-6)); w = w / max(float(w.max()), 1e-6)
        kmin = max(8, int(round(min_s / block_s))); kmax = min(int(round(max_s / block_s)), int(M * 0.62))
        if kmax <= kmin: out["reason"] = "可分析长度不足"; return out
        scores = {}
        for k in range(kmin, kmax + 1):
            a = F[:-k]; b = F[k:]; ww = (w[:-k] * w[k:])
            # 加权余弦均值 + 高相似比例，抑制只有一段副歌碰巧相似的情况
            cos = np.sum(a * b, axis=1)
            scores[k] = float(np.sum(cos * ww) / max(float(np.sum(ww)), 1e-9))
        best_k = max(scores, key=lambda k: scores[k]); best = scores[best_k]
        # 局部基线：取非峰值区域分数的中位数与标准差，判断是否为明显突出峰
        vals = np.array(list(scores.values()), dtype=np.float32); baseline = float(np.median(vals)); std = float(np.std(vals))
        out.update({"score": round(best, 4), "baseline": round(baseline, 4), "period_s": round(best_k * block_s, 2)})
        if best >= 0.28 and (best - baseline) >= max(0.08, 1.2 * std):
            out["detected"] = True; out["reason"] = "检测到明显重复周期"
        else:
            out["period_s"] = None; out["reason"] = "未检测到明显单曲循环周期（相似度 %.2f，基线 %.2f）" % (best, baseline)
    except Exception as exc:
        out["reason"] = "循环检测失败：%s" % exc
    return out
