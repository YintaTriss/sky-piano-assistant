# -*- coding: utf-8 -*-
"""winutil 窗口查找回归：不能把本软件自己的「Sky弹琴助手.exe」当成光遇。"""
from __future__ import annotations

import os
from types import SimpleNamespace

from sky_helper import winutil


class FakeGui:
    def IsWindowVisible(self, hwnd):
        return True

    def IsWindowEnabled(self, hwnd):
        return True

    def EnumWindows(self, cb, extra):
        for hwnd in self.hwnds:
            if cb(hwnd, extra) is False:
                break

    def GetWindowText(self, hwnd):
        return self.titles.get(hwnd, "")

    def GetForegroundWindow(self):
        return 0


def _install(monkeypatch, windows):
    """windows: list[(hwnd, pid, name)]"""
    gui = FakeGui()
    gui.hwnds = [w[0] for w in windows]
    gui.titles = {w[0]: w[2] for w in windows}
    names = {w[1]: w[2] for w in windows}
    procs = SimpleNamespace(Process=lambda pid: SimpleNamespace(name=lambda: names[pid]))
    fake_proc = SimpleNamespace(GetWindowThreadProcessId=lambda hwnd: (1, {w[0]: w[1] for w in windows}[hwnd]))
    monkeypatch.setattr(winutil, "_load_gui_modules", lambda: (gui, fake_proc, SimpleNamespace(), procs))


def test_own_app_named_sky_helper_is_never_treated_as_game(monkeypatch):
    own = os.getpid()
    _install(monkeypatch, [
        (100, own, "Sky弹琴助手.exe"),          # 本进程
        (101, own + 77777, "Sky弹琴助手.exe"),  # 另一个本软件实例 / worker
    ])
    assert winutil.find_sky_window() is None
    info = winutil.get_sky_window_info()
    assert info["detected"] is False


def test_real_sky_exe_preferred_over_own_window(monkeypatch):
    own = os.getpid()
    _install(monkeypatch, [
        (100, own, "Sky弹琴助手.exe"),
        (101, own + 77777, "Sky弹琴助手.exe"),
        (200, own + 88888, "Sky.exe"),
    ])
    assert winutil.find_sky_window() == 200
    info = winutil.get_sky_window_info()
    assert info["detected"] is True
    assert info["title"] == "Sky.exe"


def test_sky_game_by_chinese_name_still_detected(monkeypatch):
    own = os.getpid()
    _install(monkeypatch, [(300, own + 99999, "光遇.exe")])
    assert winutil.find_sky_window() == 300


def test_only_own_windows_and_unrelated_processes(monkeypatch):
    own = os.getpid()
    _install(monkeypatch, [
        (100, own, "python.exe"),
        (101, own + 1, "Sky弹琴助手.exe"),
        (102, own + 2, "notepad.exe"),
    ])
    assert winutil.find_sky_window() is None
