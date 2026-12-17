# -*- coding: utf-8 -*-
"""sheets.py 单元测试：多编码解析、旧键名归一化、坏谱面拒绝、文件名清洗。"""
from __future__ import annotations

import codecs
import json
import sys
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(_ROOT / "src"))

from sky_helper.sheets import (  # noqa: E402
    KEY_CHARS,
    Sheet,
    SheetError,
    normalize_key,
    parse_sheet,
    safe_filename,
)


def _has_chinese(text: str) -> bool:
    return any("\u4e00" <= ch <= "\u9fff" for ch in text)


def _base_sheet(**overrides):
    sheet = {
        "name": "小星星",
        "author": "原作者",
        "transcribedBy": "转谱者",
        "bpm": 128,
        "pitchLevel": 2,
        "songNotes": [
            {"time": 0, "key": "1Key0"},
            {"time": 500, "key": "2Key5"},
            {"time": 1000, "key": "1Key14"},
        ],
    }
    sheet.update(overrides)
    return sheet


def _write_json(path: Path, obj, encoding: str = "utf-8") -> Path:
    text = json.dumps(obj, ensure_ascii=False)
    if encoding == "utf-16":
        data = text.encode("utf-16")  # LE + BOM
    elif encoding == "utf-16-be-bom":
        data = codecs.BOM_UTF16_BE + text.encode("utf-16-be")
    elif encoding == "utf-16-le-bom":
        data = codecs.BOM_UTF16_LE + text.encode("utf-16-le")
    else:
        data = text.encode(encoding)
    path.write_bytes(data)
    return path


# --------------------------------------------------------------------------- 键位映射
def test_key_chars_mapping():
    assert len(KEY_CHARS) == 15
    assert KEY_CHARS == [
        "Y", "U", "I", "O", "P",
        "H", "J", "K", "L", ";",
        "N", "M", ",", ".", "/",
    ]
    assert KEY_CHARS[0] == "Y" and KEY_CHARS[9] == ";" and KEY_CHARS[14] == "/"


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("1Key0", 0), ("1Key9", 9), ("1Key10", 10), ("1Key14", 14),
        ("2Key0", 0), ("2Key7", 7), ("2Key14", 14),
        ("3Key4", 4), ("3Key14", 14),
        ("Key5", 5), ("Key0", 0), ("Key14", 14),
        ("key5", 5), ("1key3", 3), ("2KEY14", 14), ("3key0", 0),
        (" Key5 ", 5), ("1Key01", 1),
    ],
)
def test_normalize_key_accepts(raw, expected):
    assert normalize_key(raw) == expected


@pytest.mark.parametrize(
    "raw",
    [
        "1Key15", "Key15", "3Key15", "1Key-1", "Key-1", "4Key0", "0Key0",
        "Key", "1Key", "abc", "", "   ", "1 Key0", "Key 5", "1Key1.0",
        "1Key+1", "Key１", None, 5, 1.0, True, ["1Key0"], {"key": "Key0"},
    ],
)
def test_normalize_key_rejects(raw):
    assert normalize_key(raw) is None


# --------------------------------------------------------------------------- 编码与基本解析
@pytest.mark.parametrize(
    "encoding",
    ["utf-16", "utf-16-le", "utf-16-be", "utf-16-le-bom", "utf-16-be-bom", "utf-8", "utf-8-sig", "gb18030", "gbk"],
)
def test_parse_supports_legacy_and_generated_encodings(tmp_path, encoding):
    path = _write_json(tmp_path / "encoded.json", _base_sheet(), encoding)
    sheet = parse_sheet(path)
    assert isinstance(sheet, Sheet)
    assert sheet.title == "小星星"
    assert sheet.author == "原作者"
    assert sheet.transcribed_by == "转谱者"
    assert sheet.bpm == 128.0
    assert sheet.pitch_level == 2
    assert sheet.events == [(0, [0]), (500, [5]), (1000, [14])]
    assert sheet.note_count == 3
    assert sheet.raw_note_count == 3
    assert sheet.duration_ms == 1000
    assert sheet.path == str(path)


def test_parse_utf16_bom_chinese_metadata_roundtrip(tmp_path):
    obj = _base_sheet(name="《光·遇》测试曲", author="傅卿何", transcribedBy="安迪Zoey", bpm=273.0)
    path = _write_json(tmp_path / "gen.txt", [obj], "utf-16")
    raw = path.read_bytes()
    assert raw[:2] == codecs.BOM_UTF16_LE  # 模拟 muscriptor2sky 生成的 UTF-16LE+BOM .txt
    sheet = parse_sheet(path)
    assert sheet.title == "《光·遇》测试曲"
    assert sheet.author == "傅卿何"
    assert sheet.transcribed_by == "安迪Zoey"
    assert sheet.bpm == 273.0
    assert sheet.duration_ms == 1000


def test_parse_accepts_top_level_dict_and_defaults(tmp_path):
    obj = {"songNotes": [{"time": 0, "key": "1Key0"}, {"time": 250, "key": "1Key1"}]}
    path = _write_json(tmp_path / "没有名字的歌.json", obj)
    sheet = parse_sheet(path)
    assert sheet.title == "没有名字的歌"  # 缺省 title 用文件 stem
    assert sheet.author == ""
    assert sheet.transcribed_by == ""
    assert sheet.bpm == 120.0
    assert sheet.pitch_level == 0
    assert sheet.events == [(0, [0]), (250, [1])]
    assert sheet.duration_ms == 250
    assert sheet.path == str(path)


def test_parse_list_uses_first_sheet_object(tmp_path):
    obj = _base_sheet()
    path = _write_json(tmp_path / "multi.json", [obj, {"name": "second", "songNotes": "ignored"}])
    assert parse_sheet(path).title == "小星星"


@pytest.mark.parametrize(
    "name_value", ["", "   ", None, 123, ["x"]]
)
def test_empty_or_invalid_name_falls_back_to_stem(tmp_path, name_value):
    obj = _base_sheet(name=name_value)
    path = _write_json(tmp_path / "fallback_title.json", obj)
    assert parse_sheet(path).title == "fallback_title"


@pytest.mark.parametrize(
    "meta,expected",
    [
        ({"author": None, "transcribedBy": None}, ("", "")),
        ({"author": "  作者甲  ", "transcribedBy": " 转谱乙 "}, ("作者甲", "转谱乙")),
        ({"author": 42, "transcribedBy": ["x"]}, ("", "")),
        ({"author": "", "transcribedBy": " "}, ("", "")),
    ],
)
def test_author_and_transcriber_normalized(tmp_path, meta, expected):
    path = _write_json(tmp_path / "meta.json", _base_sheet(**meta))
    sheet = parse_sheet(path)
    assert (sheet.author, sheet.transcribed_by) == expected


@pytest.mark.parametrize(
    "bpm_in,pitch_in,expected_bpm,expected_pitch",
    [
        (None, None, 120.0, 0),
        ("320", "4", 320.0, 4),
        (" 96.5 ", " 7 ", 96.5, 7),
        ("abc", "abc", 120.0, 0),
        (0, -3, 120.0, -3),
        (-10, "x", 120.0, 0),
        (True, True, 120.0, 0),
        (float("nan"), float("inf"), 120.0, 0),
        (150, 2.0, 150.0, 2),
    ],
)
def test_bpm_and_pitch_level_coercion(tmp_path, bpm_in, pitch_in, expected_bpm, expected_pitch):
    path = _write_json(tmp_path / "meta.json", _base_sheet(bpm=bpm_in, pitchLevel=pitch_in))
    sheet = parse_sheet(path)
    assert sheet.bpm == expected_bpm
    assert isinstance(sheet.bpm, float)
    assert sheet.pitch_level == expected_pitch
    assert isinstance(sheet.pitch_level, int)


def test_missing_bpm_and_pitch_fields_use_defaults(tmp_path):
    obj = {"name": "x", "songNotes": [{"time": 0, "key": "1Key0"}]}
    path = _write_json(tmp_path / "defaults.json", obj)
    sheet = parse_sheet(path)
    assert sheet.bpm == 120.0 and sheet.pitch_level == 0


# --------------------------------------------------------------------------- 键名归一化 / 合并 / 排序 / 计数
def test_events_sorted_merged_clamped_and_counted(tmp_path):
    notes = [
        {"time": 300, "key": "Key5"},
        {"time": -20, "key": "1Key2"},
        {"time": 100, "key": "3Key4"},
        {"time": 100.2, "key": "2Key1"},
        {"time": 0, "key": "Key2"},
        {"time": 100, "key": "1Key1"},
        {"time": 300, "key": "Key2"},
        {"time": "150", "key": "1Key3"},   # time 不是数值 -> 跳过
        {"time": 200, "key": "9Key0"},     # 无法归一化的键 -> 跳过
        {"time": 200, "key": "1Key15"},    # 超出 0..14 -> 跳过
        {"time": 200},                     # 缺 key -> 跳过
        {"time": 200, "key": 5},           # key 非字符串 -> 跳过
        {"time": True, "key": "1Key4"},    # bool 不算数值 -> 跳过
        {"time": float("nan"), "key": "1Key4"},
        "junk-entry",
        None,
        42,
    ]
    path = _write_json(tmp_path / "legacy.json", [{"name": "旧谱", "songNotes": notes}], "utf-16")
    sheet = parse_sheet(path)
    # -20 夹到 0 并与 time=0 的 Key2 合并；100.2 四舍五入到 100。
    assert sheet.events == [
        (0, [2]),
        (100, [1, 4]),
        (300, [2, 5]),
    ]
    times = [t for t, _ in sheet.events]
    assert times == sorted(set(times))  # 同一毫秒只出现一次
    for _, keys in sheet.events:
        assert keys == sorted(set(keys))
        assert all(0 <= k < 15 for k in keys)
    assert sheet.note_count == 7
    # 只有 1Key2 / 2Key1 / 1Key1 是未归一化即可识别的规范键名。
    assert sheet.raw_note_count == 3
    assert sheet.duration_ms == 300


def test_note_count_is_raw_entries_not_merged_events(tmp_path):
    notes = [
        {"time": 10, "key": "1Key0"},
        {"time": 10, "key": "2Key1"},
        {"time": 10, "key": "3Key4"},
        {"time": 10, "key": "Key5"},
        {"time": 10, "key": "Key14"},
    ]
    path = _write_json(tmp_path / "chord.json", {"name": "和弦", "songNotes": notes})
    sheet = parse_sheet(path)
    assert sheet.events == [(10, [0, 1, 4, 5, 14])]
    assert sheet.note_count == 5
    assert sheet.raw_note_count == 2
    assert sheet.duration_ms == 0


def test_duration_is_last_minus_first_event(tmp_path):
    notes = [{"time": 600, "key": "1Key0"}, {"time": 1100, "key": "Key1"}, {"time": 900, "key": "2Key2"}]
    path = _write_json(tmp_path / "dur.json", [{"name": "时长", "songNotes": notes}])
    sheet = parse_sheet(path)
    assert [t for t, _ in sheet.events] == [600, 900, 1100]
    assert sheet.duration_ms == 500
    assert sheet.events[0][0] == 600  # 事件时间保持原始时间轴，不整体平移到 0


def test_single_note_sheet_is_valid(tmp_path):
    path = _write_json(tmp_path / "one.json", {"name": "单音", "songNotes": [{"time": -50, "key": "3Key12"}]})
    sheet = parse_sheet(path)
    assert sheet.events == [(0, [12])]
    assert sheet.duration_ms == 0
    assert sheet.note_count == 1 and sheet.raw_note_count == 0


def test_float_times_are_rounded_to_integer_ms(tmp_path):
    notes = [{"time": 10.4, "key": "1Key0"}, {"time": 10.9, "key": "1Key1"}, {"time": 50.6, "key": "1Key2"}]
    path = _write_json(tmp_path / "float.json", {"name": "float", "songNotes": notes})
    sheet = parse_sheet(path)
    assert sheet.events == [(10, [0]), (11, [1]), (51, [2])]
    assert all(isinstance(t, int) for t, _ in sheet.events)


# --------------------------------------------------------------------------- 坏谱面
def _assert_sheet_error(path: Path) -> SheetError:
    with pytest.raises(SheetError) as excinfo:
        parse_sheet(path)
    message = str(excinfo.value)
    assert message and _has_chinese(message), f"错误原因应为中文：{message!r}"
    return excinfo.value


@pytest.mark.parametrize(
    "raw_bytes",
    [
        b"",
        b"   \r\n\t ",
        b"[not json",
        b"123",
        b'"just a string"',
        b"null",
        b"[]",
        b"[1, 2, 3]",
        b"\x1bLuaR\x00\x01\x04\x04\x08\x00\x19\x93\r\n\x1a\n\x00\x00",
        codecs.BOM_UTF16_LE + "not json".encode("utf-16-le"),
        codecs.BOM_UTF8 + b"{broken",
    ],
)
def test_invalid_raw_content_raises_sheet_error_with_chinese_reason(tmp_path, raw_bytes):
    path = tmp_path / "bad.json"
    path.write_bytes(raw_bytes)
    _assert_sheet_error(path)


@pytest.mark.parametrize(
    "obj",
    [
        [{"name": "no notes"}],
        [{"songNotes": {}}],
        [{"songNotes": "1Key0"}],
        [{"songNotes": 123}],
        [{"songNotes": []}],
        [{"songNotes": [75, 89, -22, 98, 43]}],  # 旧曲库的数字数组坏格式
        [{"songNotes": [{"time": 0, "key": "9Key0"}]}],
        [{"songNotes": [{"time": 0, "key": "1Key15"}]}],
        [{"songNotes": [{"time": 0, "key": None}]}],
        [{"songNotes": [{"time": 0}]}],
        [{"songNotes": [{"time": "0", "key": "1Key0"}]}],
        [{"songNotes": [{"time": None, "key": "1Key0"}]}],
        [{"songNotes": [{"time": True, "key": "1Key0"}]}],
        [{"songNotes": [{"time": [0], "key": "1Key0"}]}],
        [{"songNotes": ["1Key0", "2Key1"]}],
        [{"songNotes": [[0, "1Key0"]]}],
        {"name": "dict without notes"},
        {"songNotes": {"0": "1Key0"}},
        {"songNotes": [{"time": 0, "key": "Key"}]},
    ],
)
def test_invalid_sheet_structure_raises_sheet_error(tmp_path, obj):
    path = _write_json(tmp_path / "bad_structure.json", obj)
    _assert_sheet_error(path)


def test_missing_file_raises_sheet_error(tmp_path):
    _assert_sheet_error(tmp_path / "does_not_exist.json")


def test_parse_accepts_str_and_path(tmp_path):
    path = _write_json(tmp_path / "both.json", _base_sheet())
    assert parse_sheet(str(path)).title == "小星星"
    assert parse_sheet(path).title == "小星星"


# --------------------------------------------------------------------------- safe_filename
def test_safe_filename_removes_illegal_and_control_chars():
    assert safe_filename('  A/B\\C:D*E?F"G<H>I|J  ') == "ABCDEFGHIJ"
    assert safe_filename("a\x00b\x1fc\x7fd\x9fe") == "abcde"
    assert safe_filename("a\tb\nc") == "abc"
    assert safe_filename("歌/曲:名*字?") == "歌曲名字"


def test_safe_filename_collapses_whitespace_and_trims_dots_spaces():
    assert safe_filename("   hello    world   ") == "hello world"
    assert safe_filename("  ..hello world..  ") == "hello world"
    assert safe_filename("a.b.c") == "a.b.c"
    assert safe_filename("foo . . bar") == "foo . . bar"
    assert safe_filename("。标题。") == "。标题。"  # 中文句号不是首尾点，保留


@pytest.mark.parametrize("title", ["", "   ", "...", " .. .. ", "\x00\x01\t\n", ". . ."])
def test_safe_filename_empty_fallback(title):
    assert safe_filename(title) == "未命名曲谱"


def test_safe_filename_length_cap_80():
    long_title = "歌" * 200
    cleaned = safe_filename(long_title)
    assert len(cleaned) == 80
    assert cleaned == "歌" * 80
    # 截断后不能以空格或点结尾
    tricky = "a" * 79 + "   b"
    cleaned2 = safe_filename(tricky)
    assert len(cleaned2) <= 80
    assert not cleaned2.endswith((" ", "."))
    assert cleaned2 == "a" * 79
    cleaned3 = safe_filename("." * 200)
    assert cleaned3 == "未命名曲谱"


def test_safe_filename_reserved_device_names_guarded():
    assert safe_filename("CON") == "_CON"
    assert safe_filename("nul.txt") == "_nul.txt"
    assert safe_filename("COM1") == "_COM1"
    assert safe_filename("Console") == "Console"
