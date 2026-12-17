# -*- coding: utf-8 -*-
"""Sky弹琴助手入口。

用法：
  python run.py                     桌面窗口（pywebview）
  python run.py --server-only       只启动本地服务（开发/自动化测试），默认端口随机
  python run.py --server-only --port 8765
  python run.py --browser           用默认浏览器打开界面（pywebview 不可用时的回退）
  python run.py --worker <payload>  内部使用：转谱子进程
"""
from __future__ import annotations

import argparse
import os
import sys
import threading
import time
import traceback
import webbrowser
from pathlib import Path
from typing import Any

from . import paths


def _log(text: str) -> None:
    try:
        with open(paths.logs_dir() / "app.log", "a", encoding="utf-8") as f:
            f.write("[%s] %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), text))
    except Exception:
        pass


def _build_arg_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="Sky弹琴助手", add_help=True)
    ap.add_argument("--worker", default=None, help=argparse.SUPPRESS)
    ap.add_argument("--server-only", action="store_true", help="只启动本地 HTTP 服务，不创建桌面窗口")
    ap.add_argument("--port", type=int, default=0, help="监听端口（默认随机空闲端口）")
    ap.add_argument("--browser", action="store_true", help="用系统默认浏览器打开界面（不创建 pywebview 窗口）")
    ap.add_argument("--no-hotkeys", action="store_true", help="不注册 F5/F7 全局热键")
    ap.add_argument("--no-elevate", action="store_true", help=argparse.SUPPRESS)
    ap.add_argument("--hotkeys", action="store_true", help="在 --server-only 模式下也注册全局热键（调试用）")
    ap.add_argument("--debug", action="store_true", help="pywebview 调试模式")
    return ap


def _run_ytdlp(args: list[str]) -> None:
    """冻结包内部使用：同一 exe 以 --run-ytdlp 身份运行打包进来的 yt-dlp。

    m2s_skill.fetch 默认用 `python -m yt_dlp` 调 yt-dlp；打包后 sys.executable 是
    Sky弹琴助手.exe，必须改为由本入口分派。windowed exe 的 sys.stdout/stderr 可能
    为 None，这里把父进程通过管道传入的 Windows 标准句柄重新接回 Python 流，
    这样 download_audio/probe 才能从 stdout/stderr 读到 yt-dlp 输出。
    """
    try:
        if sys.stdout is None or sys.stderr is None:
            import ctypes
            import msvcrt
            k32 = ctypes.windll.kernel32
            def _open_std(std_id: int, mode: str) -> Any:
                try:
                    h = k32.GetStdHandle(std_id)
                    if not h or int(h) in (-1, 0):
                        return None
                    fd = msvcrt.open_osfhandle(int(h), os.O_WRONLY | os.O_TEXT)
                    return os.fdopen(fd, mode, encoding="utf-8", errors="replace", buffering=1)
                except Exception:
                    return None
            if sys.stdout is None:
                sys.stdout = _open_std(-11, "w") or open(os.devnull, "w", encoding="utf-8")
            if sys.stderr is None:
                sys.stderr = _open_std(-12, "w") or open(os.devnull, "w", encoding="utf-8")
    except Exception:
        pass
    from yt_dlp import main as _ytdlp_main
    old_argv = sys.argv
    sys.argv = ["yt-dlp"] + list(args)
    rc: Any = 0
    try:
        rc = _ytdlp_main()
    except SystemExit as exc:
        rc = exc.code
    finally:
        sys.argv = old_argv
    if rc is None:
        rc = 0
    raise SystemExit(rc if isinstance(rc, int) else 1)


# --------------------------------------------------------------------------- 单实例保护
_instance_mutex_handle: Any = None


def _single_instance_mutex_name() -> str:
    """按用户数据目录区分实例（测试用独立 SKY_HELPER_USER_DIR 时互不影响）。"""
    import hashlib
    raw = str(paths.user_data_dir()).lower()
    return "Local\\SkyHelper.SingleInstance." + hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]


def _acquire_single_instance() -> tuple[Any, bool]:
    """创建命名互斥量。返回 (handle, already_running)。非 Windows 或失败时放行。"""
    if os.name != "nt":
        return None, False
    try:
        import ctypes
        k32 = ctypes.windll.kernel32
        k32.SetLastError(0)
        handle = k32.CreateMutexW(None, False, _single_instance_mutex_name())
        err = int(k32.GetLastError())
        if not handle:
            return None, False
        if err == 183:  # ERROR_ALREADY_EXISTS
            try:
                k32.CloseHandle(handle)
            except Exception:
                pass
            return None, True
        return handle, False
    except Exception:
        return None, False


def _is_elevated() -> bool:
    """当前进程是否以管理员（高完整性）身份运行。"""
    if os.name != "nt":
        return True
    try:
        import ctypes
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return True


def _relaunch_elevated() -> bool:
    """通过 UAC 以管理员身份重新启动自身（保留命令行参数）；成功发出请求返回 True。

    光遇 PC 版由 FeverGames 以管理员（High integrity）启动；Windows UIPI 会拦截低完整性
    进程发往高完整性窗口的模拟按键与全局键盘钩子，所以打包后的桌面版必须在高完整性下运行。
    """
    if os.name != "nt":
        return False
    try:
        import ctypes
        import subprocess
        exe = sys.executable
        params = subprocess.list2cmdline(list(sys.argv[1:])) if len(sys.argv) > 1 else ""
        rc = ctypes.windll.shell32.ShellExecuteW(None, "runas", exe, params, None, 1)
        return int(rc) > 32
    except Exception as exc:
        _log("relaunch elevated failed: %s" % exc)
        return False


def _activate_existing_window() -> bool:
    """已有实例时把它带到前台：优先恢复最小化窗口，并用 Alt / AttachThreadInput 兜底抢焦点。"""
    try:
        import time as _time
        import psutil
        import win32api
        import win32con
        import win32gui
        import win32process
    except Exception:
        return False
    own_pid = os.getpid()
    found: list[int] = []

    def _cb(hwnd: int, _extra: Any) -> bool:
        try:
            if not win32gui.IsWindowVisible(hwnd):
                return True
            title = win32gui.GetWindowText(hwnd) or ""
            if "Sky弹琴助手" not in title:
                return True
            _tid, pid = win32process.GetWindowThreadProcessId(hwnd)
            if not pid or int(pid) == own_pid:
                return True
            try:
                name = psutil.Process(pid).name()
            except Exception:
                return True
            if "弹琴助手" in name:
                found.append(int(hwnd))
        except Exception:
            pass
        return True

    # 首次实例刚就绪时 WebView 窗口可能还在创建：最多重试约 2.4 秒再放弃
    for _attempt in range(16):
        try:
            found.clear()
            win32gui.EnumWindows(_cb, None)
        except Exception:
            pass
        if found:
            break
        _time.sleep(0.15)
    if not found:
        return False
    target = found[0]
    try:
        if win32gui.IsIconic(target):
            win32gui.ShowWindow(target, win32con.SW_RESTORE)
        else:
            win32gui.ShowWindow(target, win32con.SW_SHOW)
    except Exception:
        pass
    # SetForegroundWindow 在前台锁定时会抛 pywintypes.error（不是返回 False），必须单独容错，
    # 否则后面的 Alt 解锁 / AttachThreadInput 兜底不会执行。
    try:
        win32gui.SetForegroundWindow(target)
        win32gui.BringWindowToTop(target)
    except Exception:
        pass
    try:
        win32gui.FlashWindow(target, True)
    except Exception:
        pass
    _time.sleep(0.08)
    if int(win32gui.GetForegroundWindow() or 0) != target:
        try:
            win32api.keybd_event(win32con.VK_MENU, 0, 0, 0)
            win32api.keybd_event(win32con.VK_MENU, 0, win32con.KEYEVENTF_KEYUP, 0)
            win32gui.SetForegroundWindow(target)
        except Exception:
            pass
    if int(win32gui.GetForegroundWindow() or 0) != target:
        attached = False
        cur_tid = 0
        fg_tid = 0
        try:
            cur_tid = int(win32api.GetCurrentThreadId())
            fg = win32gui.GetForegroundWindow()
            if fg:
                fg_tid = int(win32process.GetWindowThreadProcessId(fg)[0])
            if fg_tid and fg_tid != cur_tid:
                attached = bool(win32process.AttachThreadInput(cur_tid, fg_tid, True))
            win32gui.BringWindowToTop(target)
            win32gui.SetForegroundWindow(target)
        except Exception:
            pass
        finally:
            if attached:
                try:
                    win32process.AttachThreadInput(cur_tid, fg_tid, False)
                except Exception:
                    pass
    return True


def _make_controller(register_hotkeys: bool) -> Any:
    from .controller import AppController
    ctrl = AppController()
    if register_hotkeys:
        try:
            ok, err = ctrl.register_hotkeys()
            if not ok:
                _log("hotkeys register failed: %s" % err)
                ctrl._set_notice("全局热键 F5 / F7 注册失败（可能被其他程序占用或被安全软件拦截）。仍然可以点击界面按钮演奏。", "warn")
        except Exception as exc:
            _log("hotkeys register exception: %s\n%s" % (exc, traceback.format_exc()))
    return ctrl


def _start_server(ctrl: Any, port: int) -> tuple[Any, str]:
    from .server import create_server
    httpd = create_server(ctrl, host="127.0.0.1", port=port)
    actual_port = int(httpd.server_address[1])
    thread = threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.2}, name="sky-http", daemon=True)
    thread.start()
    url = "http://127.0.0.1:%d/" % actual_port
    try:
        (paths.user_data_dir() / "server-url.txt").write_text(url, encoding="utf-8")
    except Exception:
        pass
    return httpd, url


def _run_server_only(ctrl: Any, httpd: Any, url: str) -> int:
    print("Sky弹琴助手 本地服务已启动: %s" % url, flush=True)
    _log("server-only started at %s" % url)
    try:
        while True:
            time.sleep(0.5)
    except KeyboardInterrupt:
        print("\n正在退出…", flush=True)
    finally:
        try:
            httpd.shutdown()
        except Exception:
            pass
        try:
            ctrl.shutdown()
        except Exception:
            pass
    return 0


def _window_geometry_visible(x: int, y: int, width: int, height: int) -> bool:
    """窗口位置是否在虚拟桌面内可见（排除最小化/离屏哨兵坐标如 -21332、-32000）。"""
    try:
        import ctypes
        u = ctypes.windll.user32
        vx, vy = int(u.GetSystemMetrics(76)), int(u.GetSystemMetrics(77))
        vw, vh = int(u.GetSystemMetrics(78)), int(u.GetSystemMetrics(79))
        if vw <= 0 or vh <= 0:
            vx, vy, vw, vh = 0, 0, 1920, 1080
        vis_w = min(x + width, vx + vw) - max(x, vx)
        vis_h = min(y + height, vy + vh) - max(y, vy)
        return vis_w >= 160 and vis_h >= 90
    except Exception:
        return -10000 < x < 10000 and -10000 < y < 10000


def _save_window_geometry(window: Any) -> None:
    """关窗时保存窗口位置/大小；窗口已销毁时属性可能为 None，逐项容错、不刷错误日志。"""
    try:
        geo: dict[str, Any] = {}
        for key in ("width", "height", "x", "y"):
            try:
                v = getattr(window, key)
                if v is not None:
                    geo[key] = int(v)
            except Exception:
                pass
        if not geo:
            return
        try:
            w = int(geo.get("width") or 0); h = int(geo.get("height") or 0)
            if "x" in geo or "y" in geo:
                x = int(geo.get("x", 0)); y = int(geo.get("y", 0))
                if not _window_geometry_visible(x, y, max(w, 1024), max(h, 680)):
                    geo.pop("x", None); geo.pop("y", None)
                    _log("skip off-screen window position %s,%s" % (x, y))
        except Exception:
            geo.pop("x", None); geo.pop("y", None)
        if not geo:
            return
        cfg = paths.load_config()
        cur = cfg.get("window") or {}
        cur.update(geo)
        cfg["window"] = cur
        paths.save_config(cfg)
    except Exception as exc:
        _log("save window geometry failed: %s" % exc)


def _run_desktop(ctrl: Any, url: str, debug: bool = False) -> int:
    try:
        import webview  # type: ignore
    except Exception as exc:
        _log("import webview failed: %s\n%s" % (exc, traceback.format_exc()))
        return _run_browser_fallback(ctrl, url, "pywebview 组件加载失败")
    cfg = paths.load_config()
    win = cfg.get("window") or {}
    try:
        width = max(1024, int(win.get("width") or 1200))
        height = max(680, int(win.get("height") or 800))
    except Exception:
        width, height = 1200, 800
    kwargs: dict[str, Any] = {
        "title": paths.APP_NAME,
        "url": url,
        "width": width,
        "height": height,
        "min_size": (1024, 680),
        "background_color": "#F4F8FF",
        "resizable": True,
        "text_select": True,
        "confirm_close": False,
    }
    try:
        if win.get("x") is not None and win.get("y") is not None:
            wx, wy = int(win["x"]), int(win["y"])
            if _window_geometry_visible(wx, wy, width, height):
                kwargs["x"] = wx
                kwargs["y"] = wy
            else:
                _log("ignored off-screen saved window position %s,%s; centering" % (wx, wy))
    except Exception:
        pass
    try:
        window = webview.create_window(**kwargs)
    except Exception as exc:
        _log("create_window failed: %s\n%s" % (exc, traceback.format_exc()))
        return _run_browser_fallback(ctrl, url, "桌面窗口创建失败")

    def _on_closing(*args: Any) -> None:
        _save_window_geometry(window)

    try:
        window.events.closing += _on_closing
    except Exception as exc:
        _log("bind closing event failed: %s" % exc)
    start_kwargs: dict[str, Any] = {"debug": bool(debug), "private_mode": True}
    try:
        start_kwargs["storage_path"] = str(paths.webview_storage_dir())
    except Exception:
        pass
    try:
        import inspect
        params = inspect.signature(webview.start).parameters
        icon = paths.web_dir() / "app.ico"
        if "icon" in params and icon.is_file():
            start_kwargs["icon"] = str(icon)
    except Exception:
        pass
    try:
        webview.start(**start_kwargs)
    except Exception as exc:
        _log("webview.start failed: %s\n%s" % (exc, traceback.format_exc()))
        return _run_browser_fallback(ctrl, url, "桌面窗口启动失败")
    finally:
        _save_window_geometry(window)
    return 0


def _run_browser_fallback(ctrl: Any, url: str, reason: str) -> int:
    _log("fallback to browser: %s" % reason)
    try:
        webbrowser.open(url)
    except Exception:
        pass
    print("Sky弹琴助手 已启动: %s" % url, flush=True)
    print("（%s，已改用系统浏览器打开界面；关闭本窗口或按 Ctrl+C 退出）" % reason, flush=True)
    try:
        while True:
            time.sleep(0.5)
    except KeyboardInterrupt:
        pass
    return 0


def main(argv: list[str] | None = None) -> None:
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] == "--run-ytdlp":
        _run_ytdlp(argv[1:])
        return
    parser = _build_arg_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        raise SystemExit(exc.code)
    if args.worker:
        from . import worker
        raise SystemExit(worker.main(args.worker))
    global _instance_mutex_handle
    if not args.server_only and not args.browser:
        # 打包版桌面模式：光遇 PC 通常以管理员运行，自动弹琴需要同等级权限；未提权则先尝试 UAC 提权重启。
        if paths.is_frozen() and os.name == "nt" and not args.no_elevate and not _is_elevated():
            _log("not elevated; requesting administrator privileges via UAC")
            if _relaunch_elevated():
                return
            _log("elevation request was cancelled or failed; continuing non-elevated")
        handle, already = _acquire_single_instance()
        if already:
            ok = _activate_existing_window()
            _log("another instance is already running; activated existing window=%s; exiting" % ok)
            return
        _instance_mutex_handle = handle  # 进程存活期间保持句柄，退出时由系统释放
    register_hotkeys = (not args.no_hotkeys) and ((not args.server_only) or args.hotkeys)
    ctrl = _make_controller(register_hotkeys)
    if not args.server_only and os.name == "nt" and not _is_elevated():
        try:
            ctrl._set_notice("当前不是以管理员身份运行：光遇若以管理员权限运行，自动弹琴的按键与 F5/F7 热键将无法作用于游戏。请关闭后重新以管理员身份运行（或在 UAC 提示中选「是」）。", "warn")
        except Exception:
            pass
    httpd = None
    overlay = None
    def _overlay_hook(enabled: bool) -> None:
        nonlocal overlay
        try:
            if enabled and overlay is None and not args.server_only:
                from .overlay_pro import OverlayBar
                bar = OverlayBar(url)
                if bar.start():
                    overlay = bar
                    _log("overlay started: hwnd=%s" % getattr(bar, "hwnd", None))
                else:
                    _log("overlay start failed: %s" % (getattr(bar, "last_error", "") or "unknown"))
                    try: ctrl._set_notice("透明悬浮控制条创建失败：%s" % (getattr(bar, "last_error", "") or "当前系统不支持叠加窗口"), "warn")
                    except Exception: pass
            elif not enabled and overlay is not None:
                _log("overlay stopping")
                try: overlay.stop()
                except Exception: pass
                overlay = None
        except Exception as exc:
            _log("overlay hook error: %s" % exc)
            try: overlay = None
            except Exception: pass
    try:
        httpd, url = _start_server(ctrl, args.port)
        _log("started: url=%s server_only=%s browser=%s" % (url, args.server_only, args.browser))
        try: ctrl.set_overlay_hook(_overlay_hook)
        except Exception as exc: _log("overlay init failed: %s" % exc)
        if args.server_only:
            raise SystemExit(_run_server_only(ctrl, httpd, url))
        if args.browser:
            raise SystemExit(_run_browser_fallback(ctrl, url, "已指定 --browser"))
        raise SystemExit(_run_desktop(ctrl, url, debug=args.debug))
    except SystemExit:
        raise
    except KeyboardInterrupt:
        raise SystemExit(0)
    except Exception as exc:
        _log("fatal: %s\n%s" % (exc, traceback.format_exc()))
        raise SystemExit(1)
    finally:
        try:
            if overlay is not None:
                overlay.stop(); overlay = None
        except Exception:
            pass
        try:
            ctrl.shutdown()
        except Exception:
            pass
        if httpd is not None:
            try:
                httpd.shutdown()
            except Exception:
                pass
            try:
                httpd.server_close()
            except Exception:
                pass


if __name__ == "__main__":
    main()
