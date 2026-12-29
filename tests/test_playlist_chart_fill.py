"""表示した譜面に限って旧 BeatSaver キャッシュを補う。"""
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace

import pytest
import requests
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest

from mybeatsaberstats import beatsaver_cache as bs, playlist_view as pv
from test_map_duration import _entry
from test_playlist_link_refresh import env  # noqa: F401


KEY = "A" * 40
OLD = {"hash": KEY, "beatsaver_key": "k", "beatsaver_duration": 123, "beatsaver_votes": 8,
       "beatsaver_curated": False, "beatsaver_description": "saved",
       "beatsaver_charts": {"Standard:Expert": {"njs": 14}}}


def _result(key):
    return {"hash": key, "beatsaver_charts": {"Standard:Expert": {"njs": 18, "nps": 5.62},
                                              "OneSaber:Hard": {"njs": 12, "nps": 3}}}


def test_concurrent_chart_lookup_and_restart(tmp_path, monkeypatch):
    monkeypatch.setattr(bs, "_CACHE_PATH", tmp_path / "cache.json")
    bs.upsert_beatsaver_meta_cache([OLD, {"hash": "OTHER", "extra": 1}])
    calls = []

    def fetch(_, batch):
        calls.append(batch)
        time.sleep(.03)
        return {KEY: _result(KEY)}

    monkeypatch.setattr(bs, "_fetch_beatsaver_maps_by_hashes", fetch)

    def update():
        bs.update_beatsaver_meta_cache([KEY.lower(), KEY], session=object(), chart_hashes=[KEY])

    with ThreadPoolExecutor(2) as pool:
        futures = [pool.submit(update) for _ in range(2)]
        for f in futures:
            f.result()
    monkeypatch.setattr(bs, "_parsed_cache", None)
    update()
    assert calls == [[KEY]]
    data = bs.load_beatsaver_meta_cache()
    assert data["OTHER"] == {"hash": "OTHER", "extra": 1}
    meta = data[KEY]
    assert all(meta[k] == v for k, v in OLD.items() if k != "beatsaver_charts")
    for mode, diff, expected in [("Standard", "Expert", (14, 5.62)), ("OneSaber", "Hard", (12, 3)),
                                 ("Standard", "Hard", (None, None))]:
        e = replace(_entry(), mode=mode, difficulty=diff)
        pv._apply_beatsaver_meta(e, meta)
        assert (e.njs, e.nps) == expected
        assert not pv._missing_chart_hashes([e], data)


@pytest.mark.parametrize("status", [404, 429, 503, None])
def test_unsuccessful_lookup(tmp_path, monkeypatch, status):
    monkeypatch.setattr(bs, "_CACHE_PATH", tmp_path / "cache.json")
    bs.upsert_beatsaver_meta_cache([OLD])
    calls = []

    class Session:
        def get(self, *_args, **_kw):
            calls.append(status)
            if not status:
                raise requests.Timeout()
            response = requests.Response()
            response.status_code = status
            return response

    for _ in range(3):
        monkeypatch.setattr(bs, "_parsed_cache", None)
        bs.update_beatsaver_meta_cache([KEY], session=Session(), chart_hashes=[KEY])
    assert calls == [status]
    data = bs.load_beatsaver_meta_cache()
    assert data[KEY].items() >= OLD.items()
    assert not pv._missing_chart_hashes([_entry()], data)
    assert data[KEY]["beatsaver_lookup_failed"] == (status != 404)
    monkeypatch.setattr(bs.time, "time", lambda: data[KEY]["beatsaver_retry_after"] + 1)
    assert KEY in pv._missing_chart_hashes([_entry()], data)


def test_visible_charts_only_and_batches(env, monkeypatch):
    cache, make, _ = env
    monkeypatch.setattr(bs, "_CACHE_PATH", cache / "bs.json")
    monkeypatch.setattr(pv, "update_beatsaver_meta_cache", bs.update_beatsaver_meta_cache)  # 通信の部分だけを下で差し替える
    monkeypatch.setattr(pv, "load_beatsaver_meta_cache", bs.load_beatsaver_meta_cache)
    bs.upsert_beatsaver_meta_cache([OLD])
    w = make()
    calls = []
    release = threading.Event()

    def fetch(_, batch):
        calls.append(batch)
        assert release.wait(4)
        return {k: _result(k) for k in batch}

    monkeypatch.setattr(bs, "_fetch_beatsaver_maps_by_hashes", fetch)
    e = _entry(123)
    rows = [replace(e, difficulty="Easy", njs=11, nps=2), e, replace(e),
            replace(e, song_hash="UNKNOWN", memo_chart_known=False),
            replace(e, song_hash="SAVED", njs=9, nps=2)]
    rows += [replace(e, song_hash=f"{i:040X}") for i in range(20)]
    w._snapshot_all_entries = w._all_entries = rows + [replace(e, song_hash="FILTERED")]
    w._filtered = rows
    w._refresh_table(rows)
    t = w._table
    for c in pv._METRIC_COLUMNS.values():
        t.showColumn(c)
    nps = pv._METRIC_COLUMNS["nps"]
    t.sortItems(nps, Qt.SortOrder.DescendingOrder)
    w._snapshot_columns_pending = True
    w._queue_missing_charts()
    assert not w._beatsaver_meta_inflight_hashes
    w._snapshot_columns_pending = False
    try:
        w._queue_missing_charts()
        w._queue_missing_charts()
        assert len(w._beatsaver_meta_inflight_hashes) == 20
        w.hide()
    finally:
        release.set()
    for _ in range(200):
        QTest.qWait(15)
        if not w._beatsaver_meta_inflight_hashes:
            break
    assert len(calls) == 1
    w.show()
    for _ in range(200):
        QTest.qWait(15)
        if len(calls) == 2 and not w._beatsaver_meta_inflight_hashes:
            break
    assert list(map(len, calls)) == [20, 1]
    assert set(sum(calls, [])) == {KEY} | {f"{i:040X}" for i in range(20)}
    assert t.isSortingEnabled() and t.horizontalHeader().sortIndicatorSection() == nps
    assert t.item(0, nps).text() == "5.6"
    assert (e.njs, e.nps) == (14, 5.62)
    for _ in range(10):
        w._queue_missing_charts()
        QTest.qWait(10)
    assert len(calls) == 2


def test_seed_and_blank_fields_survive_chart_fill(tmp_path, monkeypatch):
    monkeypatch.setattr(bs, "_CACHE_PATH", tmp_path / "bs.json")
    bs.upsert_beatsaver_meta_cache([{"hash": KEY, "beatsaver_cover_url": ""}])
    monkeypatch.setattr(bs, "_fetch_beatsaver_maps_by_hashes",
                        lambda *_: {KEY: dict(_result(KEY), beatsaver_cover_url="cover")})
    bs.update_beatsaver_meta_cache([KEY], session=object(), seed_map={KEY: "abc"}, chart_hashes=[KEY])
    monkeypatch.setattr(bs, "_parsed_cache", None)
    saved = bs.load_beatsaver_meta_cache()[KEY]
    assert saved["beatsaver_cover_url"] == "cover"
    assert saved["beatsaver_key"] == "abc"
    assert saved["beatsaver_page_url"].endswith("/abc")


@pytest.mark.parametrize("success", [True, False])
def test_old_mismatched_hash_is_never_relabelled(tmp_path, monkeypatch, success):
    monkeypatch.setattr(bs, "_CACHE_PATH", tmp_path / "bs.json")
    bs._save_beatsaver_meta_cache({KEY: dict(OLD, hash="B" * 40, beatsaver_charts_checked=True)})
    monkeypatch.setattr(bs, "_parsed_cache", None)
    monkeypatch.setattr(bs, "_fetch_beatsaver_maps_by_hashes",
                        lambda *_: {KEY: _result(KEY)} if success else None)
    bs.update_beatsaver_meta_cache([KEY], session=object(), chart_hashes=[KEY])
    monkeypatch.setattr(bs, "_parsed_cache", None)
    e = _entry()
    pv._apply_beatsaver_meta(e, bs.load_beatsaver_meta_cache()[KEY])
    assert e.njs == (18 if success else None)
