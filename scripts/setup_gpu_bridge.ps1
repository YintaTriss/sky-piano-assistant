# Sky弹琴助手 - 轻量 GPU 加速环境安装脚本（从官方源安装 CUDA 版 PyTorch）
param([string]$EnvDir = "$env:LOCALAPPDATA\SkyHelper\gpu-env", [string]$PythonLauncher = "", [string[]]$PythonArgs = @())
$ErrorActionPreference = "Stop"
Write-Host "[SkyGPU] 将创建轻量 GPU 运行环境：$EnvDir" -ForegroundColor Cyan
Write-Host "[SkyGPU] 需要从官方源下载数 GB 的 CUDA 版 PyTorch，请保持网络畅通。"
if (-not $PythonLauncher) {
  $cands = @("$env:LOCALAPPDATA\Programs\Python\Python313\python.exe", "$env:LOCALAPPDATA\Programs\Python\Python313-32\python.exe", "$env:ProgramFiles\Python313\python.exe", "C:\Python313\python.exe")
  foreach ($cand in $cands) { if (Test-Path $cand) { $PythonLauncher = $cand; $PythonArgs = @(); break } }
}
if (-not $PythonLauncher) {
  try { $pyCmd = Get-Command py -ErrorAction SilentlyContinue; if ($pyCmd) { & $pyCmd.Source -3.13 -c "import sys" *> $null; if ($LASTEXITCODE -eq 0) { $PythonLauncher = $pyCmd.Source; $PythonArgs = @("-3.13") } } } catch {}
}
if (-not $PythonLauncher) { Write-Error "未找到 Python 3.13。请先从 python.org 安装官方 Python 3.13（勾选 Add python.exe to PATH），再重新运行本脚本。"; exit 1 }
New-Item -ItemType Directory -Force -Path (Split-Path $EnvDir -Parent) | Out-Null
if (-not (Test-Path (Join-Path $EnvDir "Scripts\python.exe"))) { & $PythonLauncher @PythonArgs -m venv $EnvDir; if ($LASTEXITCODE -ne 0) { Write-Error "创建虚拟环境失败"; exit 1 } }
$gpuPy = Join-Path $EnvDir "Scripts\python.exe"
& $gpuPy -m pip install --upgrade pip
Write-Host "[SkyGPU] 安装官方 CUDA 版 PyTorch / torchaudio（约 2–4GB）..." -ForegroundColor Yellow
& $gpuPy -m pip install torch torchaudio --index-url https://download.pytorch.org/whl/cu128
if ($LASTEXITCODE -ne 0) { Write-Error "安装 CUDA 版 PyTorch 失败：请检查网络/代理，或到 https://pytorch.org/get-started/locally/ 查看官方 cu128 安装命令。"; exit 1 }
Write-Host "[SkyGPU] 安装 Demucs 分离组件..." -ForegroundColor Yellow
& $gpuPy -m pip install demucs==4.1.0 soundfile
if ($LASTEXITCODE -ne 0) { Write-Error "安装 Demucs 失败"; exit 1 }
Write-Host "[SkyGPU] 验证 CUDA..." -ForegroundColor Yellow
& $gpuPy -c 'import torch; print("torch", torch.__version__, "cuda", torch.version.cuda, "available", torch.cuda.is_available()); print(torch.cuda.get_device_name(0) if torch.cuda.is_available() else "CUDA unavailable")'
if ($LASTEXITCODE -ne 0) { Write-Error "CUDA 验证失败"; exit 1 }
Write-Host "[SkyGPU] 完成。请重启 Sky弹琴助手；之后扒谱会自动检测到该环境并优先用 NVIDIA GPU 分离，失败自动回退 CPU。" -ForegroundColor Green
