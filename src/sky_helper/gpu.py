# -*- coding: utf-8 -*-
"""本机加速设备自动检测：优先 NVIDIA CUDA，否则安全回退到 CPU。"""
from __future__ import annotations
import os, functools
from typing import Any

@functools.lru_cache(maxsize=1)
def detect_gpu() -> dict[str, Any]:
    info: dict[str, Any] = {"available": False, "backend": "cpu", "name": "", "cudaBuild": False, "reason": "", "torchCuda": None}
    try:
        import torch
    except Exception as exc:
        info["reason"] = "torch 不可用：%s" % exc; return info
    cuda_build = bool(getattr(torch.version, "cuda", None))
    info["cudaBuild"] = cuda_build; info["torchCuda"] = getattr(torch.version, "cuda", None)
    if not cuda_build:
        info["reason"] = "当前 PyTorch 为 CPU-only 构建，无法调用 NVIDIA CUDA"; return info
    try:
        if not torch.cuda.is_available():
            info["reason"] = "CUDA 构建存在但未检测到可用 GPU/驱动"; return info
        name = torch.cuda.get_device_name(0)
        props = torch.cuda.get_device_properties(0)
        # 真实分配一次小张量，排除驱动异常/设备不可用的情况
        x = torch.ones((16, 16), device="cuda"); y = (x @ x).sum().item(); del x
        if not (y == 4096.0):
            info["reason"] = "CUDA 自检结果异常"; return info
        info.update({"available": True, "backend": "cuda", "name": str(name), "memoryGB": round(float(props.total_memory) / (1024 ** 3), 1), "reason": ""})
    except Exception as exc:
        info["reason"] = "CUDA 自检失败：%s" % exc
        try: torch.cuda.empty_cache()
        except Exception: pass
    return info

def demucs_device() -> str:
    return "cuda" if detect_gpu().get("available") else "cpu"

def cpu_threads() -> int:
    """CPU 分离线程数：默认用全部物理核上限16（旧实现误写死8）；可用 SKY_DEMUCS_THREADS 覆盖。"""
    try:
        env = os.environ.get("SKY_DEMUCS_THREADS")
        if env: return max(1, min(32, int(env)))
    except Exception: pass
    return max(1, min(16, os.cpu_count() or 4))

EXTERNAL_WORKER_CODE = r'''# -*- coding: utf-8 -*-
# Sky弹琴助手轻量 GPU 分离 worker：由外部官方 CUDA Python 环境运行，不依赖本体冻结 torch。
import sys, os, wave, json, time
from pathlib import Path
import numpy as np
import torch
from demucs.api import Separator

def write_mono(path, tensor, sr):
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

def main():
    audio, work_dir, model_dir = sys.argv[1], Path(sys.argv[2]), sys.argv[3]
    if not torch.version.cuda or not torch.cuda.is_available():
        print("[gpu-worker] CUDA 不可用：torch=%s cuda=%s" % (torch.__version__, torch.version.cuda), flush=True)
        return 2
    print("[gpu-worker] torch=%s cuda=%s gpu=%s" % (torch.__version__, torch.version.cuda, torch.cuda.get_device_name(0)), flush=True)
    x = torch.ones((8, 8), device="cuda"); _ = float((x @ x).sum().item()); del x
    t0 = time.time()
    sep = Separator(model="htdemucs", repo=Path(model_dir), device="cuda", shifts=1, overlap=0.25, split=True, progress=False)
    original, stems = sep.separate_audio_file(Path(audio))
    sr = int(sep.samplerate)
    for name in ("vocals", "bass", "other"):
        if name not in stems:
            print("[gpu-worker] missing stem " + name, flush=True); return 3
        write_mono(str(work_dir / ("stem_%s.wav" % name)), stems[name], sr)
    print("[gpu-worker] done in %.1fs sr=%d" % (time.time() - t0, sr), flush=True)
    return 0

if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        import traceback
        traceback.print_exc()
        raise SystemExit(4)
'''

def _candidate_pythons():
    import sys
    from pathlib import Path
    out = []
    envp = os.environ.get("SKY_GPU_PYTHON")
    if envp: out.append(envp)
    local = os.environ.get("LOCALAPPDATA") or os.environ.get("APPDATA")
    if local: out.append(str(Path(local) / "SkyHelper" / "gpu-env" / "Scripts" / "python.exe"))
    roam = os.environ.get("APPDATA")
    if roam: out.append(str(Path(roam) / "SkyHelper" / "gpu-env" / "Scripts" / "python.exe"))
    try:
        if getattr(sys, "frozen", False):
            out.append(str(Path(sys.executable).resolve().parent / "gpu-env" / "Scripts" / "python.exe"))
        else:
            out.append(str(Path(__file__).resolve().parents[2] / "gpu-env" / "Scripts" / "python.exe"))
    except Exception:
        pass
    seen = set(); res = []
    for p in out:
        try: key = os.path.normcase(os.path.abspath(p))
        except Exception: key = p
        if key not in seen and p not in (sys.executable,):
            seen.add(key); res.append(p)
    return res

_probe_cache: dict[str, tuple[tuple[float, float], dict[str, Any]]] = {}
_PROBE_CODE = "import json,torch; a=bool(torch.version.cuda and torch.cuda.is_available()); n=''; r='';\nif a:\n try:\n  x=torch.ones((8,8),device='cuda'); a=abs(float((x@x).sum().item())-512.0)<1e-3; n=str(torch.cuda.get_device_name(0)); del x\n except Exception as e: r=str(e); a=False\nprint('SKYGPU'+json.dumps({'available':a,'name':n,'torch':torch.__version__,'cuda':str(torch.version.cuda or ''),'reason':r}))"

def external_runtime(force: bool = False) -> dict[str, Any]:
    """检测用户自行准备的官方 CUDA Python 环境（轻量桥接，不随本体分发 CUDA）。"""
    import subprocess, json
    paths = _candidate_pythons()
    if not paths:
        return {"available": False, "python": "", "reason": "未找到外部 GPU 环境（可运行 scripts/setup_gpu_bridge.ps1 创建）", "candidates": []}
    reasons = []
    for py in paths:
        try:
            st = os.stat(py); sig = (float(st.st_mtime), float(st.st_size))
        except Exception:
            reasons.append("未安装：%s（可运行 scripts/setup_gpu_bridge.ps1 创建）" % py); continue
        cached = _probe_cache.get(py)
        if cached and cached[0] == sig and not force:
            info = dict(cached[1])
        else:
            info = {"available": False, "python": py, "name": "", "reason": ""}
            try:
                env = dict(os.environ); env["PYTHONIOENCODING"] = "utf-8"; env["PYTHONUTF8"] = "1"
                cp = subprocess.run([py, "-c", _PROBE_CODE], capture_output=True, timeout=35, env=env, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
                text = (cp.stdout or b"").decode("utf-8", errors="replace") + "\n" + (cp.stderr or b"").decode("utf-8", errors="replace")
                line = next((ln for ln in text.splitlines() if ln.startswith("SKYGPU")), "")
                if line:
                    d = json.loads(line[len("SKYGPU"):])
                    info.update(d); info["python"] = py
                    if not d.get("available"):
                        info["reason"] = d.get("reason") or "该环境中的 torch 不是 CUDA 版或未检测到可用 GPU"
                else:
                    info["reason"] = "外部环境探测失败：" + text[-220:].strip()
            except Exception as exc:
                info["reason"] = "外部环境探测异常：%s" % exc
            _probe_cache[py] = (sig, dict(info))
        if info.get("available"):
            info["backend"] = "cuda-external"; return info
        reasons.append("%s：%s" % (py, info.get("reason") or "不可用"))
    return {"available": False, "python": "", "reason": "；".join(reasons)[:500], "candidates": paths}

def run_external_separator(audio_path: str, work_dir: Any, model_dir: Any, info: dict[str, Any], on_log: Any = None) -> dict[str, str]:
    """用外部官方 CUDA Python 环境运行独立 GPU worker，输出 vocals/bass/other 单声道 WAV。"""
    import subprocess, time
    from pathlib import Path
    work = Path(work_dir); work.mkdir(parents=True, exist_ok=True)
    worker = work / "_sky_gpu_worker.py"; worker.write_text(EXTERNAL_WORKER_CODE, encoding="utf-8")
    env = dict(os.environ); env["PYTHONIOENCODING"] = "utf-8"; env["PYTHONUTF8"] = "1"
    cmd = [str(info["python"]), str(worker), str(audio_path), str(work), str(model_dir)]
    t0 = time.time()
    cp = subprocess.run(cmd, capture_output=True, timeout=1800, env=env, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    out = (cp.stdout or b"").decode("utf-8", errors="replace"); err = (cp.stderr or b"").decode("utf-8", errors="replace")
    if on_log:
        for ln in (out + "\n" + err).splitlines():
            if ln.strip(): on_log("[gpu-worker] " + ln.strip()[:600])
    if cp.returncode != 0:
        raise RuntimeError("外部 GPU worker 退出码 %s：%s" % (cp.returncode, (err or out)[-500:].strip()))
    result: dict[str, str] = {}
    for name in ("vocals", "bass", "other"):
        p = work / ("stem_%s.wav" % name)
        if not p.is_file() or p.stat().st_size < 1024:
            raise RuntimeError("GPU worker 未生成 %s 轨" % name)
        result[name] = str(p)
    if on_log: on_log("[arrange] 外部 CUDA GPU 分离完成：%s（%.1f 秒）" % (info.get("name") or info.get("python"), time.time() - t0))
    return result
