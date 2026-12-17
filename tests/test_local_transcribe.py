# -*- coding: utf-8 -*-
"""本地转谱（Basic Pitch ONNX）单元/集成测试 + worker 路由。"""
from __future__ import annotations

import json
import time
import wave
from pathlib import Path

import pytest

from sky_helper import local_transcribe as LT
from sky_helper import paths
from sky_helper.jobs import TranscriptionJobs

ROOT = Path(__file__).resolve().parents[1]
WAV_FIXTURE = ROOT / "tests" / "fixtures" / "local-melody.wav"


def test_engine_status_available():
    st = LT.local_engine_status()
    assert st["available"] is True, st
    assert st["engine"] == "basic-pitch-onnx"
    assert st["cloudLimitMinutes"] == 15
    assert Path(st["model"]).is_file() and Path(st["model"]).stat().st_size > 100000


@pytest.mark.parametrize(
    "duration,always_local,expected",
    [
        (None, False, "cloud"),
        (60, False, "cloud"),
        (900, False, "cloud"),       # 正好 15 分钟仍走云端
        (900.01, False, "local"),    # 超过 15 分钟自动本地
        (1823.9, False, "local"),    # 用户那条 30.4 分钟歌单
        (60, True, "local"),         # 打开「始终使用本地转谱」
        (None, True, "local"),
    ],
)
def test_choose_engine(duration, always_local, expected):
    assert LT.choose_engine(duration, always_local=always_local) == expected


def test_is_cloud_too_long_error():
    assert LT.is_cloud_too_long_error("转谱服务返回错误 HTTP 413：audio file is 30.4 minutes long; the limit is 15 minutes")
    assert LT.is_cloud_too_long_error("音频太长了：这段音频约 30.4 分钟，超过了公共转谱服务的单次时长上限（15 分钟）。")
    assert LT.is_cloud_too_long_error("audio file is 16 minutes long")
    assert not LT.is_cloud_too_long_error("转谱服务返回错误 HTTP 429：too many requests")
    assert not LT.is_cloud_too_long_error("连不上转谱服务")
    assert not LT.is_cloud_too_long_error("")


def test_probe_duration_wav():
    d = LT.probe_duration_seconds(str(WAV_FIXTURE))
    assert d is not None and 9.0 <= d <= 10.0


def test_transcribe_local_on_melody_fixture():
    res = LT.transcribe_local(str(WAV_FIXTURE), on_progress=lambda d, t, m: None)
    assert res["engine"] == "local"
    assert res["note_events"] >= 8
    assert res["duration_s"] >= 9.0
    assert len(res["midi_bytes"]) > 50
    assert res["elapsed_s"] < 20
    # MIDI 能被标准库 pretty_midi 正常解析，音高与测试旋律 C4 E4 G4 C5 ... 对应
    import io
    import pretty_midi
    pm = pretty_midi.PrettyMIDI(io.BytesIO(res["midi_bytes"]))
    notes = pm.instruments[0].notes
    assert len(notes) == res["note_events"]
    pitches = [n.pitch for n in notes]
    assert {60, 64, 67, 72}.issubset(set(pitches)), pitches
    assert min(n.start for n in notes) < 0.6
    assert max(n.end for n in notes) > 6.0


def test_transcribe_local_silence_raises_friendly_error(tmp_path):
    silent = tmp_path / "silent.wav"
    with wave.open(str(silent), "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(22050); w.writeframes(b"\x00\x00" * 22050 * 2)
    with pytest.raises(LT.LocalTranscribeError) as ei:
        LT.transcribe_local(str(silent))
    assert "没有识别到任何音符" in str(ei.value)


def test_worker_always_local_wav(tmp_path, monkeypatch):
    user_dir = tmp_path / "userdata"
    monkeypatch.setenv("SKY_HELPER_USER_DIR", str(user_dir))
    out_dir = tmp_path / "输出 本地"
    jobs = TranscriptionJobs(library=None)
    job = jobs.start({"source": str(WAV_FIXTURE), "name": "本地转谱 自动化测试", "alwaysLocal": True, "outDir": str(out_dir), "preview": True})
    assert job["state"] == "running"
    final = jobs.wait(timeout=60)
    assert final["state"] == "done", final
    res = final["result"]
    assert res["engine"] == "local"
    assert res["metrics"]["engine"] == "local"
    assert res["metrics"]["localNotes"] >= 8
    assert res["metrics"]["outNotes"] >= 8 and res["metrics"]["srcNotes"] >= 8
    assert "本地 Basic Pitch" in res["report"] and "本机转谱" in res["report"]
    assert Path(res["outPath"]).is_file()
    logs = "\n".join(final["logs"])
    assert "[engine]" in logs and "engine=local" in logs and "[local]" in logs
    assert "已开启「始终使用本地转谱」" in logs
    jobs.shutdown()

