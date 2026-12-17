#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Sky弹琴助手 — 可复现的 Windows 发布构建脚本 (PyInstaller onedir + zip)。

用法（在项目根目录，使用项目虚拟环境）：

    .venv\\Scripts\\python.exe scripts\\build_release.py

步骤：
  1. 检查前端 web/index.html、web/styles.css、web/app.js、web/app.ico 与内置曲库；
  2. 调用 PyInstaller 按 build\\sky_helper.spec 生成 dist\\Sky弹琴助手\\（onedir, windowed）；
  3. 校验产物结构（exe、_internal\\web、_internal\\assets\\library 数量、ffmpeg、pywebview 运行时）；
  4. 用 7-Zip（找不到时回退到标准库 zipfile）生成
     release\\Sky弹琴助手-v1.0.0-win-x64.zip（压缩包内根目录为 Sky弹琴助手\\）。

日志写入 build\\packaging-logs\\。本脚本不会启动打包后的程序；冻结冒烟测试见
build\\frozen-test\\frozen_smoke.mjs 与 docs\\BUILD_AND_RELEASE.md。
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
APP_NAME = "Sky弹琴助手"
VERSION = "1.0.0"
SPEC = ROOT / "build" / "sky_helper.spec"
DIST = ROOT / "dist"
WORK = ROOT / "build" / "pyi-work"
LOGS = ROOT / "build" / "packaging-logs"
RELEASE = ROOT / "release"
APP_DIR = DIST / APP_NAME
EXE = APP_DIR / (APP_NAME + ".exe")
ZIP = RELEASE / ("%s-v%s-win-x64.zip" % (APP_NAME, VERSION))

# 最小体量门槛：前端必须是真正写好的成品，而不是空文件/占位页。
FRONTEND_MIN = {"index.html": 2048, "styles.css": 5120, "app.js": 10240}
SEVEN_ZIP_CANDIDATES = [
    Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "7-Zip" / "7z.exe",
    Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / "7-Zip" / "7z.exe",
]


def human(n: int) -> str:
    units = ["B", "KB", "MB", "GB"]
    v = float(n)
    for u in units:
        if v < 1024 or u == units[-1]:
            return ("%.2f %s" % (v, u)) if u != "B" else ("%d B" % n)
        v /= 1024.0
    return "%d B" % n


def fail(msg: str) -> "NoReturn":  # type: ignore[name-defined]
    print("[build_release] ERROR: " + msg, file=sys.stderr, flush=True)
    raise SystemExit(2)


def preflight() -> dict:
    problems = []
    if not SPEC.is_file():
        problems.append("缺少 spec: %s" % SPEC)
    web = ROOT / "web"
    for name, min_size in FRONTEND_MIN.items():
        p = web / name
        size = p.stat().st_size if p.is_file() else -1
        if size < min_size:
            problems.append("前端资源未就绪: web/%s 大小 %s 字节（要求 >= %d）" % (name, size, min_size))
    if not (web / "app.ico").is_file():
        problems.append("缺少图标: web/app.ico")
    lib = ROOT / "assets" / "library"
    lib_json = list(lib.glob("*.json")) if lib.is_dir() else []
    if len(lib_json) < 1500:
        problems.append("内置曲库不完整: assets/library/*.json 只有 %d 个" % len(lib_json))
    if problems:
        fail("输入检查未通过：\n  - " + "\n  - ".join(problems))
    return {"frontend": {n: (web / n).stat().st_size for n in FRONTEND_MIN}, "library_json": len(lib_json)}


def run(cmd: list[str], log_path: Path | None = None, cwd: Path | None = None, timeout: int | None = None, echo: bool = True) -> subprocess.CompletedProcess:
    """Run a child process with inherited full environment; stream + optionally persist output."""
    lines: list[str] = []
    log_fh = open(log_path, "w", encoding="utf-8", errors="replace") if log_path else None
    try:
        proc = subprocess.Popen(cmd, cwd=str(cwd or ROOT), env=os.environ.copy(), stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL)
        assert proc.stdout is not None
        for raw in proc.stdout:
            # PyInstaller 在中文 Windows 上输出为 UTF-8（PYTHONUTF8=1 时）；容错解码。
            line = raw.decode("utf-8", errors="replace") if isinstance(raw, bytes) else str(raw)
            lines.append(line)
            if echo:
                try:
                    sys.stdout.write(line)
                    sys.stdout.flush()
                except Exception:
                    pass
            if log_fh is not None:
                log_fh.write(line)
                log_fh.flush()
        rc = proc.wait(timeout=timeout)
    finally:
        if log_fh is not None:
            log_fh.close()
    out = "".join(lines)
    return subprocess.CompletedProcess(cmd, rc, out, "")


def build_pyinstaller() -> None:
    cmd = [sys.executable, "-m", "PyInstaller", str(SPEC), "--noconfirm", "--clean", "--distpath", str(DIST), "--workpath", str(WORK)]
    print("[build_release] running: " + " ".join(cmd), flush=True)
    t0 = time.time()
    cp = run(cmd, log_path=LOGS / "pyinstaller.log", timeout=900)
    print("[build_release] PyInstaller exit=%s elapsed=%.1fs log=%s" % (cp.returncode, time.time() - t0, LOGS / "pyinstaller.log"), flush=True)
    if cp.returncode != 0:
        tail = "\n".join(cp.stdout.splitlines()[-30:])
        fail("PyInstaller 构建失败（exit=%s）。日志尾部：\n%s" % (cp.returncode, tail))


def verify_dist(expected_json: int) -> dict:
    problems = []
    if not EXE.is_file():
        problems.append("缺少 exe: %s" % EXE)
    internal = APP_DIR / "_internal"
    if not internal.is_dir():
        problems.append("缺少 _internal 目录: %s" % internal)
    for rel, min_size in (("web/index.html", 2048), ("web/styles.css", 5120), ("web/app.js", 10240), ("web/app.ico", 1024)):
        p = internal / rel
        if not p.is_file() or p.stat().st_size < min_size:
            problems.append("_internal/%s 缺失或过小" % rel)
    # 前端一致性强校验：_internal/web 必须与当前 web/ 逐文件、逐字节一致，
    # 防止前端在构建期间仍被修改而把混合快照打进发布包。
    src_web = ROOT / "web"
    int_web = internal / "web"
    src_names = sorted(p.name for p in src_web.iterdir() if p.is_file())
    int_names = sorted(p.name for p in int_web.iterdir() if p.is_file()) if int_web.is_dir() else []
    if src_names != int_names:
        problems.append("_internal/web 文件清单与 web/ 不一致: built=%r source=%r" % (int_names, src_names))
    else:
        for name in src_names:
            if (src_web / name).read_bytes() != (int_web / name).read_bytes():
                problems.append("_internal/web/%s 与源 web/%s 内容不一致（构建期间前端可能被修改，请重新构建）" % (name, name))
    frontend_sizes = {name: (int_web / name).stat().st_size for name in int_names if (int_web / name).is_file()}
    lib = internal / "assets" / "library"
    bundled_json = sorted(p.name for p in lib.glob("*.json")) if lib.is_dir() else []
    source_json = sorted(p.name for p in (ROOT / "assets" / "library").glob("*.json"))
    if len(bundled_json) != expected_json or bundled_json != source_json:
        problems.append("_internal/assets/library 数量/文件名与源不一致: bundled=%d expected=%d" % (len(bundled_json), expected_json))
    ff = list((internal / "imageio_ffmpeg" / "binaries").glob("ffmpeg*.exe")) if (internal / "imageio_ffmpeg" / "binaries").is_dir() else []
    if not ff:
        problems.append("未收集到 imageio_ffmpeg 的 ffmpeg 二进制")
    for rel in ("webview/lib", "pythonnet/runtime", "clr_loader"):
        if not (internal / rel).exists():
            problems.append("缺少运行时目录 _internal/%s" % rel)
    runtime_dll = internal / "pythonnet" / "runtime" / "Python.Runtime.dll"
    if not runtime_dll.is_file():
        problems.append("缺少 pythonnet/runtime/Python.Runtime.dll")
    if problems:
        fail("产物校验未通过：\n  - " + "\n  - ".join(problems))
    return {
        "exe": str(EXE),
        "exe_bytes": EXE.stat().st_size,
        "app_dir_bytes": sum(p.stat().st_size for p in APP_DIR.rglob("*") if p.is_file()),
        "app_dir_files": sum(1 for p in APP_DIR.rglob("*") if p.is_file()),
        "bundled_library_json": len(bundled_json),
        "frontend_matches_source": True,
        "frontend_sizes": frontend_sizes,
        "ffmpeg": [str(p.relative_to(internal)) for p in ff],
    }


def make_zip() -> dict:
    RELEASE.mkdir(parents=True, exist_ok=True)
    if ZIP.exists():
        ZIP.unlink()
    seven = next((p for p in SEVEN_ZIP_CANDIDATES if p.is_file()), None) or (Path(shutil.which("7z")) if shutil.which("7z") else None)
    t0 = time.time()
    if seven is not None and Path(seven).is_file():
        print("[build_release] zipping with 7-Zip: %s" % seven, flush=True)
        # cwd=dist + relative folder name => archive root is Sky弹琴助手\...
        cp = run([str(seven), "a", "-tzip", "-mx=7", "-y", str(ZIP), APP_NAME], log_path=LOGS / "zip.log", cwd=DIST, timeout=900)
        if cp.returncode != 0 or not ZIP.is_file():
            fail("7-Zip 压缩失败（exit=%s）：\n%s" % (cp.returncode, "\n".join(cp.stdout.splitlines()[-20:])))
        tool = "7-Zip " + str(seven)
    else:
        print("[build_release] 7-Zip 不可用，回退到标准库 zipfile (deflate)", flush=True)
        with zipfile.ZipFile(ZIP, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
            for p in sorted(APP_DIR.rglob("*")):
                arc = APP_NAME + "/" + p.relative_to(APP_DIR).as_posix()
                if p.is_dir():
                    zf.writestr(arc + "/", b"")
                else:
                    zf.write(p, arc)
        tool = "python zipfile (deflate)"
    elapsed = time.time() - t0
    # 校验压缩包: CRC 全量测试 + 条目统计（所有条目必须以 Sky弹琴助手/ 开头）
    with zipfile.ZipFile(ZIP) as zf:
        bad = zf.testzip()
        if bad is not None:
            fail("压缩包 CRC 校验失败: %s" % bad)
        infos = zf.infolist()
        names = [i.filename.replace("\\", "/") for i in infos]
        files = [i for i in infos if not i.is_dir()]
        prefix = APP_NAME + "/"
        if not all(n.startswith(prefix) for n in names):
            fail("压缩包根目录不是 %s/ ：%r" % (APP_NAME, [n for n in names if not n.startswith(prefix)][:5]))
        for must in (prefix + APP_NAME + ".exe", prefix + "_internal/web/index.html"):
            if must not in names:
                fail("压缩包缺少条目: %s" % must)
        expected_files = sum(1 for p in APP_DIR.rglob("*") if p.is_file())
        if len(files) != expected_files:
            fail("压缩包文件数 %d != dist 文件数 %d" % (len(files), expected_files))
        result = {
            "zip": str(ZIP),
            "zip_bytes": ZIP.stat().st_size,
            "zip_mb": round(ZIP.stat().st_size / 1024.0 / 1024.0, 2),
            "entries": len(infos),
            "files": len(files),
            "dirs": len(infos) - len(files),
            "uncompressed_bytes": sum(i.file_size for i in infos),
            "compressed_bytes": sum(i.compress_size for i in infos),
            "tool": tool,
            "zip_elapsed_s": round(elapsed, 1),
            "root": prefix,
        }
    return result


def main() -> int:
    LOGS.mkdir(parents=True, exist_ok=True)
    print("[build_release] root=%s python=%s" % (ROOT, sys.version.split()[0]), flush=True)
    info = preflight()
    print("[build_release] preflight OK: " + json.dumps(info, ensure_ascii=True), flush=True)
    build_pyinstaller()
    dist_info = verify_dist(info["library_json"])
    print("[build_release] dist verified: " + json.dumps(dist_info, ensure_ascii=True), flush=True)
    zip_info = make_zip()
    summary = {"app": APP_NAME, "version": VERSION, "dist": dist_info, "archive": zip_info}
    (LOGS / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print("[build_release] DONE", flush=True)
    print("  exe : %s  (%s / %.2f MB)" % (EXE, human(dist_info["exe_bytes"]), dist_info["exe_bytes"] / 1048576.0))
    print("  dir : %s  (%d files, %s)" % (APP_DIR, dist_info["app_dir_files"], human(dist_info["app_dir_bytes"])))
    print("  zip : %s  (%s, %d files / %d entries)" % (ZIP, human(zip_info["zip_bytes"]), zip_info["files"], zip_info["entries"]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
