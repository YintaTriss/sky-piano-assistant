# -*- coding: utf-8 -*-
"""高级演奏选项测试：长按模式、倍速、高精度计时与发送端诊断、设置 API。"""
from __future__ import annotations
import sys,time
from pathlib import Path
import pytest
_ROOT=Path(__file__).resolve().parents[1]
if str(_ROOT/"src") not in sys.path: sys.path.insert(0,str(_ROOT/"src"))
from sky_helper.keys import RecordingKeyboard
from sky_helper.player import PlayerEngine
from sky_helper.controller import AppController

def _song(events):
    return {"id":"t:a","title":"测试","events":[(int(t),list(k)) for t,k in events],"durationMs":events[-1][0]-events[0][0]}
def _wait(engine,timeout=4): assert engine.wait_done(timeout) is True
def test_long_hold_extends_notes_and_tail():
    kb=RecordingKeyboard(); e=PlayerEngine(key_backend=kb,hold_ms=45,countdown_s=0); e.long_hold=True
    e.play(_song([(0,["Y"]),(220,["U"]),(520,["J"])]))
    _wait(e)
    t={("down" if a=="down" else "up")+k:ts for ts,a,k in kb.snapshot()}
    yh=(t["upY"]-t["downY"])*1000; uh=(t["upU"]-t["downU"])*1000; jh=(t["upJ"]-t["downJ"])*1000
    assert 170 <= yh <= 300, yh       # 220-12=208ms legato hold, not 45ms blip
    assert 250 <= uh <= 360, uh       # 300-12=288ms
    assert 750 <= jh <= 1100, jh      # last-note tail ~900ms
    d=e.diagnostics(); assert d["longHold"] is True and d["sentGroups"]==3 and d["mode"]=="longHold"
    assert e.status()["state"]=="finished" and kb.pressed==set()

def test_long_hold_caps_at_three_seconds_for_rest():
    kb=RecordingKeyboard(); e=PlayerEngine(key_backend=kb,hold_ms=45,countdown_s=0); e.long_hold=True
    e.play(_song([(0,["Y"]),(4000,["U"])])); _wait(e,6)
    t={("down" if a=="down" else "up")+k:ts for ts,a,k in kb.snapshot()}
    assert 2900 <= (t["upY"]-t["downY"])*1000 <= 3250

def test_speed_scales_timeline_and_position():
    kb=RecordingKeyboard(); e=PlayerEngine(key_backend=kb,hold_ms=45,countdown_s=0); e.speed=1.5
    t0=time.monotonic(); e.play(_song([(0,["Y"]),(300,["U"]),(600,["J"])])); _wait(e)
    el=time.monotonic()-t0; t={("down" if a=="down" else "up")+k:ts for ts,a,k in kb.snapshot()}
    assert 0.24 <= el <= 0.62, el       # 600ms song /1.5 = 400ms plus tail hold <=45ms
    gap=(t["downU"]-t["downY"])*1000; assert 170 <= gap <= 260, gap  # ~200ms real for 300ms song at 1.5x
    d=e.diagnostics(); assert abs(d["activeSpeed"]-1.5)<1e-9 and d["sentGroups"]==3 and d["mode"]=="speed"
    assert e.status()["positionMs"]==600

def test_precise_mode_and_diagnostics_fields():
    kb=RecordingKeyboard(); e=PlayerEngine(key_backend=kb,hold_ms=30,countdown_s=0); e.precise_timing=True
    e.play(_song([(0,["Y"]),(70,["U"]),(140,["J"])])); _wait(e)
    d=e.diagnostics(); assert d["preciseTiming"] is True and d["lateSamples"]==3 and d["sentGroups"]==3
    for k in ("avgLateMs","p95LateMs","maxLateMs","lateOver10ms","lateOver5ms"): assert k in d
    assert d["maxLateMs"]>=d["p95LateMs"]>=0 and d["p95LateMs"]>=d["avgLateMs"]-1e-6

def test_settings_api_and_busy_lock(tmp_path,monkeypatch):
    from sky_helper import paths
    monkeypatch.setenv("SKY_HELPER_USER_DIR",str(tmp_path))
    ctrl=AppController(auto_hotkeys=False)
    b=ctrl.bootstrap(); assert b["longHold"] is False and b["preciseTiming"] is False and b["focusLossPause"] is False and b["playbackSpeed"]==1.0 and b["overlayEnabled"] is False
    r=ctrl.set_player_mode({"longHold":True,"preciseTiming":True,"focusLossPause":True,"playbackSpeed":1.25}); assert r["ok"] is True, r
    assert r["longHold"] is True and r["preciseTiming"] is True and r["focusLossPause"] is True and r["playbackSpeed"]==1.25
    p=ctrl.player_state(); assert p["longHold"] is True and p["preciseTiming"] is True and p["playbackSpeed"]==1.25
    assert ctrl.set_player_mode({"playbackSpeed":3.0})["ok"] is False
    assert ctrl.set_player_mode({"playbackSpeed":"fast"})["ok"] is False
    # active playback locks tuning options but overlay toggle remains allowed
    class StubPlayer:
        def __init__(self): self.s={"state":"playing"}
        def status(self): return dict(self.s)
        def diagnostics(self): return {"sentGroups":0}
    ctrl.player=StubPlayer()
    r=ctrl.set_player_mode({"longHold":False}); assert not r["ok"] and r["error"]["code"]=="PLAYER_BUSY"
    assert ctrl.set_player_mode({"overlayEnabled":True})["ok"] is True
    # persisted to config
    cfg=paths.load_config(); assert cfg.get("playbackSpeed")==1.25 and cfg.get("longHold") is True and cfg.get("overlayEnabled") is True
