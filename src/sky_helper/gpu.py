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
