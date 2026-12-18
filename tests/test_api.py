# -*- coding: utf-8 -*-
"""Lead 端到端：HTTP API + 控制器 + 真实曲库/转谱子进程/播放编排。"""
from __future__ import annotations

import json
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from types import SimpleNamespace

import pytest

from sky_helper import winutil
from sky_helper.controller import AppController
from sky_helper.keys import RecordingKeyboard
from sky_helper.library import Library
from sky_helper.player import PlayerEngine
from sky_helper.server import create_server

ROOT = Path(__file__).resolve().parents[1]
FIXTURE_MIDI = ROOT / "tests" / "fixtures" / "flower-dance.mid"
FIXTURE_WAV = ROOT / "tests" / "fixtures" / "local-melody.wav"


def write_sheet(path: Path, title: str, notes, author: str = "", transcribed: str = "", bpm: float = 120, pitch: int = 0) -> None:
    song = [{
        "name": title, "author": author, "arrangedBy": "", "transcribedBy": transcribed, "permission": "",
        "isComposed": True, "bpm": bpm, "bitsPerPage": 16, "pitchLevel": pitch, "isEncrypted": False,
        "songNotes": [{"time": t, "key": k} for t, k in notes],
    }]
    path.write_bytes(json.dumps(song, ensure_ascii=False).encode("utf-16"))


def call(base: str, method: str, path: str, body=None, raw: bytes | None = None, headers: dict | None = None, timeout: float = 120):
    data = raw if raw is not None else (json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None)
    h = {"Content-Type": "application/json; charset=utf-8"}
    if headers:
        h.update(headers)
    req = urllib.request.Request(base + path, data=data, method=method, headers=h)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode("utf-8"))


def wait_job(base: str, timeout: float = 90) -> dict:
    t0 = time.time()
    last = None
    while time.time() - t0 < timeout:
        st, data = call(base, "GET", "/api/job")
        job = data.get("job")
        last = job
        if job is not None and job["state"] != "running":
            return job
        time.sleep(0.15)
    raise AssertionError("job did not finish in %.0fs: %r" % (timeout, last))


@pytest.fixture()
def app(tmp_path, monkeypatch):
    data = tmp_path / "data"
    monkeypatch.setenv("SKY_HELPER_USER_DIR", str(data))
    builtin = tmp_path / "builtin"
    builtin.mkdir()
    user_dir = data / "library"
    user_dir.mkdir(parents=True)
    write_sheet(builtin / "晴天.json", "晴天", [(0, "1Key0"), (0, "1Key5"), (300, "1Key7"), (600, "1Key14")], author="周杰伦", transcribed="测试", bpm=300)
    write_sheet(builtin / "小星星.json", "小星星", [(0, "1Key0"), (200, "1Key0"), (400, "1Key2")], bpm=120)
    (builtin / "坏谱.json").write_text("this is not json", encoding="utf-8")
    lib = Library(builtin, user_dir, data / "favorites.json")
    rec = RecordingKeyboard()
    player = PlayerEngine(key_backend=rec, countdown_s=0.0, hold_ms=10)
    monkeypatch.setattr(winutil, "find_sky_window", lambda: None)
    monkeypatch.setattr(winutil, "get_sky_window_info", lambda: {"detected": False, "title": ""})
    ctrl = AppController(library=lib, player=player)
    httpd = create_server(ctrl, port=0, web_dir=ROOT / "web")
    thread = threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    thread.start()
    base = "http://127.0.0.1:%d" % httpd.server_address[1]
    ctx = SimpleNamespace(base=base, ctrl=ctrl, lib=lib, rec=rec, player=player, data=data, tmp=tmp_path, builtin=builtin, user_dir=user_dir)
    try:
        yield ctx
    finally:
        ctrl.jobs.shutdown()
        httpd.shutdown()
        httpd.server_close()
        try:
            ctrl.shutdown()
        except Exception:
            pass


def test_bootstrap_and_static(app):
    st, d = call(app.base, "GET", "/api/health")
    assert st == 200 and d["ok"] is True and d["version"]
    st, d = call(app.base, "GET", "/api/bootstrap")
    assert d["ok"] is True
    assert d["app"]["name"] == "Sky弹琴助手"
    assert d["hotkeys"] == {"start": "F5", "pause": "F6", "stop": "F7"}
    assert d["library"]["all"] == 2 and d["library"]["mine"] == 0 and d["library"]["favorites"] == 0
    assert d["library"]["skipped"] >= 1  # 坏谱.json 被跳过
    assert d["engine"]["cloudLimitMinutes"] == 15
    assert d["engine"]["local"]["available"] is True
    with urllib.request.urlopen(app.base + "/", timeout=10) as r:
        html = r.read().decode("utf-8", errors="replace")
        assert r.status == 200 and "text/html" in r.headers.get("Content-Type", "")
    assert "Sky弹琴助手" in html or "root" in html or "app" in html


def test_unknown_api(app):
    st, d = call(app.base, "GET", "/api/nope")
    assert d["ok"] is False and d["error"]["code"] == "NOT_FOUND"
    st, d = call(app.base, "POST", "/api/nope", {})
    assert d["ok"] is False and d["error"]["code"] == "NOT_FOUND"
    req = urllib.request.Request(app.base + "/api/favorite", data=b"{not json", method="POST", headers={"Content-Type": "application/json"})
    try:
        urllib.request.urlopen(req, timeout=10)
        raise AssertionError("should be 400")
    except urllib.error.HTTPError as e:
        assert e.code == 400
        body = json.loads(e.read().decode("utf-8"))
        assert body["error"]["code"] == "BAD_REQUEST"


def test_library_scopes_search_favorite(app):
    st, d = call(app.base, "GET", "/api/library?scope=all")
    assert d["ok"] and d["total"] == 2 and len(d["items"]) == 2
    ids = {it["id"]: it for it in d["items"]}
    assert "b:晴天.json" in ids and "b:小星星.json" in ids
    q = ids["b:晴天.json"]
    assert q["title"] == "晴天" and q["author"] == "周杰伦" and q["transcribedBy"] == "测试"
    assert q["source"] == "builtin" and q["favorite"] is False and q["noteCount"] == 4 and q["durationMs"] == 600
    assert q["bpm"] == 300 and q["pitchLevel"] == 0
    st, d = call(app.base, "GET", "/api/library?scope=all&q=" + urllib.parse.quote("小星"))
    assert d["total"] == 1 and d["items"][0]["title"] == "小星星"
    st, d = call(app.base, "GET", "/api/library?scope=all&q=" + urllib.parse.quote("周杰伦"))
    assert d["total"] == 1 and d["items"][0]["id"] == "b:晴天.json"
    st, d = call(app.base, "POST", "/api/favorite", {"id": "b:晴天.json", "favorite": True})
    assert d["ok"] and d["favorite"] is True and d["counts"]["favorites"] == 1
    st, d = call(app.base, "GET", "/api/library?scope=favorites")
    assert d["total"] == 1 and d["items"][0]["id"] == "b:晴天.json" and d["items"][0]["favorite"] is True
    st, d = call(app.base, "POST", "/api/favorite", {"id": "b:不存在.json", "favorite": True})
    assert d["ok"] is False and d["error"]["code"] == "NOT_FOUND"
    st, d = call(app.base, "POST", "/api/favorite", {"id": "b:晴天.json", "favorite": False})
    assert d["ok"] and d["counts"]["favorites"] == 0
    # 持久化
    assert json.loads((app.data / "favorites.json").read_text(encoding="utf-8")) == []


def test_selection(app):
    st, d = call(app.base, "POST", "/api/selection", {"id": "b:晴天.json"})
    assert d["ok"] and d["selectedId"] == "b:晴天.json"
    st, d = call(app.base, "GET", "/api/player")
    assert d["selectedId"] == "b:晴天.json" and d["player"]["state"] == "idle"
    assert d["sky"]["detected"] is False
    st, d = call(app.base, "POST", "/api/selection", {"id": "b:nope.json"})
    assert d["ok"] is False and d["error"]["code"] == "NOT_FOUND"
    st, d = call(app.base, "POST", "/api/selection", {"id": None})
    assert d["ok"] and d["selectedId"] is None


def test_transcribe_validation(app):
    st, d = call(app.base, "POST", "/api/transcribe", {})
    assert d["ok"] is False and d["error"]["code"] == "SOURCE_REQUIRED" and d["error"]["message"]
    st, d = call(app.base, "POST", "/api/transcribe", {"source": "C:/definitely/not/exist.mp3"})
    assert d["ok"] is False and d["error"]["code"] == "SOURCE_NOT_FOUND"
    st, d = call(app.base, "POST", "/api/transcribe", {"source": "https://example.com/v", "name": "a/b"})
    assert d["ok"] is False and d["error"]["code"] == "INVALID_NAME"
    st, d = call(app.base, "POST", "/api/transcribe", {"source": "https://example.com/v", "pitchLevel": 99})
    assert d["ok"] is False and d["error"]["code"] == "BAD_REQUEST"
    st, d = call(app.base, "GET", "/api/job")
    assert d["ok"] and d["job"] is None


def test_transcribe_end_to_end_midi(app):
    out_dir = app.tmp / "输出 目录"
    body = {"source": str(FIXTURE_MIDI), "name": "花之舞 端到端", "author": "DJ OKAWARI", "outDir": str(out_dir), "preview": True, "exportPng": False}
    st, d = call(app.base, "POST", "/api/transcribe", body)
    assert d["ok"] is True and d["job"]["state"] == "running" and d["job"]["stage"] in ("prepare", "sheet", "done")
    job = wait_job(app.base)
    assert job["state"] == "done", job
    assert job["stage"] == "done" and job["error"] is None
    res = job["result"]
    assert res and Path(res["outPath"]).is_file()
    assert res["outPath"] == str(out_dir / "花之舞 端到端.txt")
    assert res["title"] == "花之舞 端到端"
    assert res["songId"] == "m:花之舞 端到端.txt"
    assert res["pngPaths"] == [] and res["pngSkipped"] is False
    assert res["report"].startswith("已生成光遇琴谱")
    assert len(res["preview"]) > 0
    assert res["metrics"]["outNotes"] > 100 and res["metrics"]["pitchLevel"] == 0
    assert res["metrics"]["verify"]["encoding"].startswith("UTF-16")
    # 自动入库：我的曲谱 + 全部
    st, d = call(app.base, "GET", "/api/library?scope=mine")
    assert d["ok"] and d["total"] == 1
    mine = d["items"][0]
    assert mine["id"] == "m:花之舞 端到端.txt" and mine["title"] == "花之舞 端到端" and mine["source"] == "mine"
    assert mine["author"] == "DJ OKAWARI" and mine["noteCount"] > 100 and mine["durationMs"] > 1000
    assert mine["favorite"] is False and isinstance(mine["addedAt"], int)
    assert (app.user_dir / "花之舞 端到端.txt").is_file()
    # 排序：我的在前
    st, d = call(app.base, "GET", "/api/library?scope=all")
    assert d["total"] == 3 and d["items"][0]["source"] == "mine"
    # 收藏新谱
    st, d = call(app.base, "POST", "/api/favorite", {"id": mine["id"], "favorite": True})
    assert d["ok"] and d["counts"]["favorites"] == 1 and d["counts"]["mine"] == 1
    # 收藏的作品可播放（这里没有光遇窗口 → SKY_NOT_FOUND）
    st, d = call(app.base, "POST", "/api/selection", {"id": mine["id"]})
    assert d["ok"]
    st, d = call(app.base, "POST", "/api/play", {})
    assert d["ok"] is False and d["error"]["code"] == "SKY_NOT_FOUND"
    assert "光遇" in d["error"]["message"]
    st, d = call(app.base, "GET", "/api/player")
    assert d["player"]["state"] == "idle"
    assert d["notice"] is not None


def test_play_with_fake_window_pause_resume_stop(app, monkeypatch):
    monkeypatch.setattr(winutil, "find_sky_window", lambda: 424242)
    monkeypatch.setattr(winutil, "focus_sky_window", lambda hwnd=None: True)
    monkeypatch.setattr(winutil, "get_sky_window_info", lambda: {"detected": True, "title": "Sky"})
    # 无选中 → NO_SELECTION
    st, d = call(app.base, "POST", "/api/play", {})
    assert d["ok"] is False and d["error"]["code"] == "NO_SELECTION"
    # 选中《晴天》：0ms [Y,H] → 300ms [K] → 600ms [/]
    assert call(app.base, "POST", "/api/selection", {"id": "b:晴天.json"})[1]["ok"]
    st, d = call(app.base, "POST", "/api/play", {})
    assert d["ok"] is True, d
    assert d["player"]["state"] in ("playing", "counting") and d["sky"]["detected"] is True
    # 等进入 playing
    t0 = time.time()
    state = None
    while time.time() - t0 < 2:
        _, p = call(app.base, "GET", "/api/player")
        state = p["player"]["state"]
        if state == "playing":
            break
        time.sleep(0.01)
    assert state == "playing"
    # 演奏中再次 play → ALREADY_PLAYING
    st, d = call(app.base, "POST", "/api/play", {})
    assert d["ok"] is False and d["error"]["code"] == "ALREADY_PLAYING"
    time.sleep(0.12)
    st, d = call(app.base, "POST", "/api/player/pause")
    assert d["ok"] and d["player"]["state"] == "paused"
    _, p1 = call(app.base, "GET", "/api/player")
    time.sleep(0.2)
    _, p2 = call(app.base, "GET", "/api/player")
    assert p2["player"]["state"] == "paused"
    assert abs(p2["player"]["positionMs"] - p1["player"]["positionMs"]) < 5
    # F5 语义：暂停时 /api/play 相当于继续
    st, d = call(app.base, "POST", "/api/play", {})
    assert d["ok"] is True and d["player"]["state"] in ("playing", "finished")
    st, d = call(app.base, "POST", "/api/player/stop")
    assert d["ok"] and d["player"]["state"] in ("stopped", "finished")
    assert app.player.wait_done(2.0)
    st, d = call(app.base, "GET", "/api/player")
    assert d["player"]["state"] in ("stopped", "finished")
    assert not getattr(app.rec, "pressed", set())


def test_upload_endpoint(app):
    name = "我的 本地音频.mid"
    data = FIXTURE_MIDI.read_bytes()
    st, d = call(app.base, "POST", "/api/upload?name=" + urllib.parse.quote(name), raw=data, headers={"Content-Type": "application/octet-stream"})
    assert d["ok"] is True and d["size"] == len(data) and d["name"] == name
    p = Path(d["path"])
    assert p.is_file() and p.read_bytes() == data
    assert p.parent == app.data / "uploads"
    # 路径穿越文件名被清洗
    st, d2 = call(app.base, "POST", "/api/upload?name=" + urllib.parse.quote("..\\..\\evil.txt"), raw=b"hello", headers={"Content-Type": "application/octet-stream"})
    assert d2["ok"] is True and Path(d2["path"]).parent == app.data / "uploads" and Path(d2["path"]).name.endswith("evil.txt")
    # 空文件拒绝
    st, d3 = call(app.base, "POST", "/api/upload?name=x.bin", raw=b"", headers={"Content-Type": "application/octet-stream"})
    assert d3["ok"] is False and d3["error"]["code"] == "BAD_REQUEST"


def test_open_errors(app):
    st, d = call(app.base, "POST", "/api/open", {"path": str(app.tmp / "不存在.txt")})
    assert d["ok"] is False and d["error"]["code"] == "NOT_FOUND"
    st, d = call(app.base, "POST", "/api/open", {"path": ""})
    assert d["ok"] is False and d["error"]["code"] == "BAD_REQUEST"
    st, d = call(app.base, "POST", "/api/open", {})
    assert d["ok"] is False and d["error"]["code"] == "BAD_REQUEST"


def test_job_cancel_endpoint(tmp_path, monkeypatch):
    import subprocess
    import sys
    data = tmp_path / "data2"
    monkeypatch.setenv("SKY_HELPER_USER_DIR", str(data))
    builtin = tmp_path / "b2"
    builtin.mkdir()
    write_sheet(builtin / "x.json", "x", [(0, "1Key0")])
    lib = Library(builtin, data / "library", data / "favorites.json")

    def fake_launcher(payload_path, log_path, job_dir):
        return subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    from sky_helper.jobs import TranscriptionJobs
    ctrl = AppController(library=lib, jobs=TranscriptionJobs(library=lib, launcher=fake_launcher), player=PlayerEngine(key_backend=RecordingKeyboard(), countdown_s=0.0, hold_ms=5))
    httpd = create_server(ctrl, port=0, web_dir=ROOT / "web")
    threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
    base = "http://127.0.0.1:%d" % httpd.server_address[1]
    try:
        st, d = call(base, "POST", "/api/transcribe", {"source": str(FIXTURE_MIDI), "name": "取消", "outDir": str(tmp_path / "o")})
        assert d["ok"] and d["job"]["state"] == "running"
        st, d2 = call(base, "POST", "/api/transcribe", {"source": str(FIXTURE_MIDI), "name": "再来", "outDir": str(tmp_path / "o")})
        assert d2["ok"] is True and d2["job"]["state"] == "queued"
        time.sleep(0.25)
        t0 = time.monotonic()
        st, d = call(base, "POST", "/api/job/cancel")
        assert time.monotonic() - t0 < 6
        assert d["ok"] and d["job"]["state"] == "cancelled", d
    finally:
        httpd.shutdown()
        httpd.server_close()
        ctrl.shutdown()


def test_transcribe_always_local_wav(app):
    out_dir = app.tmp / "本地输出 目录"
    body = {"source": str(FIXTURE_WAV), "name": "本地转谱 端到端", "alwaysLocal": True, "outDir": str(out_dir), "preview": True, "exportPng": False}
    st, d = call(app.base, "POST", "/api/transcribe", body)
    assert d["ok"] is True and d["job"]["state"] == "running", d
    job = wait_job(app.base)
    assert job["state"] == "done", job
    res = job["result"]
    assert res["engine"] == "local"
    assert res["metrics"]["engine"] == "local" and res["metrics"]["localNotes"] >= 8
    assert res["metrics"]["outNotes"] >= 8 and res["metrics"]["srcNotes"] >= 8
    assert "本地 Basic Pitch" in res["report"] and "本机转谱" in res["report"]
    assert res["outPath"] == str(out_dir / "本地转谱 端到端.txt") and Path(res["outPath"]).is_file()
    assert res["songId"] == "m:本地转谱 端到端.txt"
    logs = "\n".join(job["logs"])
    assert "[engine]" in logs and "engine=local" in logs
    st, d = call(app.base, "GET", "/api/library?scope=mine")
    assert d["ok"] and any(it["id"] == "m:本地转谱 端到端.txt" for it in d["items"])
    # 默认不传 alwaysLocal 时，短音频（9.5s）仍应选择云端（这里不真正联网：仅校验请求归一化）
    from sky_helper.jobs import normalize_request
    assert normalize_request({"source": str(FIXTURE_WAV)})["alwaysLocal"] is False


def test_background_play_mode_toggle(app):
    st, d = call(app.base, "POST", "/api/player/mode", {"background": True})
    assert st == 200 and d["ok"] is True and d["backgroundPlay"] is True, d
    st, d = call(app.base, "GET", "/api/player")
    assert d["ok"] is True and d["backgroundPlay"] is True, d
    st, d = call(app.base, "GET", "/api/bootstrap")
    assert d["ok"] is True and d["backgroundPlay"] is True, d
    # 缺参数/坏请求返回 ok:false，不改变当前模式
    st, d = call(app.base, "POST", "/api/player/mode", {})
    assert d["ok"] is False, d
    st, d = call(app.base, "GET", "/api/player")
    assert d["backgroundPlay"] is True
    # 关闭恢复前台模式
    st, d = call(app.base, "POST", "/api/player/mode", {"background": False})
    assert st == 200 and d["ok"] is True and d["backgroundPlay"] is False, d
    st, d = call(app.base, "GET", "/api/player")
    assert d["backgroundPlay"] is False
    # 伪造客户端：background 非布尔仍能安全归一化
    st, d = call(app.base, "POST", "/api/player/mode", {"background": 0})
    assert d["ok"] is True and d["backgroundPlay"] is False


def test_same_key_guard_mode_toggle(app):
    st, d = call(app.base, "GET", "/api/bootstrap")
    assert st == 200 and d.get("sameKeyGuard") == "off" and d.get("sameKeyGuardMs") == 300, d
    st, d = call(app.base, "POST", "/api/player/mode", {"sameKeyGuard": "octave"})
    assert st == 200 and d["ok"] and d["sameKeyGuard"] == "octave" and d["backgroundPlay"] is True, d
    st, d = call(app.base, "GET", "/api/player")
    assert d["sameKeyGuard"] == "octave" and d["sameKeyGuardMs"] == 300
    st, d = call(app.base, "POST", "/api/player/mode", {"sameKeyGuard": "bad"})
    assert d["ok"] is False and d.get("error", {}).get("code") == "BAD_REQUEST"
    st, d = call(app.base, "POST", "/api/player/mode", {"sameKeyGuard": "off", "background": True})
    assert d["ok"] and d["sameKeyGuard"] == "off" and d["backgroundPlay"] is True
    st, d = call(app.base, "POST", "/api/player/mode", {})
    assert d["ok"] is False


def test_preview_song_is_readonly_raw_score(app):
    st, d = call(app.base, "GET", "/api/library?scope=all&q=" + urllib.parse.quote("小星星"))
    target = next(it for it in d["items"] if it["title"] == "小星星")
    st, d = call(app.base, "POST", "/api/selection", {"id": target["id"]})
    assert d["ok"]
    st, d = call(app.base, "POST", "/api/preview", {"id": target["id"]})
    assert st == 200 and d["ok"] is True, d
    # 试听返回原谱全部音符（包括 200ms 重复的 Y，同键保护不会作用于试听）
    assert d["notes"] == [[0, "Y"], [200, "Y"], [400, "I"]], d
    assert d["noteCount"] == 3 and d["durationMs"] >= 400
    # 只读：不启动游戏演奏、不按键
    st, p = call(app.base, "GET", "/api/player")
    assert p["player"]["state"] in ("idle", "stopped") and p["player"]["eventIndex"] == 0
    assert app.rec.snapshot() == []


def test_delete_user_song_only(app):
    # 写入一首用户曲谱并刷新索引；删除后从曲库消失且返回计数更新
    p = app.user_dir / "待删除.txt"
    write_sheet(p, "待删除", [(0, "1Key0"), (400, "1Key2")])
    app.lib.reload_user()
    st, d = call(app.base, "GET", "/api/library?scope=mine")
    target = next(it for it in d["items"] if it["title"] == "待删除")
    assert p.is_file()
    st, d = call(app.base, "POST", "/api/library/delete", {"id": target["id"]})
    assert st == 200 and d["ok"] is True and d["deleted"]["title"] == "待删除", d
    assert not p.exists()
    st, d = call(app.base, "GET", "/api/library?scope=mine")
    assert all(it["id"] != target["id"] for it in d["items"])
    # 内置曲谱不可删除
    st, b = call(app.base, "GET", "/api/library?scope=all&q=" + urllib.parse.quote("晴天"))
    builtin = next(it for it in b["items"] if it["title"] == "晴天")
    st, d = call(app.base, "POST", "/api/library/delete", {"id": builtin["id"]})
    assert d["ok"] is False and d["error"]["code"] == "FORBIDDEN"
    assert (app.builtin / "晴天.json").is_file()
