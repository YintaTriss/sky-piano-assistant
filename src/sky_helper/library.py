# -*- coding: utf-8 -*-
"""曲库索引：内置曲库（assets/library/*.json）+ 我的曲谱（user_dir/*.txt|*.json）+ 收藏。

线程安全（RLock）。只依赖标准库，导入无副作用。
扫描时逐个用 sheets.parse_sheet 解析，坏文件跳过并记录到 skipped，不会让索引崩溃。
"""
from __future__ import annotations

import json
import os
import shutil
import tempfile
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .sheets import KEY_CHARS, Sheet, SheetError, parse_sheet, safe_filename

_SOURCE_BUILTIN = "builtin"
_SOURCE_MINE = "mine"
_VALID_SCOPES = ("all", "mine", "favorites")


@dataclass(frozen=True)
class _Record:
    """索引里保存的轻量曲谱元数据；完整事件在 get_player_song 时按需解析并缓存。"""

    id: str
    source: str
    filename: str
    path: str
    title: str
    author: str
    transcribed_by: str
    bpm: float
    pitch_level: int
    note_count: int
    duration_ms: int
    event_count: int
    added_at: int | None
    mtime_ns: int
    size: int


class Library:
    """曲库索引与收藏持久化。"""

    def __init__(
        self,
        builtin_dir: str | os.PathLike[str],
        user_dir: str | os.PathLike[str],
        favorites_path: str | os.PathLike[str],
    ) -> None:
        self.builtin_dir: Path = Path(builtin_dir)
        self.user_dir: Path = Path(user_dir)
        self.favorites_path: Path = Path(favorites_path)
        self._lock = threading.RLock()
        self._builtin_records: dict[str, _Record] = {}
        self._user_records: dict[str, _Record] = {}
        self._builtin_skipped: list[dict[str, str]] = []
        self._user_skipped: list[dict[str, str]] = []
        self.skipped: list[dict[str, str]] = []
        self._favorites: set[str] = set()
        # id -> (path, mtime_ns, size, player_song)；文件变化时自动失效。
        self._player_cache: dict[str, tuple[str, int, int, dict[str, Any]]] = {}

        self.user_dir.mkdir(parents=True, exist_ok=True)
        with self._lock:
            self._favorites = self._load_favorites_locked()
            self._scan_builtin_locked()
            self._reload_user_locked()

    # ------------------------------------------------------------------ 扫描 / 索引
    @staticmethod
    def _iter_files(directory: Path, suffixes: frozenset[str]) -> list[Path]:
        """列出目录下一层满足后缀的普通文件（不递归）；目录不存在返回空列表。"""
        found: list[Path] = []
        try:
            with os.scandir(directory) as entries:
                for entry in entries:
                    try:
                        if entry.is_file() and Path(entry.name).suffix.lower() in suffixes:
                            found.append(Path(entry.path))
                    except OSError:
                        continue
        except OSError:
            return []
        found.sort(key=lambda p: (p.name.casefold(), p.name))
        return found

    @staticmethod
    def _build_record(
        file_path: Path, rid: str, source: str, sheet: Sheet, stat: os.stat_result
    ) -> _Record:
        added_at: int | None = None
        if source == _SOURCE_MINE:
            added_at = int(stat.st_mtime * 1000)
        return _Record(
            id=rid,
            source=source,
            filename=file_path.name,
            path=str(file_path.resolve()),
            title=sheet.title,
            author=sheet.author,
            transcribed_by=sheet.transcribed_by,
            bpm=sheet.bpm,
            pitch_level=sheet.pitch_level,
            note_count=sheet.note_count,
            duration_ms=sheet.duration_ms,
            event_count=len(sheet.events),
            added_at=added_at,
            mtime_ns=int(stat.st_mtime_ns),
            size=int(stat.st_size),
        )

    def _scan_dir_locked(
        self, directory: Path, suffixes: frozenset[str], source: str
    ) -> tuple[dict[str, _Record], list[dict[str, str]]]:
        records: dict[str, _Record] = {}
        skipped: list[dict[str, str]] = []
        prefix = "b:" if source == _SOURCE_BUILTIN else "m:"
        for file_path in self._iter_files(directory, suffixes):
            filename = file_path.name
            rid = prefix + filename
            try:
                sheet = parse_sheet(file_path)
                stat = file_path.stat()
                record = self._build_record(file_path, rid, source, sheet, stat)
            except SheetError as exc:
                skipped.append({"file": filename, "reason": str(exc) or "无法解析的琴谱文件"})
                continue
            except OSError as exc:
                skipped.append({"file": filename, "reason": f"无法读取曲谱文件：{exc}"})
                continue
            except Exception as exc:  # 防御：任何坏文件都不能让整个索引崩溃
                skipped.append({"file": filename, "reason": f"解析曲谱失败：{exc}"})
                continue
            records[rid] = record
        return records, skipped

    def _scan_builtin_locked(self) -> None:
        self._builtin_records, self._builtin_skipped = self._scan_dir_locked(
            self.builtin_dir, frozenset({".json"}), _SOURCE_BUILTIN
        )
        self._refresh_skipped_locked()

    def _refresh_skipped_locked(self) -> None:
        self.skipped = [*self._builtin_skipped, *self._user_skipped]

    def _reload_user_locked(self) -> None:
        self._user_records, self._user_skipped = self._scan_dir_locked(
            self.user_dir, frozenset({".txt", ".json"}), _SOURCE_MINE
        )
        self._refresh_skipped_locked()
        # 我的曲谱可能被覆盖，清掉缓存的演奏数据。
        self._player_cache.clear()

    def reload_user(self) -> None:
        """仅重新扫描 user_dir（*.txt / *.json）。"""
        with self._lock:
            try:
                self.user_dir.mkdir(parents=True, exist_ok=True)
            except OSError:
                pass
            self._reload_user_locked()

    # ------------------------------------------------------------------ 收藏
    def _load_favorites_locked(self) -> set[str]:
        try:
            raw = self.favorites_path.read_text(encoding="utf-8-sig")
            data = json.loads(raw)
        except Exception:
            return set()
        if isinstance(data, dict):
            # 容错：也接受 {"favorites": [...]} 这种包装写法。
            data = data.get("favorites", data.get("ids"))
        if not isinstance(data, list):
            return set()
        return {item for item in data if isinstance(item, str)}

    def _save_favorites_locked(self) -> None:
        path = self.favorites_path
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(sorted(self._favorites), ensure_ascii=False, indent=2) + "\n"
        fd, tmp_name = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=str(path.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp_name, path)
        except Exception:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            raise

    # ------------------------------------------------------------------ 查询
    def _lookup_locked(self, song_id: object) -> _Record | None:
        if not isinstance(song_id, str):
            return None
        record = self._user_records.get(song_id)
        if record is None:
            record = self._builtin_records.get(song_id)
        return record

    def _item_locked(self, record: _Record) -> dict[str, Any]:
        return {
            "id": record.id,
            "title": record.title,
            "author": record.author,
            "transcribedBy": record.transcribed_by,
            "bpm": record.bpm,
            "pitchLevel": record.pitch_level,
            "noteCount": record.note_count,
            "durationMs": record.duration_ms,
            "source": record.source,
            "favorite": record.id in self._favorites,
            "addedAt": record.added_at,
        }

    def list(self, scope: str = "all", q: str = "") -> list[dict[str, Any]]:
        """返回曲谱条目列表。mine 在前按 addedAt 降序，builtin 按 title.casefold()。"""
        scope_norm = scope.strip().lower() if isinstance(scope, str) else "all"
        if scope_norm not in _VALID_SCOPES:
            scope_norm = "all"
        needle = q.strip().casefold() if isinstance(q, str) else ""
        with self._lock:
            mine = sorted(
                self._user_records.values(),
                key=lambda r: (-(r.added_at or 0), r.title.casefold(), r.id),
            )
            builtin = sorted(
                self._builtin_records.values(),
                key=lambda r: (r.title.casefold(), r.id),
            )
            if scope_norm == "mine":
                ordered = mine
            elif scope_norm == "favorites":
                ordered = [r for r in (*mine, *builtin) if r.id in self._favorites]
            else:
                ordered = [*mine, *builtin]
            if needle:
                def _matches(record: _Record) -> bool:
                    return any(
                        needle in field
                        for field in (
                            record.title.casefold(),
                            record.author.casefold(),
                            record.transcribed_by.casefold(),
                            record.filename.casefold(),
                        )
                    )

                ordered = [r for r in ordered if _matches(r)]
            return [self._item_locked(r) for r in ordered]

    def counts(self) -> dict[str, int]:
        with self._lock:
            return {
                "all": len(self._user_records) + len(self._builtin_records),
                "mine": len(self._user_records),
                "favorites": sum(
                    1
                    for record in (*self._user_records.values(), *self._builtin_records.values())
                    if record.id in self._favorites
                ),
                "skipped": len(self.skipped),
            }

    def get(self, song_id: str) -> dict[str, Any]:
        """返回单个 item；不存在抛 KeyError。"""
        with self._lock:
            record = self._lookup_locked(song_id)
            if record is None:
                raise KeyError(f"未找到曲谱：{song_id}")
            return self._item_locked(record)

    def get_player_song(self, song_id: str) -> dict[str, Any]:
        """返回播放器所需的曲谱：events 为 [(time_ms, [物理按键字符...])]。"""
        with self._lock:
            record = self._lookup_locked(song_id)
            if record is None:
                raise KeyError(f"未找到曲谱：{song_id}")
            cached = self._player_cache.get(record.id)
            if cached is not None:
                cached_path, cached_mtime, cached_size, cached_song = cached
                try:
                    stat = os.stat(record.path)
                    unchanged = (
                        cached_path == record.path
                        and cached_mtime == record.mtime_ns
                        and cached_size == record.size
                        and int(stat.st_mtime_ns) == record.mtime_ns
                        and int(stat.st_size) == record.size
                    )
                except OSError:
                    unchanged = False
                if unchanged:
                    return self._copy_song(cached_song)
            sheet = parse_sheet(record.path)
            events: list[tuple[int, list[str]]] = [
                (int(time_ms), [KEY_CHARS[index] for index in key_indices])
                for time_ms, key_indices in sheet.events
            ]
            song: dict[str, Any] = {
                "id": record.id,
                "title": sheet.title,
                "author": sheet.author,
                "transcribedBy": sheet.transcribed_by,
                "bpm": sheet.bpm,
                "pitchLevel": sheet.pitch_level,
                "durationMs": sheet.duration_ms,
                "eventCount": len(events),
                "noteCount": sheet.note_count,
                "events": events,
                "path": record.path,
            }
            self._player_cache[record.id] = (record.path, record.mtime_ns, record.size, song)
            return self._copy_song(song)

    @staticmethod
    def _copy_song(song: dict[str, Any]) -> dict[str, Any]:
        copied = dict(song)
        copied["events"] = [(time_ms, list(keys)) for time_ms, keys in song["events"]]
        return copied

    def set_favorite(self, song_id: str, favorite: bool) -> bool:
        """设置/取消收藏并原子写入 favorites_path；未知 id 抛 KeyError。"""
        flag = bool(favorite)
        with self._lock:
            record = self._lookup_locked(song_id)
            if record is None:
                raise KeyError(f"未找到曲谱：{song_id}")
            previous = set(self._favorites)
            if flag:
                self._favorites.add(record.id)
            else:
                self._favorites.discard(record.id)
            try:
                self._save_favorites_locked()
            except Exception:
                self._favorites = previous
                raise
            return flag

    # ------------------------------------------------------------------ 导入生成的琴谱
    def delete_user(self, song_id: str) -> dict[str, Any]:
        """删除用户曲谱（仅 mine；内置曲谱只读）。移除 user_dir 对应文件并刷新索引/收藏/缓存。"""
        if not isinstance(song_id, str) or not song_id:
            raise KeyError("曲谱 id 无效")
        with self._lock:
            record = self._user_records.get(song_id)
            if record is None:
                if song_id in self._builtin_records:
                    raise PermissionError("内置曲库中的曲谱不可删除")
                raise KeyError("这首曲谱已不在曲库中")
            target = Path(record.path)
            try:
                base = self.user_dir.resolve()
                resolved = target.resolve()
                if resolved.parent != base:
                    raise PermissionError("只能删除我的曲谱目录中的文件")
            except PermissionError:
                raise
            except Exception:
                pass
            try:
                target.unlink()
            except FileNotFoundError:
                pass
            self._player_cache.pop(song_id, None)
            if song_id in self._favorites:
                self._favorites.discard(song_id)
                try: self._save_favorites_locked()
                except Exception: pass
            self._reload_user_locked()
            return {"id": song_id, "title": record.title, "path": str(target)}

    def add_generated(self, txt_path: str | os.PathLike[str], title: str) -> dict[str, Any]:
        """把生成的琴谱字节原样复制进 user_dir（safe_filename(title)+'.txt'），刷新索引并返回 item。"""
        source = Path(txt_path)
        if not source.is_file():
            raise FileNotFoundError(f"找不到生成的琴谱文件：{source}")
        filename = safe_filename(title) + ".txt"
        destination = self.user_dir / filename
        with self._lock:
            self.user_dir.mkdir(parents=True, exist_ok=True)
            fd, tmp_name = tempfile.mkstemp(
                prefix=".sky-import-", suffix=".tmp", dir=str(self.user_dir)
            )
            os.close(fd)
            try:
                shutil.copyfile(source, tmp_name)
                os.replace(tmp_name, destination)
            except Exception:
                try:
                    os.unlink(tmp_name)
                except OSError:
                    pass
                raise
            self._reload_user_locked()
            rid = "m:" + filename
            record = self._user_records.get(rid)
            if record is None:
                reason = next(
                    (item["reason"] for item in self._user_skipped if item["file"] == filename),
                    "生成的琴谱无法解析",
                )
                raise SheetError(f"生成的琴谱无法解析：{reason}")
            return self._item_locked(record)
