# -*- coding: utf-8 -*-
"""路径与配置：开发环境 / PyInstaller 冻结环境 / 用户数据目录。"""
from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path
from typing import Any

APP_NAME = "Sky弹琴助手"
APP_ID = "SkyHelper"
VERSION = "1.0.0"


def is_frozen() -> bool:
    return bool(getattr(sys, "frozen", False))


def resource_dir() -> Path:
    """静态资源根目录：开发时是项目根；打包后是 PyInstaller 的 _MEIPASS。"""
    if is_frozen():
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            return Path(meipass)
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parents[2]


def web_dir() -> Path:
    return resource_dir() / "web"


def builtin_library_dir() -> Path:
    return resource_dir() / "assets" / "library"


def user_data_dir() -> Path:
    """用户数据根目录。测试/便携可用环境变量 SKY_HELPER_USER_DIR 覆盖。"""
    override = os.environ.get("SKY_HELPER_USER_DIR")
    if override:
        base = Path(override).expanduser()
    else:
        appdata = os.environ.get("APPDATA")
        if appdata:
            base = Path(appdata) / APP_ID
        else:
            base = Path.home() / "AppData" / "Roaming" / APP_ID
    base.mkdir(parents=True, exist_ok=True)
    return base


def config_path() -> Path:
    return user_data_dir() / "config.json"


def favorites_path() -> Path:
    return user_data_dir() / "favorites.json"


def user_library_dir() -> Path:
    p = user_data_dir() / "library"
    p.mkdir(parents=True, exist_ok=True)
    return p


def uploads_dir() -> Path:
    p = user_data_dir() / "uploads"
    p.mkdir(parents=True, exist_ok=True)
    return p


def jobs_dir() -> Path:
    p = user_data_dir() / "jobs"
    p.mkdir(parents=True, exist_ok=True)
    return p


def logs_dir() -> Path:
    p = user_data_dir() / "logs"
    p.mkdir(parents=True, exist_ok=True)
    return p


def webview_storage_dir() -> Path:
    p = user_data_dir() / "webview"
    p.mkdir(parents=True, exist_ok=True)
    return p


def home_dir() -> Path:
    """用户主目录（对缺失 USERPROFILE 的极端环境做回退）。"""
    try:
        return Path.home()
    except Exception:
        pass
    for key in ("USERPROFILE", "HOME"):
        v = os.environ.get(key)
        if v:
            return Path(v)
    drive, rest = os.environ.get("HOMEDRIVE"), os.environ.get("HOMEPATH")
    if drive and rest:
        return Path(drive + rest)
    return Path(os.environ.get("LOCALAPPDATA") or ".").parent.parent


def default_output_dir() -> Path:
    """扒谱默认输出目录：我的音乐/Sky弹琴助手。"""
    return home_dir() / "Music" / APP_NAME


def temp_dir() -> Path:
    p = Path(tempfile.gettempdir()) / APP_ID
    p.mkdir(parents=True, exist_ok=True)
    return p


DEFAULT_CONFIG: dict[str, Any] = {
    "window": {"width": 1200, "height": 800},
}


def load_config() -> dict[str, Any]:
    cfg: dict[str, Any] = json.loads(json.dumps(DEFAULT_CONFIG))
    try:
        raw = json.loads(config_path().read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            win = raw.get("window")
            if isinstance(win, dict):
                cfg["window"].update({k: v for k, v in win.items() if isinstance(v, (int, float))})
            cfg.update({k: v for k, v in raw.items() if k != "window"})
    except Exception:
        pass
    return cfg


def save_config(cfg: dict[str, Any]) -> None:
    try:
        p = config_path()
        tmp = p.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, p)
    except Exception:
        pass


def dev_src_dir() -> Path:
    return Path(__file__).resolve().parents[1]
