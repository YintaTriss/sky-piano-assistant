# -*- coding: utf-8 -*-
"""琴谱（SkyStudio JSON）解析与文件名清洗。

同时兼容两类谱面：
* SkyAutoMusic 内置旧曲库 assets/library/*.json（UTF-16 带 BOM 或 UTF-8，旧键名可能是
  1KeyN / 2KeyN / 3KeyN / KeyN，音符可能乱序、时间为负、同一毫秒多个 key）；
* muscriptor2sky 生成的 UTF-16LE+BOM .txt 琴谱。

本模块只依赖标准库，无任何 import 副作用。
"""
from __future__ import annotations

import codecs
import json
import math
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

# 光遇 15 键（5 列 x 3 行）物理按键，索引 0..14 对应旧键名 1Key0..1Key14 / 2KeyN。
KEY_CHARS: list[str] = ["Y", "U", "I", "O", "P", "H", "J", "K", "L", ";", "N", "M", ",", ".", "/"]
KEY_COUNT: int = len(KEY_CHARS)

DEFAULT_TITLE = "未命名曲谱"
DEFAULT_BPM = 120.0
DEFAULT_PITCH_LEVEL = 0
FILENAME_MAX_LEN = 80

# 1KeyN / 2KeyN / 3KeyN / KeyN，大小写不敏感；N 必须为 0..14（见 normalize_key）。
_KEY_RE = re.compile(r"^(?:[123])?key([0-9]+)$", re.IGNORECASE)
# “未归一化时就能识别”的旧键名：只认 1KeyN / 2KeyN 两种规范写法。
_RAW_KEY_RE = re.compile(r"^[12]Key([0-9]+)$")

_ILLEGAL_FILENAME_CHARS = frozenset('<>:"/\\|?*')
_RESERVED_BASENAMES = frozenset(
    ["CON", "PRN", "AUX", "NUL"]
    + ["COM%d" % i for i in range(1, 10)]
    + ["LPT%d" % i for i in range(1, 10)]
)


class SheetError(Exception):
    """琴谱无法读取或解析时抛出；消息为中文原因。"""


@dataclass
class Sheet:
    """解析后的琴谱。

    events: [(time_ms, [key_index, ...]), ...]，按时间升序，同一毫秒合并去重、索引升序。
    note_count: 有效的原始音符条目数（同一毫秒多个条目分别计数，用于展示）。
    raw_note_count: 其中键名无需归一化（原始即为 1KeyN/2KeyN）的条目数。
    duration_ms: 最后一个事件时间 - 最早一个事件时间（毫秒）。
    """

    title: str
    author: str
    transcribed_by: str
    bpm: float
    pitch_level: int
    events: list[tuple[int, list[int]]]
    note_count: int
    raw_note_count: int
    duration_ms: int
    path: str


def normalize_key(raw: object) -> int | None:
    """把旧键名归一化为 0..14 的索引；无法识别返回 None。

    接受 1KeyN / 2KeyN / 3KeyN / KeyN（N=0..14，Key 大小写不敏感，允许首尾空白）。
    """
    if not isinstance(raw, str):
        return None
    match = _KEY_RE.match(raw.strip())
    if match is None:
        return None
    try:
        index = int(match.group(1))
    except ValueError:  # pragma: no cover - 正则已保证是数字
        return None
    if 0 <= index < KEY_COUNT:
        return index
    return None


def _is_raw_recognizable(raw: object) -> bool:
    """该原始键名是否无需归一化即可被识别（1KeyN / 2KeyN）。"""
    if not isinstance(raw, str):
        return False
    match = _RAW_KEY_RE.match(raw.strip())
    if match is None:
        return False
    try:
        index = int(match.group(1))
    except ValueError:  # pragma: no cover
        return False
    return 0 <= index < KEY_COUNT


def _decode_and_load(path: str | os.PathLike[str]) -> Any:
    """读取文件字节、按候选编码解码并解析 JSON。失败抛 SheetError。"""
    try:
        data = Path(path).read_bytes()
    except FileNotFoundError as exc:
        raise SheetError(f"找不到琴谱文件：{os.fspath(path)}") from exc
    except OSError as exc:
        raise SheetError(f"无法读取琴谱文件：{exc}") from exc

    if not data.strip():
        raise SheetError("琴谱文件为空")

    # 有 BOM 时按 BOM 决定编码；否则依次尝试 UTF-8 / GB18030 / UTF-16LE / UTF-16BE。
    if data.startswith(codecs.BOM_UTF8):
        candidates = ["utf-8-sig"]
    elif data.startswith(codecs.BOM_UTF32_LE) or data.startswith(codecs.BOM_UTF32_BE):
        candidates = ["utf-32"]
    elif data.startswith(codecs.BOM_UTF16_LE) or data.startswith(codecs.BOM_UTF16_BE):
        candidates = ["utf-16"]
    else:
        candidates = ["utf-8-sig", "gb18030", "utf-16-le", "utf-16-be"]

    for encoding in candidates:
        try:
            text = data.decode(encoding)
        except (UnicodeDecodeError, LookupError, ValueError):
            continue
        text = text.lstrip("\ufeff")
        if not text.strip():
            continue
        try:
            return json.loads(text)
        except (ValueError, RecursionError):
            continue
    raise SheetError("无法解析琴谱：文件编码不受支持或内容不是有效的 JSON 格式")


def _clean_text(value: object) -> str:
    return value.strip() if isinstance(value, str) else ""


def _coerce_bpm(value: object) -> float:
    if value is None or isinstance(value, bool):
        return DEFAULT_BPM
    number: float | None = None
    if isinstance(value, (int, float)):
        number = float(value)
    elif isinstance(value, str):
        try:
            number = float(value.strip())
        except ValueError:
            number = None
    if number is None or not math.isfinite(number) or number <= 0:
        return DEFAULT_BPM
    return number


def _coerce_pitch_level(value: object) -> int:
    if value is None or isinstance(value, bool):
        return DEFAULT_PITCH_LEVEL
    if isinstance(value, (int, float)):
        number = float(value)
    elif isinstance(value, str):
        try:
            number = float(value.strip())
        except ValueError:
            return DEFAULT_PITCH_LEVEL
    else:
        return DEFAULT_PITCH_LEVEL
    if not math.isfinite(number):
        return DEFAULT_PITCH_LEVEL
    try:
        return int(number)
    except (OverflowError, ValueError):
        return DEFAULT_PITCH_LEVEL


def _extract_sheet_object(data: Any) -> dict[str, Any]:
    if isinstance(data, dict):
        return data
    if isinstance(data, list):
        if not data:
            raise SheetError("琴谱内容为空：缺少曲谱数据")
        first = data[0]
        if not isinstance(first, dict):
            raise SheetError("琴谱格式无效：顶层列表的第一个元素不是曲谱对象")
        return first
    raise SheetError("琴谱格式无效：顶层应为曲谱对象或数组")


def parse_sheet(path: str | os.PathLike[str]) -> Sheet:
    """解析 SkyStudio 琴谱文件。无效时抛出带中文原因的 SheetError。"""
    path_text = os.fspath(path)
    data = _decode_and_load(path_text)
    sheet_obj = _extract_sheet_object(data)

    if "songNotes" not in sheet_obj:
        raise SheetError("琴谱缺少 songNotes 字段")
    notes = sheet_obj["songNotes"]
    if not isinstance(notes, list):
        raise SheetError("songNotes 格式无效：应为音符数组")
    if not notes:
        raise SheetError("琴谱不包含任何音符：songNotes 为空")

    groups: dict[int, set[int]] = {}
    note_count = 0
    raw_note_count = 0
    for entry in notes:
        if not isinstance(entry, dict):
            # 旧曲库里有把 songNotes 写成纯数字数组的坏文件，逐条跳过，最终无有效音符则报错。
            continue
        raw_time = entry.get("time")
        if isinstance(raw_time, bool) or not isinstance(raw_time, (int, float)):
            continue
        time_value = float(raw_time)
        if not math.isfinite(time_value):
            continue
        raw_key = entry.get("key")
        index = normalize_key(raw_key)
        if index is None:
            continue
        # 负时间夹到 0；小数毫秒四舍五入到整数毫秒。
        time_ms = int(round(max(0.0, time_value)))
        note_count += 1
        if _is_raw_recognizable(raw_key):
            raw_note_count += 1
        group = groups.get(time_ms)
        if group is None:
            groups[time_ms] = {index}
        else:
            group.add(index)

    if note_count == 0:
        raise SheetError("琴谱中没有可识别的有效音符")

    events: list[tuple[int, list[int]]] = [
        (time_ms, sorted(groups[time_ms])) for time_ms in sorted(groups)
    ]
    duration_ms = int(events[-1][0] - events[0][0]) if len(events) > 1 else 0

    stem = Path(path_text).stem.strip()
    title = _clean_text(sheet_obj.get("name")) or stem or DEFAULT_TITLE
    author = _clean_text(sheet_obj.get("author"))
    transcribed_by = _clean_text(sheet_obj.get("transcribedBy"))
    bpm = _coerce_bpm(sheet_obj.get("bpm"))
    pitch_level = _coerce_pitch_level(sheet_obj.get("pitchLevel"))

    return Sheet(
        title=title,
        author=author,
        transcribed_by=transcribed_by,
        bpm=bpm,
        pitch_level=pitch_level,
        events=events,
        note_count=note_count,
        raw_note_count=raw_note_count,
        duration_ms=duration_ms,
        path=path_text,
    )


def safe_filename(title: str) -> str:
    """把曲名清洗为可用的 Windows 文件名（不含扩展名）。

    去掉非法字符 <>:"/\\|?* 与控制字符，压缩空白，去首尾空格/点；
    空则返回“未命名曲谱”；长度上限 80 个字符。
    """
    text = title if isinstance(title, str) else ("" if title is None else str(title))
    kept: list[str] = []
    for ch in text:
        if ch in _ILLEGAL_FILENAME_CHARS:
            continue
        code = ord(ch)
        if code < 32 or 0x7F <= code <= 0x9F:
            continue
        kept.append(ch)
    cleaned = re.sub(r"\s+", " ", "".join(kept)).strip(" .")
    if not cleaned:
        return DEFAULT_TITLE
    if len(cleaned) > FILENAME_MAX_LEN:
        cleaned = cleaned[:FILENAME_MAX_LEN].rstrip(" .")
    if not cleaned:
        return DEFAULT_TITLE
    # Windows 保留设备名（CON/PRN/AUX/NUL/COM1..9/LPT1..9）不能作为文件名；加前缀规避。
    if cleaned.split(".", 1)[0].upper() in _RESERVED_BASENAMES:
        cleaned = ("_" + cleaned)[:FILENAME_MAX_LEN].rstrip(" .")
    return cleaned or DEFAULT_TITLE
