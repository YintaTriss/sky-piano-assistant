# Sky弹琴助手 - 轻量 GPU 加速环境安装脚本（用户自行从官方源安装 CUDA 版 PyTorch）
# 用法：右键“使用 PowerShell 运行”，或在 PowerShell 中执行：
#   powershell -ExecutionPolicy Bypass -File .\setup_gpu_bridge.ps1
# 说明：只在 LOCALAPPDATA\SkyHelper\gpu-env 创建独立 Python 环境，不修改系统 Python、不写入软件本体。
param([string]$EnvDir = "$env:LOCALAPPDATA\SkyHelper\gpu-env", [string]$PythonLauncher = "")
$ErrorActionPreference = "Stop"
Write-Host "[SkyGPU] 将创建轻量 GPU 运行环境：$EnvDir" -ForegroundColor Cyan
Write-Host "[SkyGPU] 需要从官方源下载数 GB 的 CUDA 版 PyTorch，请保持网络畅通。"
if (-not $PythonLauncher) {
  try { & py -3.13 -c "import sys" *> $null; if ($LASTEXITCODE -eq 0) { $PythonLauncher = "py"; $PythonArgs = @("-3.13") } } catch {}
  if (-not $PythonLauncher) {
    try { & python -c "import sys; assert sys.version_info[:2]==(3,13)" *> $null; if ($LASTEXITCODE -eq 0) { $PythonLauncher = "python"; $PythonArgs = @() } } catch {}
  }
}
if (-not $PythonLauncher) { Write-Error "未找到 Python 3.13。请先从 python.org 安装官方 Python 3.13（勾选 Add python.exe to PATH），再重新运行本脚本。"; exit 1 }
New-Item -ItemType Directory -Force -Path (Split-Path $EnvDir -Parent) | Out-Null
& $PythonLauncher @PythonArgs -m venv $EnvDir
if ($LASTEXITCODE -ne 0) { Write-Error "创建虚拟环境失败"; exit 1 }
$gpuPy = Join-Path $EnvDir "Scripts\python.exe"
& $gpuPy -m pip install --upgrade pip
Write-Host "[SkyGPU] 安装官方 CUDA 版 PyTorch / torchaudio（约 2–4GB）..." -ForegroundColor Yellow
& $gpuPy -m pip install torch torchaudio --index-url https://download.pytorch.org/whl/cu128
if ($LASTEXITCODE -ne 0) { Write-Error "安装 CUDA 版 PyTorch 失败：请检查网络/代理，或到 https://pytorch.org/get-started/locally/ 查看官方 cu128 安装命令。"; exit 1 }
Write-Host "[SkyGPU] 安装 Demucs 分离组件..." -ForegroundColor Yellow
& $gpuPy -m pip install demucs==4.1.0 soundfile
if ($LASTEXITCODE -ne 0) { Write-Error "安装 Demucs 失败"; exit 1 }
Write-Host "[SkyGPU] 验证 CUDA..." -ForegroundColor Yellow
& $gpuPy -c "import torch; print("torch", torch.__version__, "cuda", torch.version.cuda, "available", torch.cuda.is_available()); print(torch.cuda.get_device_name(0) if torch.cuda.is_available() else "CUDA 不可用：请更新 NVIDIA 驱动或确认独显已启用")"
if ($LASTEXITCODE -ne 0) { Write-Error "CUDA 验证失败"; exit 1 }
Write-Host "[SkyGPU] 完成。请重启 Sky弹琴助手；之后扒谱会自动检测到该环境并优先用 NVIDIA GPU 分离，失败自动回退 CPU。" -ForegroundColor Green
