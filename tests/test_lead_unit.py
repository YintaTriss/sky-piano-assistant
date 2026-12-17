# -*- coding: utf-8 -*-
"""Lead 自测：worker 协议、参数校验、任务管理器（真实子进程跑通 MIDI→琴谱；错误路径；取消）。"""
from __future__ import annotations

import json
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from sky_helper import paths
from sky_helper.jobs import JobError, TranscriptionJobs, extract_url, normalize_request
from sky_helper.worker import build_hints, classify_step, friendly_error_message

ROOT = Path(__file__).resolve().parents[1]
FIXTURE_MIDI = ROOT / "tests" / "fixtures" / "flower-dance.mid"


@pytest.fixture()
def user_dir(tmp_path, monkeypatch):
    d = tmp_path / "userdata"
    monkeypatch.setenv("SKY_HELPER_USER_DIR", str(d))
    return d


def test_classify_step():
    assert classify_step("完成", "sheet") == "done"
    assert classify_step("输入已经是 MIDI，跳过下载和转谱", "prepare") == "sheet"
    assert classify_step("正在转谱（音频 -> MIDI），这一步最慢…", "audio") == "transcribe"
    assert classify_step("正在转换成光遇 15 键琴谱…", "transcribe") == "sheet"
    assert classify_step("正在导出图片…", "sheet") == "png"
    assert classify_step("正在下载视频…", "prepare") == "audio"
    assert classify_step("某个未知提示", "transcribe") == "transcribe"


def test_build_hints():
    assert any("登录" in h for h in build_hints("ERROR: Sign in to confirm your age"))
    assert any("繁忙" in h or "限流" in h for h in build_hints("HTTP Error 429: Too Many Requests"))
    assert any("网络" in h for h in build_hints("Connection timed out"))
    assert any("下载失败" in h for h in build_hints("视频下载失败"))
    assert build_hints("")  # 至少一条兜底


def test_normalize_request_defaults(tmp_path):
    out = normalize_request({"source": "https://www.bilibili.com/video/BV1xx411c7mD"})
    assert out["source"].startswith("https://")
    assert out["name"] == "" and out["author"] == ""
    assert out["pitchLevel"] == 0 and out["maxPoly"] == 0 and out["grid"] == 0.25
    assert out["instruments"] is None
    assert out["png"] is False and out["pngMode"] == "keys" and out["pngLight"] is False and out["pngMaxRows"] == 8
    assert out["preview"] is False
    assert out["alwaysLocal"] is False
    assert out["outDir"] == str(paths.default_output_dir())
    assert out["name"] == ""  # 不传就由文件名/标题推断


def test_normalize_request_options(tmp_path):
    audio = tmp_path / "我的歌.mp3"
    audio.write_bytes(b"x")
    outp = tmp_path / "out"
    out = normalize_request({"source": str(audio), "name": " 晴天 ", "author": " 周杰伦 ", "pianoOnly": True, "exportPng": True, "pngMode": "numbers", "pngLight": True, "pngMaxRows": 0, "preview": True, "pitchLevel": 3, "maxPoly": 3, "grid": 0.5, "alwaysLocal": True, "outDir": str(outp)})
    assert out["source"] == str(audio.resolve())
    assert out["name"] == "晴天" and out["author"] == "周杰伦"
    assert out["instruments"] == ["acoustic_piano"]
    assert out["png"] is True and out["pngMode"] == "numbers" and out["pngLight"] is True and out["pngMaxRows"] == 0
    assert out["preview"] is True and out["pitchLevel"] == 3 and out["maxPoly"] == 3 and out["grid"] == 0.5
    assert out["outDir"] == str(outp.resolve())
    assert out["alwaysLocal"] is True


@pytest.mark.parametrize(
    "payload,code",
    [
        ({}, "SOURCE_REQUIRED"),
        ({"source": "   "}, "SOURCE_REQUIRED"),
        ({"source": str(Path("Z:/definitely/not/here.mp3"))}, "SOURCE_NOT_FOUND"),
        ({"source": "https://example.com/v", "name": "a/b"}, "INVALID_NAME"),
        ({"source": "https://example.com/v", "name": "a:b"}, "INVALID_NAME"),
        ({"source": "https://example.com/v", "pitchLevel": 12}, "BAD_REQUEST"),
        ({"source": "https://example.com/v", "maxPoly": -1}, "BAD_REQUEST"),
        ({"source": "https://example.com/v", "grid": 0}, "BAD_REQUEST"),
        ({"source": "https://example.com/v", "pngMaxRows": -1}, "BAD_REQUEST"),
        ({"source": "https://example.com/v", "outDir": "C:/bad<dir>"}, "INVALID_OUTDIR"),
    ],
)
def test_normalize_request_invalid(payload, code):
    with pytest.raises(JobError) as ei:
        normalize_request(payload)
    assert ei.value.code == code
    assert ei.value.message


def test_normalize_request_gbk_bad_name(tmp_path):
    # 全角/中文标点允许；路径存在即可
    f = tmp_path / "歌.mp3"
    f.write_bytes(b"1")
    out = normalize_request({"source": str(f), "name": "《愿与愁》- 测试（现场版）"})
    assert out["name"] == "《愿与愁》- 测试（现场版）"


def test_jobs_midi_success_real_worker(user_dir, tmp_path):
    out_dir = tmp_path / "输出 目录"
    jobs = TranscriptionJobs(library=None)
    job = jobs.start({"source": str(FIXTURE_MIDI), "name": "花之舞 测试", "author": "DJ OKAWARI", "outDir": str(out_dir), "preview": True, "exportPng": False})
    assert job["state"] == "running"
    final = jobs.wait(timeout=90)
    assert final is not None
    assert final["state"] == "done", final
    assert final["error"] is None
    res = final["result"]
    assert res["outPath"] == str(out_dir / "花之舞 测试.txt")
    assert Path(res["outPath"]).is_file()
    assert res["pngPaths"] == [] and res["pngSkipped"] is False
    assert res["title"] == "花之舞 测试"
    assert res["metrics"]["outNotes"] > 0 and res["metrics"]["srcNotes"] > 0
    assert res["metrics"]["bpm"] > 0
    assert res["metrics"]["verify"]["encoding"].startswith("UTF-16")
    assert "简谱" not in res["preview"] or res["preview"]
    assert len(res["preview"]) > 0
    assert res["elapsedS"] >= 0
    assert res["report"].startswith("已生成光遇琴谱")
    # 事件记录应当包含 stage=sheet 与 done
    assert final["stage"] == "done"
    assert Path(paths.jobs_dir() / final["id"] / "events.jsonl").is_file()
    jobs.shutdown()


def test_jobs_bad_midi_error_event(user_dir, tmp_path):
    bad = tmp_path / "坏掉的谱.mid"
    bad.write_bytes(b"this is definitely not a midi file")
    jobs = TranscriptionJobs(library=None)
    job = jobs.start({"source": str(bad), "name": "坏文件测试", "outDir": str(tmp_path / "out")})
    assert job["state"] == "running"
    final = jobs.wait(timeout=60)
    assert final["state"] == "error", final
    assert final["result"] is None
    assert final["error"] is not None and final["error"]["message"]
    assert isinstance(final["error"]["hints"], list) and len(final["error"]["hints"]) >= 1
    jobs.shutdown()


def test_jobs_cancel_kills_process(user_dir, tmp_path):
    started = []

    def fake_launcher(payload_path, log_path, job_dir):
        proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        started.append(proc)
        return proc

    jobs = TranscriptionJobs(library=None, launcher=fake_launcher)
    job = jobs.start({"source": str(FIXTURE_MIDI), "name": "取消测试", "outDir": str(tmp_path / "out")})
    assert job["state"] == "running"
    time.sleep(0.4)
    t0 = time.monotonic()
    final = jobs.cancel()
    took = time.monotonic() - t0
    assert final["state"] == "cancelled", final
    assert final["result"] is None
    assert took < 5.0
    assert started and started[0].poll() is not None
    jobs.shutdown()


def test_jobs_busy_and_new_job_replaces_finished(user_dir, tmp_path):
    started = []

    def fake_launcher(payload_path, log_path, job_dir):
        proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        started.append(proc)
        return proc

    jobs = TranscriptionJobs(library=None, launcher=fake_launcher)
    jobs.start({"source": str(FIXTURE_MIDI), "name": "忙测试", "outDir": str(tmp_path / "out")})
    with pytest.raises(JobError) as ei:
        jobs.start({"source": str(FIXTURE_MIDI), "name": "第二个", "outDir": str(tmp_path / "out")})
    assert ei.value.code == "BUSY"
    jobs.cancel()
    jobs.shutdown()


SHARE_TEXT = "【纯享歌单｜“你对我说的情话，像转瞬即逝的烟花”｜【把回忆拼好给你】】 https://www.bilibili.com/video/BV1jz4368EhV/?share_source=copy_web&vd_source=example_vd_source"


def test_extract_url_from_share_text():
    assert extract_url(SHARE_TEXT) == "https://www.bilibili.com/video/BV1jz4368EhV/?share_source=copy_web&vd_source=example_vd_source"
    # 短链 + 结尾中文标点/书名号应被去掉
    assert extract_url("【标题】 https://b23.tv/AbCdEf1 快来看") == "https://b23.tv/AbCdEf1"
    assert extract_url("看看这个 https://www.bilibili.com/video/BV1xx/?p=2。") == "https://www.bilibili.com/video/BV1xx/?p=2"
    assert extract_url("（https://youtu.be/dQw4w9WgXcQ）") == "https://youtu.be/dQw4w9WgXcQ"
    # 复制打开的抖音分享文案（链接在中间）
    assert extract_url("7.42 复制打开抖音，看看【某某的作品】 https://v.douyin.com/iAbCdEf/ 复制此链接") == "https://v.douyin.com/iAbCdEf/"
    assert extract_url("https://www.bilibili.com/video/BV1jz4368EhV/?share_source=copy_web&vd_source=example_vd_source") == "https://www.bilibili.com/video/BV1jz4368EhV/?share_source=copy_web&vd_source=example_vd_source"
    assert extract_url("C:/Users/example/Music/歌.mp3") is None
    assert extract_url("普通文字没有链接") is None
    assert extract_url("") is None and extract_url(None) is None
    assert extract_url("http://") is None


def test_normalize_request_share_text_url():
    out = normalize_request({"source": SHARE_TEXT})
    assert out["source"] == "https://www.bilibili.com/video/BV1jz4368EhV/?share_source=copy_web&vd_source=example_vd_source"
    # 带标题的分享文案仍然接受曲名等其它选项
    out2 = normalize_request({"source": SHARE_TEXT, "name": "把回忆拼好给你", "author": "测试", "pianoOnly": True})
    assert out2["name"] == "把回忆拼好给你" and out2["instruments"] == ["acoustic_piano"]
    # 引号包裹的分享文案也可识别
    out3 = normalize_request({"source": "\"" + SHARE_TEXT + "\""})
    assert out3["source"].startswith("https://www.bilibili.com/video/BV1jz4368EhV/")


def test_normalize_request_unknown_text_still_reports_file_not_found():
    with pytest.raises(JobError) as ei:
        normalize_request({"source": "一段没有链接的普通文字"})
    assert ei.value.code == "SOURCE_NOT_FOUND"
    assert "找不到这个文件" in ei.value.message


def test_friendly_long_audio_error():
    raw = "转谱服务返回错误 HTTP 413：audio file is 30.4 minutes long; the limit is 15 minutes"
    f = friendly_error_message(raw)
    assert "太长" in f and "30.4" in f and "15" in f
    assert "audio file" not in f
    hints = build_hints(raw)
    assert any("15 分钟" in h and ("太长" in h or "单曲" in h) for h in hints)
    assert any("15 分钟" in h for h in build_hints("音频太长了：这段音频约 20 分钟，超过了公共转谱服务的单次时长上限（15 分钟）。"))
    assert friendly_error_message("HTTP Error 429: Too Many Requests") == "HTTP Error 429: Too Many Requests"
    assert friendly_error_message("") == ""


def test_postmessage_keyboard_messages():
    from sky_helper.keys import PostMessageKeyboard, SystemKeyboard
    sent = []
    kb = PostMessageKeyboard(123456, post_fn=lambda hwnd, msg, vk, lparam: sent.append((hwnd, msg, vk, lparam)))
    kb.press("Y")
    kb.release("Y")
    assert len(sent) == 2
    hwnd, msg, vk, lp_down = sent[0]
    assert hwnd == 123456 and msg == 0x0100 and vk == 0x59
    scan = SystemKeyboard._scan(0x59)
    assert scan and ((lp_down >> 16) & 0xFF) == scan and (lp_down & 0xFFFF) == 1
    _, msg_up, vk_up, lp_up = sent[1]
    assert msg_up == 0x0101 and vk_up == 0x59
    assert ((lp_up >> 16) & 0xFF) == scan
    assert (lp_up >> 30) == 3  # previous-state + transition bits
    # 标点键也正确映射
    for ch, vk_expected in [(";", 0xBA), (",", 0xBC), (".", 0xBE), ("/", 0xBF)]:
        sent.clear(); kb.press(ch); kb.release(ch)
        assert sent[0][2] == vk_expected and sent[1][2] == vk_expected
    # 未知键忽略、不抛异常
    sent.clear(); kb.press("\u2603"); kb.release("")
    assert sent == []


def test_player_set_key_backend_only_when_idle():
    from sky_helper.player import PlayerEngine, PlayerError
    from sky_helper.keys import RecordingKeyboard
    rec1, rec2 = RecordingKeyboard(), RecordingKeyboard()
    pe = PlayerEngine(key_backend=rec1, countdown_s=0.0, hold_ms=5)
    pe.set_key_backend(rec2)
    assert pe.key_backend is rec2
    pe.play({"id": "x", "title": "t", "events": [(0, ["Y"]), (400, ["U"])], "durationMs": 400})
    try:
        with pytest.raises(PlayerError):
            pe.set_key_backend(rec1)
    finally:
        pe.stop(); pe.wait_done(3)
