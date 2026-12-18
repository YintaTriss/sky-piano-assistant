# -*- coding: utf-8 -*-
"""轻量音色+重复动机主旋律增强（numpy/scipy，无额外模型）。
Per-note MFCC/spectral timbre clustering + repeated interval motif scoring; conservatively
resolves simultaneous candidates and removes isolated timbre-outlier notes in low-energy windows.
"""
from __future__ import annotations
import math, wave
from typing import Any

def _load_wav(path: str):
    import numpy as np
    with wave.open(str(path), "rb") as w:
        sr = w.getframerate(); nch = w.getnchannels(); sw = w.getsampwidth(); raw = w.readframes(w.getnframes())
    if sw != 2: raise ValueError("仅支持16-bit PCM人声轨")
    x = np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0
    if nch > 1: x = x.reshape(-1, nch).mean(axis=1)
    return x, sr

class _Timbre:
    def __init__(self, sr: int, nfft: int = 2048, n_mels: int = 26, n_mfcc: int = 13):
        import numpy as np
        self.np = np; self.sr = sr; self.nfft = nfft; self.n_mels = n_mels; self.n_mfcc = n_mfcc
        freqs = np.fft.rfftfreq(nfft, 1.0 / sr)
        def hz2mel(f): return 2595.0 * np.log10(1.0 + f / 700.0)
        def mel2hz(m): return 700.0 * (10.0 ** (m / 2595.0) - 1.0)
        pts = mel2hz(np.linspace(hz2mel(80.0), hz2mel(8000.0), n_mels + 2))
        fb = np.zeros((n_mels, len(freqs)), dtype=np.float32)
        for m in range(1, n_mels + 1):
            lo, ce, hi = pts[m - 1], pts[m], pts[m + 1]
            up = (freqs - lo) / max(1e-9, ce - lo); dn = (hi - freqs) / max(1e-9, hi - ce)
            fb[m - 1] = np.maximum(0.0, np.minimum(up, dn))
        self.fb = fb.T
        k = np.arange(n_mels)[None, :]; n = np.arange(n_mfcc)[:, None]
        self.dct = (np.cos(np.pi / n_mels * (n + 0.5) * k) * math.sqrt(2.0 / n_mels)).astype(np.float32)
        self.window = np.hanning(nfft).astype(np.float32)
        self.freqs = freqs
    def features(self, x: Any, t_ms: int) -> Any:
        np = self.np
        c = int((int(t_ms) / 1000.0 + 0.045) * self.sr)
        seg = x[max(0, c - self.nfft // 2): c + self.nfft // 2]
        if len(seg) < self.nfft: seg = np.pad(seg, (0, self.nfft - len(seg)))
        seg = seg * self.window; rms = float(np.sqrt(np.mean(seg * seg) + 1e-12))
        if rms < 1e-5: return np.zeros(self.n_mfcc + 3, dtype=np.float32)
        spec = np.abs(np.fft.rfft(seg)) ** 2
        mel = spec @ self.fb; logmel = np.log(mel + 1e-8)
        mfcc = (self.dct @ logmel)[1:self.n_mfcc]
        p = spec / max(float(spec.sum()), 1e-9)
        centroid = float(np.sum(self.freqs * p) / max(8000.0, 1.0)); flat = float(np.exp(np.mean(np.log(spec + 1e-9))) / max(float(np.mean(spec + 1e-9)), 1e-9))
        zcr = float(np.mean(np.abs(np.diff(np.signbit(seg).astype(np.int8)))))
        return np.concatenate([mfcc / (np.linalg.norm(mfcc) + 1e-6), [centroid * 3.0, flat * 4.0, zcr * 2.0]]).astype(np.float32)

def _kmeans(F: Any, k: int, iters: int = 25):
    import numpy as np
    n = len(F)
    k = max(1, min(int(k), n))
    centers = [F[0].copy()]
    for _ in range(1, k):
        d = np.min(np.stack([np.linalg.norm(F - c, axis=1) for c in centers], axis=0), axis=0)
        centers.append(F[int(np.argmax(d))].copy())
    C = np.stack(centers, axis=0); labels = np.zeros(n, dtype=np.int32)
    for _ in range(iters):
        D = ((F[:, None, :] - C[None, :, :]) ** 2).sum(axis=2); labels = np.argmin(D, axis=1)
        for j in range(k):
            pts = F[labels == j]
            if len(pts): C[j] = pts.mean(axis=0)
    return labels, C

def motif_scores(notes: list[tuple[int, int]], n_len: int = 5) -> tuple[list[int], int, int]:
    """用音高轮廓 n-gram 找重复动机，返回每个音符的重复覆盖次数、重复动机数、覆盖音符数。"""
    seq = sorted([(int(t), int(k)) for t, k in notes])
    n = len(seq); counts: dict[tuple[int, ...], int] = {}; pats = []
    for L in (n_len, 4):
        if n < L: continue
        pats = []; counts = {}
        for i in range(n - L + 1):
            keys = [seq[i + j][1] for j in range(L)]
            ints = tuple(keys[j + 1] - keys[j] for j in range(L - 1))
            if any(abs(v) > 12 for v in ints): continue
            if len(set(ints)) == 1 and abs(ints[0]) <= 1: continue
            pats.append((i, ints)); counts[ints] = counts.get(ints, 0) + 1
        if any(v >= 2 for v in counts.values()): break
    score = [0] * n; repeated_patterns = 0
    for pat, c in counts.items():
        if c < 2: continue
        repeated_patterns += 1; L = len(pat) + 1
        for i in range(n - L + 1):
            keys = [seq[i + j][1] for j in range(L)]
            if tuple(keys[j + 1] - keys[j] for j in range(L - 1)) == pat:
                for j in range(i, i + L): score[j] += 1
    return score, repeated_patterns, sum(1 for v in score if v > 0)

def refine_vocal_melody(notes: list[tuple[int, int]], vocal_wav: str, on_log: Any = None) -> tuple[list[tuple[int, int]], dict[str, Any]]:
    """音色聚类 + 重复动机评分：保守优化主旋律候选（清唱/完整人声模式均可用）。"""
    try:
        import numpy as np
        seq = sorted([(int(t), int(k)) for t, k in notes])
        stats: dict[str, Any] = {"input": len(seq)}
        if len(seq) < 24: return seq, stats
        x, sr = _load_wav(vocal_wav)
        tm = _Timbre(sr); F = np.stack([tm.features(x, t) for t, k in seq], axis=0)
        valid = np.linalg.norm(F, axis=1) > 0.05
        Fz = F.copy(); mu = F[valid].mean(axis=0) if valid.any() else np.zeros(F.shape[1]); sd = F[valid].std(axis=0) + 1e-4 if valid.any() else np.ones(F.shape[1]); Fz[valid] = (F[valid] - mu) / sd
        k = 3 if len(seq) >= 80 else 2
        labels, centers = _kmeans(Fz, k)
        cnt = np.bincount(labels, minlength=k); dom = int(np.argmax(cnt))
        timbre_fit = np.array([float(cnt[labels[i]]) / max(float(cnt.max()), 1.0) for i in range(len(seq))], dtype=np.float32)
        motif, pats, covered = motif_scores(seq)
        rms = []
        for t, kk in seq:
            c = int((t / 1000.0 + 0.045) * sr); seg = x[max(0, c - int(sr * 0.05)): c + int(sr * 0.05)]; rms.append(float(np.sqrt(np.mean(seg * seg) + 1e-12)) if len(seg) else 0.0)
        rms = np.array(rms, dtype=np.float32); rthr = float(np.percentile(rms, 30))
        score = 0.55 * timbre_fit + 0.30 * np.minimum(1.0, np.array(motif, dtype=np.float32) / 2.0) + 0.15 * (rms / max(float(np.percentile(rms, 90)), 1e-6))
        by_t: dict[int, list[int]] = {}
        for i, (t, kk) in enumerate(seq): by_t.setdefault(t, []).append(i)
        chosen_idx: list[int] = []
        for t in sorted(by_t):
            ids = by_t[t]
            if len(ids) == 1: chosen_idx.append(ids[0])
            else:
                best = max(ids, key=lambda i: (float(score[i]), int(seq[i][1]))); chosen_idx.append(best)
        max_drop = 0  # 实测发现剔除中段低能异色音会损伤主歌旋律，原型阶段只做同时刻消歧，保留全部单独音符
        drop_candidates = [i for i in chosen_idx if labels[i] != dom and motif[i] == 0 and rms[i] < rthr]
        drop_candidates.sort(key=lambda i: float(score[i]))
        drop_set = set(drop_candidates[:max_drop])
        out = [seq[i] for i in chosen_idx if i not in drop_set]
        stats.update({"output": len(out), "clusters": int(k), "cluster_counts": [int(v) for v in cnt], "dominant_cluster": dom, "dominant_ratio": round(float(cnt[dom]) / len(seq), 3), "repeat_patterns": int(pats), "motif_notes": int(covered), "simultaneous_resolved": int(len(seq) - len(by_t)), "outliers_dropped": int(len(drop_set)), "mean_timbre_fit": round(float(timbre_fit.mean()), 3)})
        if on_log: on_log("[arrange] 音色/动机主旋律增强：%d→%d 音（音色簇=%s，主簇占比 %.0f%%，重复动机 %d 种覆盖 %d 音，同时刻重音消歧 %d，保守剔除孤立异色低能音 %d）" % (len(seq), len(out), stats["cluster_counts"], stats["dominant_ratio"] * 100.0, pats, covered, stats["simultaneous_resolved"], len(drop_set)))
        return out, stats
    except Exception as exc:
        if on_log: on_log("[arrange] 音色/动机增强跳过（不影响主流程）：%s" % exc)
        return sorted([(int(t), int(k)) for t, k in notes]), {"error": str(exc)}
