# -*- coding: utf-8 -*-
"""本地 HTTP 服务：静态前端 + JSON API（只监听 127.0.0.1，随机端口由 app.py 分配）。"""
from __future__ import annotations

import json
import os
import threading
import time
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit

from . import paths

_MIME = {
    ".html": "text/html; charset=utf-8",
    ".htm": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".mjs": "application/javascript; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".ico": "image/x-icon",
    ".woff2": "font/woff2",
    ".woff": "font/woff",
    ".ttf": "font/ttf",
    ".txt": "text/plain; charset=utf-8",
}


def _log_error(text: str) -> None:
    try:
        with open(paths.logs_dir() / "server.log", "a", encoding="utf-8") as f:
            f.write("[%s] %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), text))
    except Exception:
        pass


def _error_obj(code: str, message: str) -> dict[str, Any]:
    return {"ok": False, "error": {"code": code, "message": message}}


class SkyHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, addr: tuple[str, int], handler: type, controller: Any, web_dir: Path):
        self.controller = controller
        self.web_dir = Path(web_dir)
        super().__init__(addr, handler)


def make_handler() -> type:
    class Handler(BaseHTTPRequestHandler):
        server_version = "SkyHelper/" + paths.VERSION
        protocol_version = "HTTP/1.1"

        # 安静：不往控制台刷访问日志
        def log_message(self, fmt: str, *args: Any) -> None:  # noqa: A003
            pass

        @property
        def ctrl(self) -> Any:
            return self.server.controller  # type: ignore[attr-defined]

        def _send(self, status: int, body: bytes, content_type: str) -> None:
            try:
                self.send_response(status)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.send_header("Connection", "close")
                self.end_headers()
                if self.command != "HEAD":
                    self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                pass

        def _json(self, obj: dict[str, Any], status: int = 200) -> None:
            try:
                body = json.dumps(obj, ensure_ascii=False, default=str).encode("utf-8")
            except Exception as exc:
                body = json.dumps(_error_obj("INTERNAL", "响应序列化失败：%s" % exc), ensure_ascii=False).encode("utf-8")
                status = 500
            self._send(status, body, "application/json; charset=utf-8")

        # -------------------------------------------------------------- GET
        def do_GET(self) -> None:  # noqa: N802
            try:
                parts = urlsplit(self.path)
                path = parts.path or "/"
                qs = parse_qs(parts.query)
                ctrl = self.ctrl
                if path == "/api/health":
                    return self._json({"ok": True, "name": paths.APP_NAME, "version": paths.VERSION})
                if path == "/api/bootstrap":
                    return self._json(ctrl.bootstrap())
                if path == "/api/job":
                    return self._json(ctrl.job_status())
                if path == "/api/library":
                    scope = (qs.get("scope") or ["all"])[0]
                    q = (qs.get("q") or [""])[0]
                    return self._json(ctrl.library_list(scope, q))
                if path == "/api/player":
                    return self._json(ctrl.player_state())
                if path == "/api/pick-file":
                    kind = (qs.get("kind") or ["media"])[0]
                    return self._json(ctrl.pick_file(kind))
                if path == "/api/pick-folder":
                    return self._json(ctrl.pick_folder())
                if path.startswith("/api/"):
                    return self._json(_error_obj("NOT_FOUND", "接口不存在：%s" % path), 404)
                return self._serve_static(path)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                return
            except Exception as exc:
                _log_error("GET %s 失败：%s\n%s" % (getattr(self, "path", "?"), exc, traceback.format_exc()))
                return self._json(_error_obj("INTERNAL", "服务器内部错误：%s" % exc), 500)

        def do_HEAD(self) -> None:  # noqa: N802
            self.do_GET()

        def _serve_static(self, path: str) -> None:
            web = self.server.web_dir  # type: ignore[attr-defined]
            rel = unquote(path.lstrip("/")) or "index.html"
            if rel == "":
                rel = "index.html"
            try:
                base = web.resolve()
                candidate = (base / rel).resolve()
                candidate.relative_to(base)
            except Exception:
                return self._json(_error_obj("FORBIDDEN", "非法路径"), 403)
            if not candidate.is_file():
                candidate = base / "index.html"
            if not candidate.is_file():
                body = ("<!doctype html><meta charset=\"utf-8\"><h1>Sky弹琴助手</h1><p>前端资源缺失（web/index.html）。</p>").encode("utf-8")
                return self._send(200, body, "text/html; charset=utf-8")
            try:
                data = candidate.read_bytes()
            except Exception as exc:
                return self._json(_error_obj("INTERNAL", "读取静态文件失败：%s" % exc), 500)
            ctype = _MIME.get(candidate.suffix.lower(), "application/octet-stream")
            return self._send(200, data, ctype)

        # -------------------------------------------------------------- POST
        def _read_json(self) -> dict[str, Any] | None:
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except Exception:
                length = 0
            if length <= 0:
                return {}
            if length > 2 * 1024 * 1024:
                return None
            try:
                raw = self.rfile.read(length)
                data = json.loads(raw.decode("utf-8"))
            except Exception:
                return None
            if not isinstance(data, dict):
                return None
            return data

        def do_POST(self) -> None:  # noqa: N802
            try:
                parts = urlsplit(self.path)
                path = parts.path or "/"
                qs = parse_qs(parts.query)
                ctrl = self.ctrl
                if path == "/api/upload":
                    name = (qs.get("name") or ["upload.bin"])[0]
                    try:
                        length = int(self.headers.get("Content-Length") or 0)
                    except Exception:
                        length = 0
                    return self._json(ctrl.save_upload(name, self.rfile, length))
                if path == "/api/job/cancel":
                    return self._json(ctrl.job_cancel())
                if path == "/api/player/pause":
                    return self._json(ctrl.pause())
                if path == "/api/player/resume":
                    return self._json(ctrl.resume())
                if path == "/api/player/stop":
                    return self._json(ctrl.stop())
                if path == "/api/player/next":
                    self._read_json()
                    return self._json(ctrl.next_track())
                if path == "/api/player/previous":
                    self._read_json()
                    return self._json(ctrl.previous_track())
                if path == "/api/player/mode":
                    body = self._read_json()
                    if body is None:
                        return self._json(_error_obj("BAD_REQUEST", "请求内容不是合法的 JSON"), 400)
                    return self._json(ctrl.set_player_mode(body))
                routes = {
                    "/api/transcribe": ctrl.transcribe,
                    "/api/favorite": ctrl.favorite,
                    "/api/selection": ctrl.select,
                    "/api/play": ctrl.play,
                    "/api/preview": ctrl.preview_song,
                    "/api/library/delete": ctrl.delete_song,
                    "/api/library/order": ctrl.reorder_library,
                    "/api/library/meta": ctrl.update_library_meta,
                    "/api/open": ctrl.open_path,
                    "/api/open-url": ctrl.open_url,
                    "/api/gpu/setup": ctrl.setup_gpu_bridge,
                    "/api/player/seek": ctrl.seek,
                }
                if path in routes:
                    body = self._read_json()
                    if body is None:
                        return self._json(_error_obj("BAD_REQUEST", "请求内容不是合法的 JSON"), 400)
                    return self._json(routes[path](body))
                if path.startswith("/api/"):
                    return self._json(_error_obj("NOT_FOUND", "接口不存在：%s" % path), 404)
                return self._json(_error_obj("NOT_FOUND", "接口不存在：%s" % path), 404)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                return
            except Exception as exc:
                _log_error("POST %s 失败：%s\n%s" % (getattr(self, "path", "?"), exc, traceback.format_exc()))
                return self._json(_error_obj("INTERNAL", "服务器内部错误：%s" % exc), 500)

    return Handler


def create_server(controller: Any, host: str = "127.0.0.1", port: int = 0, web_dir: Path | str | None = None) -> SkyHTTPServer:
    wd = Path(web_dir) if web_dir is not None else paths.web_dir()
    return SkyHTTPServer((host, int(port)), make_handler(), controller, wd)
