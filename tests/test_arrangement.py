# -*- coding: utf-8 -*-
from types import SimpleNamespace
from sky_helper import arrangement as A
from sky_helper.jobs import normalize_request

def _n(start,end,pitch,vel=100):
    return SimpleNamespace(start=start,end=end,pitch=pitch,velocity=vel)

def test_build_sheet_auto_chord_and_continuous_high():
    vocal=[(0,6),(500,7)]
    bass=[_n(0.0,0.4,32),_n(0.5,0.8,30),_n(1.5,1.9,32)]
    other=[_n(0.2,0.25,68),_n(0.8,1.0,68),_n(1.1,1.3,65)]
    final,built=A._build_sheet(vocal,bass,other,A.MODE_AUTO,"T","","")
    stats=built["stats"]
    assert stats["layers"]["vocal"]==2 and stats["layers"]["bass"]==3
    assert stats["harmony_notes"]>0 and stats["out_notes"]==len(final)
    assert built["song"][0]["name"]=="T" and built["song"][0]["songNotes"][0]["key"].startswith("1Key")
    final2,built2=A._build_sheet(vocal,bass,other,A.MODE_CONT,"T","","")
    s2=built2["stats"]
    assert s2["mode"]==A.MODE_CONT and s2["layers"]["vocal"]==2
    assert s2["layers"].get("high",0)>=1 and s2["out_notes"]>=4

def test_worker_accepts_arrangement_modes_in_request(tmp_path):
    p=tmp_path/"a.wav"; p.write_bytes(b"RIFF0000WAVE")
    off=normalize_request({"source":str(p)})
    assert off["arrangement"]=="off"
    auto=normalize_request({"source":str(p),"arrangement":"auto_chord"})
    assert auto["arrangement"]=="auto_chord"
    cont=normalize_request({"source":str(p),"arrangement":"continuous_high"})
    assert cont["arrangement"]=="continuous_high"
    inst=normalize_request({"source":str(p),"arrangement":"instrumental_auto_chord"})
    assert inst["arrangement"]=="instrumental_auto_chord"
    inst2=normalize_request({"source":str(p),"arrangement":"instrumental_continuous_high"})
    assert inst2["arrangement"]=="instrumental_continuous_high"
    try:
        normalize_request({"source":str(p),"arrangement":"something_else"})
        assert False, "bad arrangement should be rejected"
    except Exception as exc:
        assert "编曲风格" in str(exc)
