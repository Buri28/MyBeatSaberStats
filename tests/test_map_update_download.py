"""Maps の DL：BeatSaver で更新された譜面を見分けて上書きする。"""
from __future__ import annotations

import hashlib
import io
import json
import os
import shutil
import time
import zipfile

import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QPushButton

from mybeatsaberstats import playlist_view as pv
from mybeatsaberstats.playlist import installed_maps as im
from mybeatsaberstats.tooltips import apply_tooltip_language


# ── ハッシュの計算 ─────────────────────────────────────────────

def _v2_files(notes: str) -> dict[str, bytes]:
    info = {
        "_songName": "Song",
        "_difficultyBeatmapSets": [
            {"_beatmapCharacteristicName": "Standard", "_difficultyBeatmaps": [
                {"_difficulty": "Expert", "_beatmapFilename": "Expert.dat"},
                {"_difficulty": "ExpertPlus", "_beatmapFilename": "ExpertPlus.dat"},
            ]},
        ],
    }
    return {
        "Info.dat": json.dumps(info).encode("utf-8"),
        "Expert.dat": f'{{"_notes":"{notes}-e"}}'.encode(),
        "ExpertPlus.dat": f'{{"_notes":"{notes}-ep"}}'.encode(),
        "song.egg": b"audio",
    }


def _expected_v2(files: dict[str, bytes]) -> str:
    return hashlib.sha1(files["Info.dat"] + files["Expert.dat"] + files["ExpertPlus.dat"]).hexdigest().upper()


def _write(level_dir, files):
    level_dir.mkdir(parents=True, exist_ok=True)
    for name, data in files.items():
        (level_dir / name).write_bytes(data)


def test_v2_hash(tmp_path):
    files = _v2_files("a")
    _write(tmp_path / "x", files)
    assert im.compute_level_hash(tmp_path / "x") == _expected_v2(files)


def test_v4_hash_includes_audio_and_lightshow_in_order(tmp_path):
    info = {
        "version": "4.0.0",
        "audio": {"songFilename": "song.ogg", "audioDataFilename": "BPMInfo.dat"},
        "difficultyBeatmaps": [
            {"difficulty": "Expert", "beatmapDataFilename": "E.dat", "lightshowDataFilename": "L.dat"},
            {"difficulty": "ExpertPlus", "beatmapDataFilename": "EP.dat", "lightshowDataFilename": "L.dat"},
        ],
    }
    files = {"Info.dat": json.dumps(info).encode(), "BPMInfo.dat": b"bpm", "E.dat": b"e", "EP.dat": b"ep", "L.dat": b"l"}
    _write(tmp_path / "x", files)
    expected = hashlib.sha1(b"".join([files["Info.dat"], b"bpm", b"e", b"l", b"ep", b"l"])).hexdigest().upper()
    assert im.compute_level_hash(tmp_path / "x") == expected


def test_unreadable_folder_has_no_hash(tmp_path):
    (tmp_path / "x").mkdir()
    assert im.compute_level_hash(tmp_path / "x") is None
    (tmp_path / "x" / "Info.dat").write_text("{broken", encoding="utf-8")
    assert im.compute_level_hash(tmp_path / "x") is None


@pytest.mark.parametrize("hashes, latest, expected", [
    (["AAA"], "aaa", False),
    (["AAA"], "BBB", True),
    (["AAA", "BBB"], "BBB", False),  # どれかが最新なら最新
    ([None], "BBB", False),  # 読めないときは更新ありと決めつけない
    (["AAA", None], "BBB", False),
    (["AAA"], "", False),
    ([], "BBB", False),
])
def test_is_outdated(hashes, latest, expected):
    assert im.is_outdated(hashes, latest) is expected


def _songcore(bs, entries: dict[str, str]):
    path = bs / "UserData" / "SongCore" / "SongHashData.dat"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({
        f".\\Beat Saber_Data\\CustomLevels\\{name}": {"directoryHash": 1, "songHash": h}
        for name, h in entries.items()
    }), encoding="utf-8")
    return path


def test_cache_uses_songcore_only_for_folders_older_than_it(tmp_path):
    bs = tmp_path / "bs"
    levels = bs / "Beat Saber_Data" / "CustomLevels"
    old_files, new_files = _v2_files("old"), _v2_files("new")
    _write(levels / "abc (Song)", old_files)
    _write(levels / "def (Song)", new_files)
    path = _songcore(bs, {"abc (Song)": "FROMSONGCORE", "def (Song)": "STALE"})
    now = time.time()
    os.utime(levels / "abc (Song)", (now - 100, now - 100))
    os.utime(path, (now - 50, now - 50))
    os.utime(levels / "def (Song)", (now, now))  # ゲームの後に入れ替えた
    cache = im.InstalledHashCache()
    cache.load_songcore(bs)
    assert cache.hash_of(levels / "abc (Song)") == "FROMSONGCORE"
    assert cache.hash_of(levels / "def (Song)") == _expected_v2(new_files)


def test_songcore_ignores_other_folders(tmp_path):
    path = tmp_path / "UserData" / "SongCore" / "SongHashData.dat"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({
        ".\\Beat Saber_Data\\CustomLevels\\abc (A)": {"songHash": "aa"},
        ".\\Beat Saber_Data\\CustomWIPLevels\\abc (A)": {"songHash": "bb"},
        "D:\\x\\abc (A)": {"songHash": "cc"},
    }), encoding="utf-8")
    hashes, mtime = im.load_songcore_hashes(tmp_path)
    assert hashes == {"abc (a)": "AA"} and mtime > 0


# ── 画面：DL ボタンと上書き ─────────────────────────────────────

@pytest.fixture
def win(tmp_path, monkeypatch):
    app = QApplication.instance() or QApplication([])
    bs = tmp_path / "bs"
    (bs / "UserData" / "MapMemo").mkdir(parents=True)
    (bs / "Beat Saber_Data" / "CustomLevels").mkdir(parents=True)
    monkeypatch.setattr(pv, "load_beatsaber_dir", lambda: str(bs))
    monkeypatch.setattr(pv, "has_saved_playlist_window_state", lambda: False)
    monkeypatch.setattr(pv, "load_playlist_window_payload", lambda: {})
    monkeypatch.setattr(pv, "save_playlist_window_payload", lambda payload: None)
    monkeypatch.setattr(pv, "load_playlist_batch_configs", lambda: [])
    # 計算したハッシュの保存先を本物の cache から外す
    monkeypatch.setattr(pv, "_INSTALLED_HASH_STORE", tmp_path / "installed_level_hashes.json")
    for name in ("_queue_beatsaver_cache_entries", "_start_preview_load", "_update_preview_from_selection"):
        if hasattr(pv.PlaylistWindow, name):
            monkeypatch.setattr(pv.PlaylistWindow, name, lambda self, *a, **k: None)
    w = pv.PlaylistWindow()
    w.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
    w.levels = bs / "Beat Saber_Data" / "CustomLevels"
    w.show()
    QTest.qWait(50)
    yield w
    w.close()
    w.deleteLater()
    app.processEvents()


def _zip(files: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, data in files.items():
            zf.writestr(name, data)
    return buf.getvalue()


class _Resp:
    def __init__(self, content=b"", payload=None, status_code=200):
        self.content = content
        self._payload = payload
        self.status_code = status_code

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")

    def json(self):
        return self._payload


class _Session:
    """譜面 zip の取得と、BeatSaver の /maps/hash/（古い版の持ち主の確認）の代わり。

    owner：古い版のハッシュを問い合わせたときに返す key。None なら 404。
    """
    def __init__(self, content, owner="same"):
        self.content = content
        self.owner = owner
        self.urls = []

    def get(self, url, **kwargs):
        self.urls.append(url)
        if "/maps/hash/" in url:
            if self.owner is None:
                return _Resp(status_code=404)
            return _Resp(payload={"id": self.owner})
        return _Resp(self.content)


def _session_for(entry, content):
    return _Session(content, owner=entry.beatsaver_key)


def _entry(key: str, song_hash: str) -> pv.MapEntry:
    e = pv.MapEntry(
        song_name="Song", song_author="Artist", mapper="Mapper", song_hash=song_hash,
        difficulty="ExpertPlus", mode="Standard", stars=0.0, max_pp=0, player_pp=0, cleared=False, nf_clear=False,
        player_acc=0, player_rank=0, leaderboard_id="", source="beatsaver",
    )
    e.beatsaver_key = key
    e.beatsaver_download_url = f"https://example.invalid/{song_hash.lower()}.zip"
    return e


def _fill_maps(win, entries):
    win._source_tabs.setCurrentIndex(win._source_tab_maps_idx)
    win._all_entries = list(entries)
    win._filtered = list(entries)
    win._sync_active_table_state()
    win._refresh_table(win._filtered)
    win._hydrate_visible_row_widgets(win._table)
    QTest.qWait(50)


def _dl_button(table, row=0) -> QPushButton:
    return table.cellWidget(row, pv._COL_ONECLICK).findChild(QPushButton)


def _wait_hashes(win, timeout_ms=5000):
    """別スレッドでのハッシュ計算と、その後の行の描き直しが終わるまで待つ。"""
    waited = 0
    while waited < timeout_ms:
        QTest.qWait(50)
        waited += 50
        if win._hash_worker is None and not win._hash_worker_timer.isActive() and not win._installed_hash_cache._pending:
            QTest.qWait(50)
            if win._hash_worker is None and not win._installed_hash_cache._pending:
                return
    raise AssertionError("hash worker did not finish")


def _setup_outdated(win):
    old_files, new_files = _v2_files("old"), _v2_files("new")
    _write(win.levels / "abc (Song)", old_files)
    e = _entry("abc", _expected_v2(new_files))
    win._refresh_installed_levels_cache(force=True)
    return e, old_files, new_files


def test_outdated_map_can_be_downloaded(win):
    e, _, _ = _setup_outdated(win)
    assert win._is_beatsaver_entry_installed(e)
    assert win._is_beatsaver_entry_outdated(e, compute=True)
    assert win._can_download_beatsaver_entry(e, compute=True)
    _fill_maps(win, [e])
    _wait_hashes(win)
    button = _dl_button(win._table)
    assert button.isEnabled()
    assert button.toolTip().startswith("Update available (Enter)")
    assert win._table.item(0, pv._COL_ONECLICK).toolTip() == "Update available"
    try:
        apply_tooltip_language("ja")
        assert button.toolTip().startswith("更新あり (Enter)")
        assert win._table.item(0, pv._COL_ONECLICK).toolTip() == "更新あり"
    finally:
        apply_tooltip_language("en")


def test_sort_order_between_states(win):
    e, _, _ = _setup_outdated(win)
    latest = _v2_files("latest")
    _write(win.levels / "def (Song)", latest)
    up_to_date = _entry("def", _expected_v2(latest))
    missing = _entry("fff", "F" * 40)
    win._refresh_installed_levels_cache(force=True)
    # 計算前は「更新あり」と決めつけない（ダウンロード済み扱い）
    assert win._oneclick_sort_item(e)._v == 1.0
    _wait_hashes(win)
    assert [win._oneclick_sort_item(x)._v for x in (missing, e, up_to_date)] == [0.0, 0.5, 1.0]


def test_up_to_date_map_is_not_downloadable(win):
    files = _v2_files("same")
    _write(win.levels / "abc (Song)", files)
    e = _entry("abc", _expected_v2(files))
    win._refresh_installed_levels_cache(force=True)
    assert not win._is_beatsaver_entry_outdated(e, compute=True)
    assert not win._can_download_beatsaver_entry(e, compute=True)
    _fill_maps(win, [e])
    _wait_hashes(win)
    button = _dl_button(win._table)
    assert not button.isEnabled()
    assert button.toolTip() == "Already installed in Beat Saber"


def test_overwrite_replaces_old_folder(win, monkeypatch):
    e, _, new_files = _setup_outdated(win)
    # 古い版のフォルダ名が今の名前と違っても、古い版は消える
    (win.levels / "abc (Song)").rename(win.levels / "abc (Old Title - Mapper)")
    win._refresh_installed_levels_cache(force=True)
    assert win._is_beatsaver_entry_outdated(e, compute=True)
    session = _session_for(e, _zip(new_files))
    monkeypatch.setattr(pv, "_get_shared_session", lambda: session)
    _fill_maps(win, [e])
    _wait_hashes(win)
    assert win._download_beatsaver_entry(e, show_dialogs=False)
    names = sorted(p.name for p in win.levels.iterdir())
    assert names == ["abc (Song)"]
    assert im.compute_level_hash(win.levels / "abc (Song)") == e.song_hash
    assert not win._is_beatsaver_entry_outdated(e, compute=True)
    assert not _dl_button(win._table).isEnabled()
    # 一覧を読み直しても（SongCore の古い記録があっても）最新のまま
    _songcore(win.levels.parent.parent, {"abc (Song)": "OLDHASH"})
    old = time.time() - 1000
    os.utime(win.levels.parent.parent / "UserData" / "SongCore" / "SongHashData.dat", (old, old))
    win._installed_hash_cache = im.InstalledHashCache(win._installed_hash_cache._store_path)
    win._refresh_installed_levels_cache(force=True)
    assert not win._is_beatsaver_entry_outdated(e, compute=True)


def test_overwrite_same_folder_name(win, monkeypatch):
    e, _, new_files = _setup_outdated(win)
    monkeypatch.setattr(pv, "_get_shared_session", lambda: _session_for(e, _zip(new_files)))
    assert win._download_beatsaver_entry(e, show_dialogs=False)
    assert sorted(p.name for p in win.levels.iterdir()) == ["abc (Song)"]
    assert (win.levels / "abc (Song)" / "Expert.dat").read_bytes() == new_files["Expert.dat"]


def test_overwrite_failure_keeps_old_version(win, monkeypatch):
    e, old_files, new_files = _setup_outdated(win)
    monkeypatch.setattr(pv, "_get_shared_session", lambda: _session_for(e, _zip(new_files)))
    real_rename = pv.Path.rename

    def failing_rename(self, target):
        if self.name == "abc (Song)":
            raise PermissionError("in use")
        return real_rename(self, target)

    monkeypatch.setattr(pv.Path, "rename", failing_rename)
    assert not win._download_beatsaver_entry(e, show_dialogs=False)
    assert sorted(p.name for p in win.levels.iterdir()) == ["abc (Song)"]
    assert (win.levels / "abc (Song)" / "Expert.dat").read_bytes() == old_files["Expert.dat"]
    assert win._is_beatsaver_entry_outdated(e, compute=True)


def test_overwrite_failure_after_moving_restores_old(win, monkeypatch):
    e, old_files, new_files = _setup_outdated(win)
    monkeypatch.setattr(pv, "_get_shared_session", lambda: _session_for(e, _zip(new_files)))
    real_rename = pv.Path.rename

    def failing_rename(self, target):
        if self.name.startswith("~mbss_update_"):
            raise PermissionError("in use")
        return real_rename(self, target)

    monkeypatch.setattr(pv.Path, "rename", failing_rename)
    assert not win._download_beatsaver_entry(e, show_dialogs=False)
    assert sorted(p.name for p in win.levels.iterdir()) == ["abc (Song)"]
    assert (win.levels / "abc (Song)" / "Expert.dat").read_bytes() == old_files["Expert.dat"]


def test_selected_download_includes_outdated(win, monkeypatch):
    e, _, new_files = _setup_outdated(win)
    monkeypatch.setattr(pv, "_get_shared_session", lambda: _session_for(e, _zip(new_files)))
    _fill_maps(win, [e])
    _wait_hashes(win)
    win._table.selectRow(0)
    win._download_selected_entries(show_dialogs=False)
    assert im.compute_level_hash(win.levels / "abc (Song)") == e.song_hash


def test_new_download_still_works(win, monkeypatch):
    new_files = _v2_files("new")
    e = _entry("abc", _expected_v2(new_files))
    monkeypatch.setattr(pv, "_get_shared_session", lambda: _session_for(e, _zip(new_files)))
    win._refresh_installed_levels_cache(force=True)
    assert not win._is_beatsaver_entry_installed(e)
    assert win._download_beatsaver_entry(e, show_dialogs=False)
    assert sorted(p.name for p in win.levels.iterdir()) == ["abc (Song)"]
    assert win._is_beatsaver_entry_installed(e) and not win._is_beatsaver_entry_outdated(e, compute=True)


def test_update_icon_differs_from_download_icon():
    app = QApplication.instance() or QApplication([])
    icon = pv._update_download_icon()
    image = icon.pixmap(64, 64).toImage()
    center = image.pixelColor(10, 32)
    assert center.red() > center.green() > center.blue()  # 橙（通常の DL は緑）
    assert app is not None


def test_buttons_stay_on_their_rows_when_sorted_by_dl(win, monkeypatch):
    """DL 列で並べ替えた一覧で1つを上書きしても、他の譜面のボタンが入れ替わらない。"""
    a_old, a_new = _v2_files("a-old"), _v2_files("a-new")
    b_old, b_new = _v2_files("b-old"), _v2_files("b-new")
    _write(win.levels / "aaa (Song)", a_old)
    _write(win.levels / "bbb (Song)", b_old)
    latest = _v2_files("c")
    _write(win.levels / "ccc (Song)", latest)
    a, b = _entry("aaa", _expected_v2(a_new)), _entry("bbb", _expected_v2(b_new))
    c = _entry("ccc", _expected_v2(latest))
    win._refresh_installed_levels_cache(force=True)
    _fill_maps(win, [a, b, c])
    _wait_hashes(win)
    table = win._table
    table.sortItems(pv._COL_ONECLICK, Qt.SortOrder.AscendingOrder)
    win._hydrate_visible_row_widgets(table)
    monkeypatch.setattr(pv, "_get_shared_session", lambda: _session_for(a, _zip(a_new)))
    assert win._download_beatsaver_entry(a, show_dialogs=False)
    _wait_hashes(win)
    win._hydrate_visible_row_widgets(table)
    for row in range(table.rowCount()):
        e = table.item(row, pv._COL_SONG).data(Qt.ItemDataRole.UserRole)
        assert _dl_button(table, row).isEnabled() == (e is b), (row, e.beatsaver_key)
    keys = [table.item(r, pv._COL_SONG).data(Qt.ItemDataRole.UserRole).beatsaver_key for r in range(table.rowCount())]
    assert keys[0] == "bbb"  # 更新あり（0.5）が先、ダウンロード済み（1.0）が後


def test_display_does_not_hash_on_ui_thread(win, monkeypatch):
    """一覧を作るときは画面のスレッドでハッシュを計算せず、別スレッドの計算の後に「更新あり」になる。"""
    e, _, _ = _setup_outdated(win)
    import threading
    calls = []
    real = im.compute_level_hash

    def spy(level_dir):
        calls.append(threading.current_thread() is threading.main_thread())
        return real(level_dir)

    monkeypatch.setattr(im, "compute_level_hash", spy)
    _fill_maps(win, [e])
    _wait_hashes(win)
    win._hydrate_visible_row_widgets(win._table)
    assert calls and not any(calls)  # 計算はすべて別スレッド
    button = _dl_button(win._table)
    assert button.isEnabled() and button.toolTip().startswith("Update available")
    assert win._table.item(0, pv._COL_ONECLICK).toolTip() == "Update available"


def test_computed_hashes_are_saved_and_reused(win, tmp_path):
    e, _, _ = _setup_outdated(win)
    _fill_maps(win, [e])
    _wait_hashes(win)
    store = tmp_path / "installed_level_hashes.json"
    saved = json.loads(store.read_text(encoding="utf-8"))
    assert any(k.endswith("abc (song)") for k in saved)
    cache = im.InstalledHashCache(store)
    cache.load_songcore(win.levels.parent.parent)
    assert cache.hash_of(win.levels / "abc (Song)", compute=False) == _expected_v2(_v2_files("old"))
    assert not cache.take_pending()


def test_folder_of_another_map_is_not_overwritten(win, monkeypatch):
    """フォルダ名の先頭が key に見えるだけの別の譜面は、上書きで消さない。"""
    other = _v2_files("other")
    _write(win.levels / "bad (Michael Jackson)", other)
    latest = _v2_files("bad-latest")
    e = _entry("bad", _expected_v2(latest))
    win._refresh_installed_levels_cache(force=True)
    assert win._is_beatsaver_entry_outdated(e, compute=True)
    for owner in (None, "zzz"):  # BeatSaver に無い・別の key の版
        monkeypatch.setattr(pv, "_get_shared_session", lambda owner=owner: _Session(_zip(latest), owner=owner))
        assert not win._download_beatsaver_entry(e, show_dialogs=False)
        assert sorted(p.name for p in win.levels.iterdir()) == ["bad (Michael Jackson)"]
        assert (win.levels / "bad (Michael Jackson)" / "Expert.dat").read_bytes() == other["Expert.dat"]


def test_overwrite_with_two_old_folders(win, monkeypatch):
    old1, old2, new = _v2_files("o1"), _v2_files("o2"), _v2_files("n")
    _write(win.levels / "abc (Song)", old1)
    _write(win.levels / "abc (Song - Old Mapper)", old2)
    e = _entry("abc", _expected_v2(new))
    win._refresh_installed_levels_cache(force=True)
    assert win._is_beatsaver_entry_outdated(e, compute=True)
    monkeypatch.setattr(pv, "_get_shared_session", lambda: _session_for(e, _zip(new)))
    assert win._download_beatsaver_entry(e, show_dialogs=False)
    assert sorted(p.name for p in win.levels.iterdir()) == ["abc (Song)"]
    assert im.compute_level_hash(win.levels / "abc (Song)") == e.song_hash
    # 読み直しても・削除しても記録が合う
    win._refresh_installed_levels_cache(force=True)
    assert not win._is_beatsaver_entry_outdated(e, compute=True)
    assert win._delete_beatsaver_entry(e)
    assert list(win.levels.iterdir()) == []
    assert not win._is_beatsaver_entry_installed(e)


def test_delete_is_ignored_while_downloading(win):
    files = _v2_files("x")
    _write(win.levels / "abc (Song)", files)
    e = _entry("abc", _expected_v2(files))
    win._refresh_installed_levels_cache(force=True)
    win._io_depth = 1
    try:
        assert not win._delete_beatsaver_entry(e)
        win._delete_selected_entries()
    finally:
        win._io_depth = 0
    assert (win.levels / "abc (Song)").is_dir()
