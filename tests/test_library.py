# -*- coding: utf-8 -*-
"""library.py 单元测试：内置/我的索引、坏文件跳过、搜索排序、收藏持久化、导入生成的琴谱。"""
from __future__ import annotations

import json
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import pytest

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(_ROOT / "src"))

from sky_helper.library import Library  # noqa: E402
from sky_helper.sheets import KEY_CHARS, SheetError  # noqa: E402

ITEM_KEYS = {
    "id", "title", "author", "transcribedBy", "bpm", "pitchLevel",
    "noteCount", "durationMs", "source", "favorite", "addedAt",
}
PLAYER_SONG_KEYS = {
    "id", "title", "author", "transcribedBy", "bpm", "pitchLevel",
    "durationMs", "eventCount", "noteCount", "events", "path",
}


def _notes(*pairs):
    return [{"time": t, "key": k} for t, k in pairs]


def _song(name, notes, author="", transcribed_by="", bpm=120, pitch=0):
    return {
        "name": name,
        "author": author,
        "transcribedBy": transcribed_by,
        "bpm": bpm,
        "pitchLevel": pitch,
        "songNotes": notes,
    }


def _write_sheet(path: Path, obj, encoding: str = "utf-8") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(json.dumps(obj, ensure_ascii=False).encode(encoding))
    return path


def _has_chinese(text: str) -> bool:
    return any("\u4e00" <= ch <= "\u9fff" for ch in text)


@pytest.fixture
def env(tmp_path):
    builtin = tmp_path / "builtin"
    builtin.mkdir()
    appdata = tmp_path / "appdata"
    user = appdata / "library"  # 故意不预先创建，验证 Library 自动创建
    fav = appdata / "favorites.json"

    # banana：UTF-16 带 BOM 的旧谱，含旧键名/负时间/同毫秒和弦/乱序/非法条目
    banana_notes = _notes(
        (0, "1Key0"), (100, "2Key1"), (100, "Key5"), (300, "3Key4"),
        (300, "2Key2"), (-50, "1Key14"), (200, "4Key0"),
    )
    _write_sheet(
        builtin / "b_banana.json",
        [_song("banana", banana_notes, author="Alice", transcribed_by="Bob", bpm=96, pitch=3)],
        "utf-16",
    )
    _write_sheet(
        builtin / "b_apple.json",
        [_song("Apple", _notes((0, "1Key0"), (250, "2Key1")))],
    )
    _write_sheet(
        builtin / "b_cherry.json",
        [_song("cherry", _notes((0, "Key0"), (500, "Key14")))],
    )
    # 坏文件：JSON 损坏、songNotes 为数字数组、没有可识别键
    (builtin / "broken_json.json").write_text("{not valid json", encoding="utf-8")
    _write_sheet(builtin / "broken_notes.json", {"name": "坏谱", "songNotes": [75, 89, -22]})
    _write_sheet(builtin / "broken_keys.json", {"name": "坏键", "songNotes": _notes((0, "9Key9"))})
    # 不应被索引的内容：非 json 后缀、子目录
    (builtin / "ignored.txt").write_text("not a sheet", encoding="utf-8")
    _write_sheet(builtin / "sub" / "hidden.json", [_song("hidden", _notes((0, "1Key0")))])

    return SimpleNamespace(builtin=builtin, user=user, fav=fav, appdata=appdata, tmp=tmp_path)


def _new_library(env) -> Library:
    return Library(str(env.builtin), str(env.user), str(env.fav))


# --------------------------------------------------------------------------- 初始化 / 扫描
def test_init_creates_user_dir_loads_builtin_and_skips_bad_files(env):
    assert not env.user.exists()
    lib = _new_library(env)
    assert env.user.is_dir()
    assert lib.builtin_dir == env.builtin and lib.user_dir == env.user and lib.favorites_path == env.fav
    assert lib.counts() == {"all": 3, "mine": 0, "favorites": 0, "skipped": 3}
    skipped_files = {entry["file"] for entry in lib.skipped}
    assert skipped_files == {"broken_json.json", "broken_notes.json", "broken_keys.json"}
    for entry in lib.skipped:
        assert set(entry) == {"file", "reason"}
        assert _has_chinese(entry["reason"])
    # 子目录与非 json 文件不会被索引
    assert all("hidden" not in item["title"] and "ignored" not in item["id"] for item in lib.list())


def test_missing_dirs_and_corrupt_favorites_do_not_crash(tmp_path):
    missing_builtin = tmp_path / "no_such_builtin"
    user = tmp_path / "deep" / "nested" / "mylib"
    bad_fav = tmp_path / "fav.json"
    bad_fav.write_text("{broken favorites", encoding="utf-8")
    lib = Library(missing_builtin, user, bad_fav)
    assert user.is_dir()
    assert lib.counts() == {"all": 0, "mine": 0, "favorites": 0, "skipped": 0}
    assert lib.list() == []
    assert lib.list("mine") == [] and lib.list("favorites") == []


@pytest.mark.parametrize(
    "content",
    ["{broken", "", "null", "123", '"just a string"', '{"foo": "bar"}', "[1, 2, 3]", '{"favorites": "bad"}'],
)
def test_corrupt_or_non_list_favorites_treated_as_empty(tmp_path, content):
    builtin = tmp_path / "b"
    builtin.mkdir()
    _write_sheet(builtin / "a.json", [_song("A", _notes((0, "1Key0")))])
    fav = tmp_path / "fav.json"
    fav.write_text(content, encoding="utf-8")
    lib = Library(builtin, tmp_path / "u", fav)
    assert lib.counts()["favorites"] == 0
    assert lib.get("b:a.json")["favorite"] is False
    assert lib.list("favorites") == []


def test_constructor_accepts_str_and_path(env):
    lib1 = Library(env.builtin, env.user, env.fav)
    lib2 = Library(str(env.builtin), str(env.user), str(env.fav))
    assert lib1.list() == lib2.list()
    assert isinstance(lib1.builtin_dir, Path)


# --------------------------------------------------------------------------- 列表 / 排序 / 搜索
def test_builtin_sorted_by_title_casefold(env):
    lib = _new_library(env)
    items = lib.list()
    assert [i["title"] for i in items] == ["Apple", "banana", "cherry"]
    assert [i["id"] for i in items] == ["b:b_apple.json", "b:b_banana.json", "b:b_cherry.json"]
    for item in items:
        assert set(item) == ITEM_KEYS
        assert item["source"] == "builtin"
        assert item["addedAt"] is None
        assert item["favorite"] is False


def test_item_fields_and_get(env):
    lib = _new_library(env)
    item = lib.get("b:b_banana.json")
    assert item == {
        "id": "b:b_banana.json",
        "title": "banana",
        "author": "Alice",
        "transcribedBy": "Bob",
        "bpm": 96.0,
        "pitchLevel": 3,
        "noteCount": 6,
        "durationMs": 300,
        "source": "builtin",
        "favorite": False,
        "addedAt": None,
    }
    assert isinstance(item["bpm"], float) and isinstance(item["pitchLevel"], int)
    assert lib.get("b:b_apple.json")["noteCount"] == 2
    with pytest.raises(KeyError):
        lib.get("b:not-there.json")
    with pytest.raises(KeyError):
        lib.get("m:not-there.txt")


@pytest.mark.parametrize(
    "query,expected_titles",
    [
        ("", ["Apple", "banana", "cherry"]),
        ("   ", ["Apple", "banana", "cherry"]),
        ("APP", ["Apple"]),
        ("apple", ["Apple"]),
        ("ALICE", ["banana"]),          # author，大小写不敏感
        ("bob", ["banana"]),             # transcribedBy
        ("Rry", ["cherry"]),             # title 子串
        ("b_cherry", ["cherry"]),        # 文件名子串（标题里没有）
        ("b_banana.json", ["banana"]),   # 含扩展名的文件名
        ("不存在", []),
        ("zzz", []),
    ],
)
def test_list_search_matches_title_author_transcriber_filename(env, query, expected_titles):
    lib = _new_library(env)
    assert [i["title"] for i in lib.list(q=query)] == expected_titles


def test_list_scope_filtering(env):
    lib = _new_library(env)
    assert [i["title"] for i in lib.list("all")] == ["Apple", "banana", "cherry"]
    assert lib.list("mine") == []
    assert lib.list("favorites") == []
    assert [i["title"] for i in lib.list("unknown-scope")] == ["Apple", "banana", "cherry"]


def test_mine_items_sorted_by_added_at_desc_and_listed_first(env):
    lib = _new_library(env)
    env.user.mkdir(parents=True, exist_ok=True)
    specs = [
        ("old.txt", "AAA Old", 1_700_000_001),
        ("new.txt", "ZZZ New", 1_700_000_003),
        ("mid.json", "MMM Mid", 1_700_000_002),
    ]
    for fname, title, ts in specs:
        path = _write_sheet(env.user / fname, [_song(title, _notes((0, "1Key0"), (100, "1Key1")))], "utf-16" if fname.endswith(".txt") else "utf-8")
        os.utime(path, (ts, ts))
    lib.reload_user()
    assert lib.counts() == {"all": 6, "mine": 3, "favorites": 0, "skipped": 3}
    items = lib.list()
    assert [i["title"] for i in items[:3]] == ["ZZZ New", "MMM Mid", "AAA Old"]
    assert [i["id"] for i in items[:3]] == ["m:new.txt", "m:mid.json", "m:old.txt"]
    assert [i["addedAt"] for i in items[:3]] == [1_700_000_003_000, 1_700_000_002_000, 1_700_000_001_000]
    assert all(i["source"] == "mine" and isinstance(i["addedAt"], int) for i in items[:3])
    # mine 在前，随后是按 title.casefold() 的 builtin
    assert [i["title"] for i in items[3:]] == ["Apple", "banana", "cherry"]
    assert [i["title"] for i in lib.list("mine")] == ["ZZZ New", "MMM Mid", "AAA Old"]
    assert lib.get("m:new.txt")["addedAt"] == 1_700_000_003_000


# --------------------------------------------------------------------------- 收藏
def test_favorite_toggle_persists_atomically_and_loads_in_new_instance(env):
    lib = _new_library(env)
    assert lib.set_favorite("b:b_banana.json", True) is True
    assert lib.get("b:b_banana.json")["favorite"] is True
    assert lib.get("b:b_apple.json")["favorite"] is False
    assert lib.counts() == {"all": 3, "mine": 0, "favorites": 1, "skipped": 3}
    assert [i["id"] for i in lib.list("favorites")] == ["b:b_banana.json"]
    assert json.loads(env.fav.read_text(encoding="utf-8")) == ["b:b_banana.json"]
    # 重复设置保持幂等
    assert lib.set_favorite("b:b_banana.json", True) is True
    assert json.loads(env.fav.read_text(encoding="utf-8")) == ["b:b_banana.json"]

    assert lib.set_favorite("b:b_cherry.json", True) is True
    assert json.loads(env.fav.read_text(encoding="utf-8")) == ["b:b_banana.json", "b:b_cherry.json"]
    assert [i["id"] for i in lib.list("favorites")] == ["b:b_banana.json", "b:b_cherry.json"]
    assert lib.counts()["favorites"] == 2
    # 收藏标记同步体现在 all 列表
    flags = {i["id"]: i["favorite"] for i in lib.list()}
    assert flags == {"b:b_banana.json": True, "b:b_cherry.json": True, "b:b_apple.json": False}

    # 新实例读取同一收藏文件 → 收藏恢复
    lib2 = _new_library(env)
    assert lib2.counts()["favorites"] == 2
    assert lib2.get("b:b_banana.json")["favorite"] is True
    assert [i["id"] for i in lib2.list("favorites")] == ["b:b_banana.json", "b:b_cherry.json"]

    # 取消收藏
    assert lib.set_favorite("b:b_banana.json", False) is False
    assert lib.get("b:b_banana.json")["favorite"] is False
    assert json.loads(env.fav.read_text(encoding="utf-8")) == ["b:b_cherry.json"]
    assert [i["id"] for i in lib.list("favorites")] == ["b:b_cherry.json"]
    assert lib.counts()["favorites"] == 1
    # 没有遗留临时文件
    leftovers = [p.name for p in env.fav.parent.iterdir() if p.name.endswith(".tmp")]
    assert leftovers == []


def test_favorite_unknown_id_raises_keyerror_without_changing_file(env):
    lib = _new_library(env)
    lib.set_favorite("b:b_apple.json", True)
    before = env.fav.read_bytes()
    with pytest.raises(KeyError):
        lib.set_favorite("b:ghost.json", True)
    with pytest.raises(KeyError):
        lib.set_favorite("m:ghost.txt", False)
    with pytest.raises(KeyError):
        lib.set_favorite(None, True)  # type: ignore[arg-type]
    assert env.fav.read_bytes() == before
    assert lib.counts()["favorites"] == 1


def test_load_favorites_ignores_stale_ids_and_non_strings(env):
    env.fav.parent.mkdir(parents=True, exist_ok=True)
    env.fav.write_text(json.dumps(["b:b_cherry.json", "b:deleted.json", "m:gone.txt", 7, None]), encoding="utf-8")
    lib = _new_library(env)
    assert lib.counts()["favorites"] == 1
    assert lib.get("b:b_cherry.json")["favorite"] is True
    assert [i["id"] for i in lib.list("favorites")] == ["b:b_cherry.json"]


def test_favorite_save_creates_missing_parent_directories(tmp_path):
    builtin = tmp_path / "b"
    builtin.mkdir()
    _write_sheet(builtin / "a.json", [_song("A", _notes((0, "1Key0")))])
    fav = tmp_path / "deep" / "nested" / "favorites.json"
    lib = Library(builtin, tmp_path / "u", fav)
    assert lib.set_favorite("b:a.json", True) is True
    assert fav.is_file()
    assert json.loads(fav.read_text(encoding="utf-8")) == ["b:a.json"]
    assert [p.name for p in fav.parent.iterdir()] == ["favorites.json"]


def test_favorites_file_is_utf8_json_array(env):
    lib = _new_library(env)
    lib.set_favorite("b:b_banana.json", True)
    raw = env.fav.read_bytes()
    text = raw.decode("utf-8")  # 必须是无 BOM 的合法 UTF-8
    data = json.loads(text)
    assert isinstance(data, list) and data == ["b:b_banana.json"]
    assert "b:b_banana.json" in text


# --------------------------------------------------------------------------- 演奏数据
def test_get_player_song_maps_merged_events_to_physical_keys(env):
    lib = _new_library(env)
    song = lib.get_player_song("b:b_banana.json")
    assert set(song) == PLAYER_SONG_KEYS
    assert song["id"] == "b:b_banana.json"
    assert song["title"] == "banana"
    assert song["author"] == "Alice"
    assert song["transcribedBy"] == "Bob"
    assert song["bpm"] == 96.0 and song["pitchLevel"] == 3
    assert song["durationMs"] == 300
    assert song["eventCount"] == 3
    assert song["noteCount"] == 6
    # 同一毫秒的多个 key 已合并；3Key4/Key5 已归一化；物理字符按索引升序
    assert song["events"] == [
        (0, ["Y", "/"]),
        (100, ["U", "H"]),
        (300, ["I", "P"]),
    ]
    assert isinstance(song["events"][0], tuple) and isinstance(song["events"][0][1], list)
    assert Path(song["path"]) == (env.builtin / "b_banana.json").resolve()
    for _, keys in song["events"]:
        assert all(k in KEY_CHARS for k in keys)
    assert lib.get_player_song("b:b_cherry.json")["events"] == [(0, ["Y"]), (500, ["/"])]
    with pytest.raises(KeyError):
        lib.get_player_song("b:ghost.json")


def test_get_player_song_returns_defensive_copies_and_caches(env):
    lib = _new_library(env)
    first = lib.get_player_song("b:b_banana.json")
    assert first["events"][0][1] == ["Y", "/"]
    first["events"][0][1].append("X")
    first["events"].append((999, ["Y"]))
    first["title"] = "被调用方改坏"
    second = lib.get_player_song("b:b_banana.json")  # 命中缓存也必须返回干净副本
    assert second["title"] == "banana"
    assert second["events"] == [(0, ["Y", "/"]), (100, ["U", "H"]), (300, ["I", "P"])]
    assert lib.get("b:b_banana.json")["title"] == "banana"


# --------------------------------------------------------------------------- add_generated
def _write_generated(path: Path, name: str, notes, author="我", transcribed_by="Sky弹琴助手", bpm=100) -> bytes:
    path.parent.mkdir(parents=True, exist_ok=True)
    obj = _song(name, notes, author=author, transcribed_by=transcribed_by, bpm=bpm)
    path.write_bytes(json.dumps([obj], ensure_ascii=False).encode("utf-16"))
    return path.read_bytes()


def test_add_generated_copies_bytes_indexes_and_returns_item(env):
    lib = _new_library(env)
    src = env.tmp / "out" / "generated.txt"
    src_bytes = _write_generated(src, "生成的歌", _notes((0, "1Key0"), (200, "2Key1")))
    item = lib.add_generated(str(src), "我的/第一首:歌?")
    expected_name = "我的第一首歌.txt"
    assert item["id"] == "m:" + expected_name
    assert set(item) == ITEM_KEYS
    assert item["source"] == "mine"
    assert item["title"] == "生成的歌"
    assert item["author"] == "我"
    assert item["transcribedBy"] == "Sky弹琴助手"
    assert item["bpm"] == 100.0 and item["pitchLevel"] == 0
    assert item["noteCount"] == 2 and item["durationMs"] == 200
    assert item["favorite"] is False
    assert isinstance(item["addedAt"], int) and item["addedAt"] > 1_600_000_000_000
    dst = env.user / expected_name
    assert dst.is_file()
    assert dst.read_bytes() == src_bytes  # 字节原样复制（UTF-16 BOM 保留）
    assert src.read_bytes() == src_bytes  # 源文件不动
    assert sorted(p.name for p in env.user.iterdir()) == [expected_name]  # 无临时文件残留
    assert lib.counts() == {"all": 4, "mine": 1, "favorites": 0, "skipped": 3}
    assert lib.get(item["id"]) == item
    items = lib.list()
    assert items[0]["id"] == item["id"] and items[0]["source"] == "mine"
    assert [i["title"] for i in items[1:]] == ["Apple", "banana", "cherry"]
    assert [i["title"] for i in lib.list("mine")] == ["生成的歌"]
    song = lib.get_player_song(item["id"])
    assert song["id"] == item["id"]
    assert song["events"] == [(0, ["Y"]), (200, ["U"])]
    assert song["eventCount"] == 2 and song["noteCount"] == 2 and song["durationMs"] == 200
    assert Path(song["path"]) == dst.resolve()


def test_add_generated_same_title_creates_versioned_copy_and_refreshes_player_song(env):
    lib = _new_library(env)
    src1 = env.tmp / "out" / "v1.txt"
    _write_generated(src1, "第一版", _notes((0, "1Key0"), (200, "2Key1")))
    item1 = lib.add_generated(src1, "同名曲")
    assert item1["title"] == "第一版"
    old_song = lib.get_player_song(item1["id"])
    assert old_song["events"] == [(0, ["Y"]), (200, ["U"])]

    src2 = env.tmp / "out" / "v2.txt"
    v2_notes = _notes((0, "Key14"), (50, "3Key5"), (50, "1Key1"), (120, "2Key2"))
    bytes2 = _write_generated(src2, "第二版", v2_notes, author="新作者", bpm=88)
    time.sleep(0.01)
    item2 = lib.add_generated(src2, "同名曲")
    assert item2["id"] == "m:同名曲（版本2）.txt"
    assert item2["title"] == "同名曲（版本2）" and item2["author"] == "新作者"
    assert item2["noteCount"] == 4 and item2["durationMs"] == 120
    assert item2["addedAt"] >= item1["addedAt"]
    assert (env.user / "同名曲（版本2）.txt").is_file()
    assert (env.user / "同名曲.txt").read_bytes() == src1.read_bytes()  # 旧版不被覆盖
    assert lib.counts() == {"all": 5, "mine": 2, "favorites": 0, "skipped": 3}
    assert set(i["id"] for i in lib.list("mine")) == {"m:同名曲.txt", "m:同名曲（版本2）.txt"}
    assert lib.get(item1["id"])["title"] == "第一版"
    new_song = lib.get_player_song(item2["id"])
    assert new_song["title"] == "同名曲（版本2）"
    assert new_song["events"] == [(0, ["/"]), (50, ["U", "H"]), (120, ["I"])]
    assert old_song["events"] == [(0, ["Y"]), (200, ["U"])]


def test_add_generated_empty_title_uses_fallback_filename(env):
    lib = _new_library(env)
    src = env.tmp / "gen.txt"
    _write_generated(src, "内部曲名", _notes((0, "1Key0")))
    item = lib.add_generated(src, "")
    assert item["id"] == "m:未命名曲谱.txt"
    assert item["title"] == "内部曲名"  # 曲名取谱面里的 name，文件名取 safe_filename(title)
    assert (env.user / "未命名曲谱.txt").is_file()
    item2 = lib.add_generated(src, "   ...   ")
    assert item2["id"] == "m:未命名曲谱（版本2）.txt"
    assert (env.user / "未命名曲谱.txt").is_file()


def test_add_generated_missing_source_raises_and_leaves_library_unchanged(env):
    lib = _new_library(env)
    with pytest.raises(FileNotFoundError):
        lib.add_generated(env.tmp / "nope.txt", "不存在")
    assert lib.counts() == {"all": 3, "mine": 0, "favorites": 0, "skipped": 3}
    assert list(env.user.iterdir()) == []


def test_add_generated_invalid_sheet_raises_sheet_error(env):
    lib = _new_library(env)
    bad = env.tmp / "bad.txt"
    bad.write_text("this is not a sheet", encoding="utf-8")
    with pytest.raises(SheetError):
        lib.add_generated(bad, "坏谱")
    # 坏文件已经替换进 user_dir，reload_user 把它记录为 skipped 而不是崩溃
    assert lib.counts()["mine"] == 0
    assert any(s["file"] == "坏谱.txt" and _has_chinese(s["reason"]) for s in lib.skipped)


def test_favorite_works_for_mine_items_and_persists_unicode(env):
    lib = _new_library(env)
    src = env.tmp / "gen.txt"
    _write_generated(src, "中文曲谱", _notes((0, "1Key0")))
    item = lib.add_generated(src, "中文/曲谱:名字")
    assert item["id"] == "m:中文曲谱名字.txt"
    assert lib.set_favorite(item["id"], True) is True
    assert lib.list("mine")[0]["favorite"] is True
    assert lib.list("favorites") == [lib.get(item["id"])]
    assert lib.counts()["favorites"] == 1
    # 文件为 UTF-8，且保留中文原始字符
    text = env.fav.read_bytes().decode("utf-8")
    assert "m:中文曲谱名字.txt" in text
    assert json.loads(text) == ["m:中文曲谱名字.txt"]
    lib2 = _new_library(env)
    assert lib2.get(item["id"])["favorite"] is True
    assert [i["id"] for i in lib2.list("favorites")] == ["m:中文曲谱名字.txt"]


# --------------------------------------------------------------------------- reload_user
def test_reload_user_only_rescans_user_dir_and_updates_counts(env):
    lib = _new_library(env)
    assert lib.counts() == {"all": 3, "mine": 0, "favorites": 0, "skipped": 3}
    # 外部直接往 user_dir 放文件 / 坏文件 / 其他后缀 / 子目录
    env.user.mkdir(parents=True, exist_ok=True)
    good = _write_sheet(env.user / "external.txt", [_song("外部曲", _notes((0, "1Key0"), (400, "1Key2")))], "utf-16")
    _write_sheet(env.user / "external.json", [_song("外部JSON曲", _notes((0, "Key3")))])
    (env.user / "bad_user.txt").write_text("broken", encoding="utf-8")
    (env.user / "readme.md").write_text("ignored", encoding="utf-8")
    _write_sheet(env.user / "sub" / "nested.txt", [_song("nested", _notes((0, "1Key0")))])
    os.utime(good, (1_700_000_100, 1_700_000_100))
    lib.reload_user()
    c = lib.counts()
    assert c["all"] == 5 and c["mine"] == 2 and c["skipped"] == 4 and c["favorites"] == 0
    mine_titles = {i["title"] for i in lib.list("mine")}
    assert mine_titles == {"外部曲", "外部JSON曲"}
    assert any(s["file"] == "bad_user.txt" for s in lib.skipped)
    assert all("nested" not in i["title"] for i in lib.list())
    # builtin 索引未受 reload_user 影响
    assert [i["title"] for i in lib.list()[2:]] == ["Apple", "banana", "cherry"]

    # 删除一个用户文件、修复坏文件、再 reload
    good.unlink()
    _write_sheet(env.user / "bad_user.txt", [_song("修好的曲", _notes((0, "1Key0")))], "utf-16")
    lib.reload_user()
    c2 = lib.counts()
    assert c2["all"] == 5 and c2["mine"] == 2 and c2["skipped"] == 3
    assert {i["title"] for i in lib.list("mine")} == {"修好的曲", "外部JSON曲"}
    with pytest.raises(KeyError):
        lib.get("m:external.txt")


# --------------------------------------------------------------------------- 线程安全
def test_concurrent_favorites_and_listing_are_thread_safe(env):
    lib = _new_library(env)
    ids = ["b:b_apple.json", "b:b_banana.json", "b:b_cherry.json"]

    def worker(worker_id: int) -> int:
        steps = 0
        for j in range(8):
            target = ids[(worker_id + j) % len(ids)]
            lib.set_favorite(target, (worker_id + j) % 2 == 0)
            lib.list("favorites")
            lib.list("all", q="a")
            lib.counts()
            lib.get(target)
            steps += 1
        return steps

    with ThreadPoolExecutor(max_workers=5) as pool:
        results = list(pool.map(worker, range(5)))
    assert results == [8] * 5
    saved = json.loads(env.fav.read_text(encoding="utf-8"))
    assert isinstance(saved, list) and len(saved) == len(set(saved))
    assert saved == sorted(saved)
    assert lib.counts()["favorites"] == len(saved)
    assert sorted(i["id"] for i in lib.list("favorites")) == sorted(saved)
    assert [p.name for p in env.fav.parent.iterdir() if p.name.endswith(".tmp")] == []


# --------------------------------------------------------------------------- 真实内置曲库冒烟
def test_real_builtin_library_smoke(tmp_path):
    builtin = _ROOT / "assets" / "library"
    if not builtin.is_dir():
        pytest.skip("assets/library 不存在")
    started = time.monotonic()
    lib = Library(builtin, tmp_path / "user_lib", tmp_path / "favorites.json")
    elapsed = time.monotonic() - started
    counts = lib.counts()
    # 1588 个 json：5 个解析失败 + 10 个 songNotes 为数字数组 → 1573 个有效、15 个跳过
    assert counts == {"all": 1573, "mine": 0, "favorites": 0, "skipped": 15}
    skipped = {entry["file"]: entry["reason"] for entry in lib.skipped}
    for bad_file in ("null.json", "old money.json", "明明就(1).json", "光遇本本.json", "《撒野》-何以解忧.json"):
        assert bad_file in skipped
        assert _has_chinese(skipped[bad_file])
    items = lib.list()
    assert len(items) == 1573
    assert all(i["source"] == "builtin" and i["addedAt"] is None for i in items)
    folded = [i["title"].casefold() for i in items]
    assert folded == sorted(folded)
    assert elapsed < 30  # 仅防严重退化的宽松上限

    # UTF-16 旧谱：元数据、BPM、定调、音符数
    legacy_id = "b:-Late for the Date- 安迪Zoey.json"
    legacy_item = lib.get(legacy_id)
    assert legacy_item["title"] == "-Late for the Date- 安迪Zoey"
    assert legacy_item["author"] == "安迪Zoey" and legacy_item["transcribedBy"] == "安迪Zoey"
    assert legacy_item["bpm"] == 273.0 and legacy_item["pitchLevel"] == 4
    assert legacy_item["noteCount"] == 301 and legacy_item["durationMs"] == 116508
    song = lib.get_player_song(legacy_id)
    assert song["eventCount"] == len(song["events"]) == 208
    assert song["events"][:3] == [(0, ["I"]), (438, ["H"]), (876, ["I", "P", "J"])]
    assert song["events"][-1][0] == 116508

    # 需要键名归一化的旧谱（裸 KeyN / 2KeyN 混排）也能映射为合法物理按键
    normalized_song = lib.get_player_song("b:Do-Re-Mi.json")
    assert normalized_song["title"] == "Do-Re-Mi"
    assert normalized_song["bpm"] == 120.0  # 原文件 bpm 为 None → 缺省 120
    assert normalized_song["events"][0] == (780, ["Y"])
    assert normalized_song["eventCount"] == len(normalized_song["events"]) == 69
    times = [t for t, _ in normalized_song["events"]]
    assert times == sorted(set(times))
    assert all(k in KEY_CHARS for _, keys in normalized_song["events"] for k in keys)
    assert all(len(keys) == len(set(keys)) for _, keys in normalized_song["events"])
    # 归一化过的文件：原始可识别键数 < 有效音符总数
    normalized_only = lib.get_player_song("b:Binary_Sunset_Star_Wars.json")
    assert normalized_only["events"] and all(k in KEY_CHARS for _, keys in normalized_only["events"] for k in keys)
    assert normalized_only["noteCount"] == 61
