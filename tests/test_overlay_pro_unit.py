# -*- coding: utf-8 -*-
"""加强版悬浮条纯逻辑测试（不开窗）。"""
import sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"src"))
from sky_helper import overlay_pro as P

def test_parse_and_view_idle_playing_paused():
    payload={"ok":True,"playbackSpeed":1.25,"playMode":"repeat_one","player":{"state":"playing","title":"晴天","positionMs":65000,"durationMs":200000,"songId":"x"}}
    s=P.parse_overlay_payload(payload); assert s.state=="playing" and s.playback_speed==1.25 and s.song_id=="x"
    v=P.compute_overlay_view(s); assert v.visible and v.time_text=="01:05 / 03:20" and v.speed_text=="1.25×" and v.pause_label=="暂停"
    v2=P.compute_overlay_view(s,seek_preview_ms=180000); assert v2.position_ms==180000 and abs(v2.progress-0.9)<1e-6
    s2=P.parse_overlay_payload({"ok":True,"player":{"state":"paused","title":"x","positionMs":1,"durationMs":4}}); assert P.compute_overlay_view(s2).pause_label=="继续"
    idle=P.parse_overlay_payload({"ok":True,"player":{"state":"idle","title":"","positionMs":0,"durationMs":0}}); vi=P.compute_overlay_view(idle); assert vi.visible and vi.active is False and vi.title=="Sky弹琴助手"
    assert P.compute_overlay_view(s,dismissed=True).visible is False

def test_speed_cycle_and_format():
    assert [P._next_speed(x) for x in (0.5,0.75,1.0,1.25,1.5)]==[0.75,1.0,1.25,1.5,0.5]
    assert P._fmt_speed(1)=="1×" and P._fmt_speed(0.75)=="0.75×"

def test_hit_regions_all_buttons_and_progress_no_overlap():
    for name,rect in P.BUTTONS:
        assert P._hit((rect[0]+rect[2])//2,(rect[1]+rect[3])//2)==name
    assert P._hit(100,85)=="progress" and P._hit(300,50) is None
    for a,ra in P.BUTTONS:
        for b,rb in P.BUTTONS:
            if a<b: assert not (ra[0]<rb[2] and rb[0]<ra[2] and ra[1]<rb[3] and rb[1]<ra[3]),(a,b)

def test_activate_semantics_enqueue_expected_commands():
    bar=P.OverlayBar("http://127.0.0.1:9")
    bar._snapshot=P.OverlaySnapshot(state="playing")
    bar._activate_button("play"); assert bar._cmd_queue.get_nowait()==("pause",None)
    bar._snapshot=P.OverlaySnapshot(state="paused")
    bar._activate_button("play"); assert bar._cmd_queue.get_nowait()==("resume",None)
    bar._snapshot=P.OverlaySnapshot(state="idle")
    bar._activate_button("play"); assert bar._cmd_queue.get_nowait()==("start",None)
    bar._activate_button("next"); assert bar._cmd_queue.get_nowait()==("next",None)
    bar._activate_button("prev"); assert bar._cmd_queue.get_nowait()==("previous",None)
    bar._activate_button("speed"); assert bar._cmd_queue.get_nowait()==("speed",None)
    bar._snapshot=P.OverlaySnapshot(state="playing")
    bar._activate_button("stop"); assert bar._cmd_queue.get_nowait()==("stop",None)
    bar._snapshot=P.OverlaySnapshot(state="playing")
    bar._activate_button("close"); assert bar._dismissed is True
