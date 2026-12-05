"""MapMemo のメモの読み書きの確認（すべて一時フォルダで行い、実際の Beat Saber フォルダには触れない）。"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path

import pytest

from mybeatsaberstats.playlist import map_memo as mm

H = "0123456789ABCDEF0123456789ABCDEF01234567"
BOM = b"\xef\xbb\xbf"
NONE = mm.MemoState(mm.STATUS_NONE)


def info(**kw):
    base = dict(song_hash=H, song_name="Song", song_author="Artist", level_author="Mapper", bsr_code="1a2b")
    base.update(kw)
    return mm.SongInfo(**base)


@pytest.fixture
def d(tmp_path):
    folder = tmp_path / "bs" / "UserData" / "MapMemo"
    folder.mkdir(parents=True)
    return folder


def put(d: Path, memo="old", name=f"{H}(a - b).json", bom=True, **extra) -> Path:
    data = {"key": f"custom_level_{H}", "songName": "S", "memo": memo,
            "updatedAt": "2025-01-01T00:00:00.1234567Z", **extra}
    path = d / name
    path.write_bytes((BOM if bom else b"") + json.dumps(data, ensure_ascii=False, indent=2).replace("\n", "\r\n").encode())
    return path


def files(d: Path):
    return sorted(p.name for p in d.iterdir())


def read(path: Path):
    return json.loads(path.read_bytes().decode("utf-8-sig"))


def test_create_without_folder(tmp_path):
    (tmp_path / "bs").mkdir()
    d = mm.memo_dir_for(str(tmp_path / "bs"))
    assert mm.load_memo(d, H) == NONE and not d.exists()  # 表示するだけでは作らない
    assert mm.save_memo(d, info(song_hash=H.lower()), NONE, "一行目\n二行目😀") == mm.RESULT_CREATED
    assert files(d) == [f"{H}(Song - Mapper [1a2b]).json"]
    raw = (d / files(d)[0]).read_bytes()
    assert raw.startswith(BOM) and b"\r\n  \"songName\"" in raw
    data = read(d / files(d)[0])
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d+Z", data.pop("updatedAt"))
    assert data == {
        "key": f"custom_level_{H}", "songName": "Song", "songAuthor": "Artist", "levelAuthor": "Mapper",
        "memo": "一行目\n二行目😀", "bsrCode": "1a2b", "beatSaverUrl": "https://beatsaver.com/maps/1a2b",
        "autoCreateEmptyMemo": False,
    }


def test_create_without_bsr(d):
    mm.save_memo(d, info(bsr_code="", song_name=" ", level_author=""), NONE, "x")
    assert files(d) == [f"{H}(unknown - unknown).json"]
    data = read(d / files(d)[0])
    assert data["bsrCode"] == "" and data["beatSaverUrl"] == ""


def test_missing_beatsaber_folder_is_not_created(tmp_path):
    d = mm.memo_dir_for(str(tmp_path / "gone"))
    with pytest.raises(OSError):
        mm.save_memo(d, info(), NONE, "x")
    assert not (tmp_path / "gone").exists()


@pytest.mark.parametrize("bom", [True, False])
def test_update_changes_only_memo_and_date(d, bom):
    path = put(d, bom=bom, unknown={"b": [1.10, None, "日本"], "a": 1e400}, autoCreateEmptyMemo=False)
    before = path.read_bytes()
    state = mm.load_memo(d, H)
    assert state.text == "old"
    assert mm.save_memo(d, info(song_name="different"), state, "new\nline") == mm.RESULT_UPDATED
    after = path.read_bytes()
    assert files(d) == [path.name] and after.startswith(BOM) == bom
    cut = lambda raw: re.sub(rb'("memo"|"updatedAt"): "(?:[^"\\]|\\.)*"', rb"\1", raw)
    assert cut(before) == cut(after)
    assert read(path)["memo"] == "new\nline" and read(path)["updatedAt"] > "2026"


def test_update_auto_created(d):
    path = put(d, memo="", autoCreateEmptyMemo=True)
    mm.save_memo(d, info(), mm.load_memo(d, H), "text")
    assert read(path)["autoCreateEmptyMemo"] is False and read(path)["memo"] == "text"


@pytest.mark.parametrize("body", ["{}", '{"key":"k"}', '{\n  "key": "k",\n  "memo": null\n}', '{"Memo":"z"}'])
def test_old_memo_without_fields(d, body):
    path = d / f"{H}(x).json"
    path.write_text(body, encoding="utf-8")
    state = mm.load_memo(d, H)
    assert state.status == mm.STATUS_OK and state.text == ("z" if "Memo" in body else "")
    assert mm.save_memo(d, info(), state, "t") == mm.RESULT_UPDATED
    data = read(path)
    assert data.get("memo", data.get("Memo")) == "t" and "updatedAt" in data
    assert ("key" in body) == ("key" in data)


@pytest.mark.parametrize("text", ["", "  ", "\n \n\t"])
def test_blank_deletes(d, text):
    path = put(d)
    other = put(d, name=f"{'F' * 40}(a - b).json")
    assert mm.save_memo(d, info(), mm.load_memo(d, H), text) == mm.RESULT_DELETED
    assert not path.exists() and other.exists()
    assert mm.save_memo(d, info(), NONE, text) == mm.RESULT_UNCHANGED


def test_unchanged_writes_nothing(d):
    path = put(d, memo="a\r\n<br>b ", autoCreateEmptyMemo=True)
    stat = path.stat()
    state = mm.load_memo(d, H)
    assert mm.save_memo(d, info(), state, state.text) == mm.RESULT_UNCHANGED
    assert path.stat().st_mtime_ns == stat.st_mtime_ns
    path.unlink()
    empty = put(d, memo="")  # 自動作成の空メモを開いてそのまま保存しても消さない
    assert mm.save_memo(d, info(), mm.load_memo(d, H), "") == mm.RESULT_UNCHANGED and empty.exists()


def test_case_insensitive(d):
    path = put(d, name=f"{H.lower()}(a).JSON")
    put(d, name=f"{H}x.json")
    put(d, name=f"{H}(a).json.tmp")
    assert mm.load_memo(d, H).path == path
    assert mm.load_memo(d, H.lower()).path == path
    mm.save_memo(d, info(), mm.load_memo(d, H), "n")
    assert path.name in files(d)


def test_duplicate_is_blocked(d):
    put(d), put(d, name=f"{H.lower()}(z).json")
    state = mm.load_memo(d, H)
    assert state.status == mm.STATUS_DUPLICATE and "2 memo files" in state.reason
    for opened in (state, NONE):
        for text in ("x", ""):
            if opened is NONE and not text:
                continue
            with pytest.raises(mm.MemoBlocked):
                mm.save_memo(d, info(), opened, text)
    assert len(files(d)) == 2


@pytest.mark.parametrize("raw", [b"", b"{", b"[]", b"null", b'"x"', b'{"memo": 1}', b'{"memo": ["a"]}', b"\xff\xfe{",
                                 b'{"memo":"a"} x', b'{"memo":"a",}', b'{"memo" "a"}', pytest.param(b"{\"a\":" + b"[" * 100000, id="deep")])
def test_broken_is_blocked(d, raw):
    path = put(d)
    opened = mm.load_memo(d, H)
    path.write_bytes(raw)
    state = mm.load_memo(d, H)
    assert state.status == mm.STATUS_BROKEN and state.reason
    for o in (state, opened):
        for text in ("x", ""):
            with pytest.raises(mm.MemoBlocked):
                mm.save_memo(d, info(), o, text)
    assert path.read_bytes() == raw and files(d) == [path.name]


def test_unreadable_is_blocked(d, monkeypatch):
    put(d)
    monkeypatch.setattr(Path, "read_bytes", lambda self: (_ for _ in ()).throw(PermissionError("locked")))
    state = mm.load_memo(d, H)
    assert state.status == mm.STATUS_BROKEN and "locked" in state.reason
    with pytest.raises(mm.MemoBlocked):
        mm.save_memo(d, info(), NONE, "x")


def test_external_update(d):
    path = put(d)
    opened = mm.load_memo(d, H)
    path = put(d, memo="game", extra=5)
    with pytest.raises(mm.MemoConflict) as c:
        mm.save_memo(d, info(), opened, "mine")
    assert c.value.kind == mm.CONFLICT_UPDATED and c.value.current.text == "game" and read(path)["memo"] == "game"
    put(d, memo="game2", extra=6)  # 確認している間にまた変わったら、もう一度確認する
    with pytest.raises(mm.MemoConflict) as c2:
        mm.save_memo(d, info(), opened, "mine", c.value.current)
    assert mm.save_memo(d, info(), opened, "mine", c2.value.current) == mm.RESULT_UPDATED
    assert read(path)["memo"] == "mine" and read(path)["extra"] == 6


def test_external_update_then_delete(d):
    path = put(d)
    opened = mm.load_memo(d, H)
    path.unlink()
    renamed = put(d, memo="game", name=f"{H}(renamed).json")
    with pytest.raises(mm.MemoConflict) as c:
        mm.save_memo(d, info(), opened, "")
    assert c.value.kind == mm.CONFLICT_UPDATED and renamed.exists()
    assert mm.save_memo(d, info(), opened, "", c.value.current) == mm.RESULT_DELETED and files(d) == []


@pytest.mark.parametrize("entered", ["mine", ""])
def test_game_saves_after_last_check(d, monkeypatch, entered):
    path = put(d)
    opened = mm.load_memo(d, H)
    rename = os.rename

    def game_then_claim(source, destination):
        if source == path:
            # MapMemo の SaveAsync と同じく旧ファイルを削除して書き直す。
            path.unlink()
            put(d, memo="game", extra=2)
        return rename(source, destination)

    with monkeypatch.context() as mp:
        mp.setattr(os, "rename", game_then_claim)
        with pytest.raises(mm.MemoConflict) as conflict:
            mm.save_memo(d, info(), opened, entered)
    assert conflict.value.kind == mm.CONFLICT_UPDATED
    assert conflict.value.current.text == "game"
    assert read(path)["extra"] == 2
    assert files(d) == [path.name]

    result = mm.save_memo(d, info(), opened, entered, conflict.value.current)
    if entered:
        assert result == mm.RESULT_UPDATED
        assert read(path)["memo"] == entered and read(path)["extra"] == 2
    else:
        assert result == mm.RESULT_DELETED
        assert not path.exists()


@pytest.mark.parametrize("entered", ["mine", ""])
@pytest.mark.parametrize("renamed", [False, True])
def test_game_recreates_memo_after_claim(d, monkeypatch, entered, renamed):
    path = put(d)
    game_path = path.with_name(f"{H}(renamed).json") if renamed else path
    opened = mm.load_memo(d, H)
    rename = os.rename

    def claim_then_game(source, destination):
        rename(source, destination)
        if source == path:
            put(d, memo="game", name=game_path.name)

    monkeypatch.setattr(os, "rename", claim_then_game)
    with pytest.raises(mm.MemoConflict) as conflict:
        mm.save_memo(d, info(), opened, entered)
    assert conflict.value.kind == mm.CONFLICT_UPDATED
    assert read(game_path)["memo"] == "game" and files(d) == [game_path.name]


@pytest.mark.parametrize("renamed", [False, True])
def test_game_recreates_memo_at_publish(d, monkeypatch, renamed):
    path = put(d)
    game_path = path.with_name(f"{H}(renamed).json") if renamed else path
    opened = mm.load_memo(d, H)
    publish = mm._publish_file

    def game_then_publish(source, destination):
        if source.suffix == ".tmp":
            put(d, memo="game", name=game_path.name)
        publish(source, destination)

    monkeypatch.setattr(mm, "_publish_file", game_then_publish)
    with pytest.raises(mm.MemoConflict) as conflict:
        mm.save_memo(d, info(), opened, "mine")
    assert conflict.value.current.text == "game"
    assert read(game_path)["memo"] == "game" and files(d) == [game_path.name]


def test_external_create(d):
    path = put(d, memo="game", extra=1)
    with pytest.raises(mm.MemoConflict) as c:
        mm.save_memo(d, info(), NONE, "mine")
    assert c.value.kind == mm.CONFLICT_CREATED and read(path)["memo"] == "game"
    mm.save_memo(d, info(), NONE, "mine", c.value.current)
    assert files(d) == [path.name] and read(path)["memo"] == "mine" and read(path)["extra"] == 1


def test_external_delete(d):
    path = put(d)
    opened = mm.load_memo(d, H)
    path.unlink()
    assert mm.save_memo(d, info(), opened, "") == mm.RESULT_UNCHANGED
    with pytest.raises(mm.MemoConflict) as c:
        mm.save_memo(d, info(), opened, "mine")
    assert c.value.kind == mm.CONFLICT_DELETED and files(d) == []
    assert mm.save_memo(d, info(), opened, "mine", c.value.current) == mm.RESULT_CREATED
    assert read(d / files(d)[0])["memo"] == "mine"


@pytest.mark.parametrize("where", ["rename", "fsync"])
def test_write_failure_keeps_original(d, monkeypatch, where):
    path = put(d)
    before = path.read_bytes()
    seen = []

    def fail(*args):
        seen.extend(files(d))
        raise PermissionError("denied")

    monkeypatch.setattr(os, where, fail)
    monkeypatch.setattr(mm.time, "sleep", lambda _s: None)
    with pytest.raises(OSError):
        mm.save_memo(d, info(), mm.load_memo(d, H), "new")
    assert path.read_bytes() == before and files(d) == [path.name]
    # 書いている間の一時ファイルは MapMemo の検索 `{hash}(*.json` に一致しない
    temps = [n for n in seen if n != path.name]
    assert temps and not any(n.endswith(".json") or n.upper().startswith(H) for n in temps)
    monkeypatch.undo()
    assert mm.save_memo(d, info(), mm.load_memo(d, H), "new") == mm.RESULT_UPDATED


def test_delete_failure_keeps_original(d, monkeypatch):
    path = put(d)
    monkeypatch.setattr(os, "unlink", lambda p: (_ for _ in ()).throw(PermissionError("denied")))
    with pytest.raises(OSError):
        mm.save_memo(d, info(), mm.load_memo(d, H), "")
    assert path.exists()


@pytest.mark.parametrize("original,edited,expected", [
    ("", "<b>", "⟨b⟩"),
    ("a<br>b", "a<br>b!", "a<br>b!"),
    ("a<br>b", "a<br>b<i>", "a<br>b⟨i⟩"),
    ("a<br>b", "x<y a<br>b", "x⟨y a<br>b"),
    ("a<br>b", "ab", "ab"),
    ("a<br>b", "a<br>b", "a<br>b"),
    ("a <b>hi</b>", "c <i>yo</i>", "c ⟨i⟩yo⟨/i⟩"),
    ("<b>hi</b>", "<b>hi<b></b>", "<b>hi⟨b⟩</b>"),
    ("<b>hi</b>", "<b>hi<</b>", "<b>hi⟨</b>"),
    ("<color=red>x", "<color=blue>x", "<color=blue>x"),
    ("a<br>b<br>c", "z<br>b", "z<br>b"),
    ("<color=red>x</color>", "<color=red>xy>z</color>", "<color=red>xy⟩z</color>"),
])
def test_angle_brackets(original, edited, expected):
    assert mm.merge_edited_text(original, original, edited) == expected


def test_merge_keeps_what_editor_changes():
    # 入力欄は NBSP を空白、\r\n を \n にして返す
    assert mm.merge_edited_text("a\u00a0b\r\nc", "a b\nc", "a b\nc!") == "a\u00a0b\nc!"
    assert mm.merge_edited_text("a\r\nb", "a\nb", "a\nb") == "a\r\nb"


def test_file_name_characters(d):
    name = mm.build_file_name(info(song_name='a\\/:*?"<>|b\x01\n\tc', level_author="m<>", bsr_code="1/2"), d)
    assert name == f"{H}(a_________b___c - m__ [1_2]).json"


@pytest.mark.parametrize("song,author", [("あ" * 400, "m"), ("s", "m" * 400), ("😀" * 300, "𠮷" * 300), ("s" * 300, "m" * 300)])
def test_long_names(tmp_path, song, author):
    (tmp_path / "bs").mkdir()
    d = mm.memo_dir_for(str(tmp_path / "bs"))
    name = mm.build_file_name(info(song_name=song, level_author=author), d)
    assert len(str(d / name).encode("utf-16-le")) // 2 <= 259 and name.endswith(" [1a2b]).json")
    assert mm.save_memo(d, info(song_name=song, level_author=author), NONE, "x") == mm.RESULT_CREATED
    state = mm.load_memo(d, H)
    assert state.text == "x" and read(state.path)["songName"] == song


@pytest.mark.parametrize("bad", ["", None, "abc", "g" * 40, "0" * 39, "0" * 41, "../" * 13 + "a", H + "\n", "０" * 40])
def test_invalid_hash(d, bad):
    assert mm.normalize_hash(bad) is None
    assert not mm.load_memo(d, bad).editable
    with pytest.raises(mm.MemoBlocked):
        mm.save_memo(d, info(song_hash=bad), NONE, "x")
    assert files(d) == []


def test_lone_surrogate(d):
    mm.save_memo(d, info(song_name="a\ud800"), NONE, "x\udfff")
    state = mm.load_memo(d, H)
    assert state.text == "x\udfff"
    mm.save_memo(d, info(), state, "y\ud83d")
    assert mm.load_memo(d, H).text == "y\ud83d"


def test_scan_error_is_not_empty(d, monkeypatch):
    monkeypatch.setattr(os, "scandir", lambda p: (_ for _ in ()).throw(PermissionError("denied")))
    with pytest.raises(OSError):
        mm.scan_memo_dir(d)
    with pytest.raises(mm.MemoBlocked):
        mm.save_memo(d, info(), NONE, "x")


def test_long_text_is_fast():
    import time
    start = time.monotonic()
    mm.merge_edited_text("ab\n" * 7000, "ab\n" * 7000, "x" + "ab\n" * 3500 + "<z>" + "ab\n" * 3500 + "y")
    assert time.monotonic() - start < 2


@pytest.mark.parametrize("existing", [True, False])
def test_change_while_waiting_to_replace(d, monkeypatch, existing):
    if existing:
        put(d)
    opened = mm.load_memo(d, H)
    name = f"{H}(a - b).json" if existing else mm.build_file_name(info(), d)

    def fail(*args):
        raise PermissionError("in use")

    if existing:
        monkeypatch.setattr(os, "rename", fail)
    else:
        monkeypatch.setattr(mm, "_publish_file", fail)
    monkeypatch.setattr(mm.time, "sleep", lambda _s: put(d, memo="game", name=name))
    with pytest.raises(mm.MemoConflict) as c:
        mm.save_memo(d, info(), opened, "mine")
    assert c.value.kind == (mm.CONFLICT_UPDATED if existing else mm.CONFLICT_CREATED)
    assert files(d) == [name] and read(d / name)["memo"] == "game"


NS = 1_000_000_000
BASE = 1767323045 * NS  # 2026-01-02T03:04:05Z


@pytest.mark.parametrize("value,expected", [
    ("2026-01-02T03:04:05.1234567Z", BASE + 123456700),
    ("2026-01-02T03:04:05.123456Z", BASE + 123456000),
    ("2026-01-02T03:04:05.1234Z", BASE + 123400000),
    ("2026-01-02T03:04:05Z", BASE),
    ("2026-01-02T12:04:05+09:00", BASE),
    ("2026-01-01T22:04:05.5-05:00", BASE + 500000000),
    ("2026-01-02T03:04:05", BASE),
    ("1969-12-31T23:59:59.5Z", -NS // 2),
    ("0001-01-01T00:00:00", None), ("", None), ("yesterday", None), ("2026-13-01T00:00:00Z", None),
    ("2026-01-02T03:04:05+99:00", None), (None, None), (123, None), ({}, None), (True, None),
])
def test_parse_updated_at(value, expected):
    assert mm.parse_updated_at(value) == expected


def test_own_updated_at_is_readable():
    assert mm.parse_updated_at(mm._utc_now()) is not None


def test_sort_key_groups(d):
    path = put(d, "x", updatedAt="2026-01-02T03:04:05Z")

    def key():
        found = mm.scan_memo_dir(d)[H]
        return mm.sort_key(found, mm.load_files(found))

    assert key() == (mm.SORT_MEMO, BASE)
    put(d, "x", updatedAt="bad")
    mm.os.utime(path, ns=(5, 7 * NS))
    assert key() == (mm.SORT_MEMO, 7 * NS)
    put(d, " \n")
    assert key() == (mm.SORT_NONE, 0)
    path.write_text("{broken", encoding="utf-8")
    assert key() == (mm.SORT_PROBLEM, 0)
    put(d, "y", name=f"{H}(2).json")
    assert key() == (mm.SORT_PROBLEM, 0)
    assert mm.sort_key([], mm.MemoState(mm.STATUS_NONE)) == (mm.SORT_NONE, 0)


@pytest.mark.parametrize("text,query,hit", [
    ("<color=red>Hard</color> jump", "hard JUMP", True),
    ("<color=red>Hard</color>", "color", False), ("<color=red>Hard</color>", "red", False),
    ("ha<b>r</b>d", "hard", True), ("<#FF0000>x", "ff0000", False), ("a<br>b", "ab", False), ("a<br>b", "br", False),
    ("<size=120%>big</size>", "size", False), ("<3 love", "<3", True), ("a < b > c", "b", True),
    ("⟨tag⟩", "⟨TAG⟩", True), ("<From X>", "from", True), ("<bold>", "bold", True), ("<color=red", "red", True),
    ("a <b and c> d", "and", True), ("x <s 5> y", "5", True), ("1 <i 2\n and 3> z", "and", True),
    ("a<br />b", "br", False), ('<sprite name="cat">', "cat", False), ('<align="left">x', "left", False),
    ("日本語 メモ", "メモ　日本", True), ("one", "one two", False), ("ＡＢＣ", "ａｂｃ", True),
])
def test_search(text, query, hit):
    assert mm.matches_keywords((mm.searchable_text(text),), mm.search_keywords(query)) is hit


def test_search_needs_all_words_in_one_text():
    assert not mm.matches_keywords(("one", "two"), ["one", "two"])
    assert mm.matches_keywords(("one", "one two"), ["one", "two"])
    assert not mm.matches_keywords((), ["one"])
