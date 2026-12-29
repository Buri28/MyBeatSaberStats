"""Length 列の曲長を、BeatLeader の ranked 一覧以外からも補うことを確認する。"""
from mybeatsaberstats import beatsaver_cache as bsc
from mybeatsaberstats import playlist_view as pv


def _entry(duration=0):
    return pv.MapEntry(
        song_name="s", song_author="", mapper="", song_hash="A" * 40, difficulty="Expert", mode="Standard",
        stars=0.0, max_pp=0.0, player_pp=0.0, cleared=False, nf_clear=False, player_acc=0.0,
        player_rank=0, leaderboard_id="1", source="scoresaber", duration_seconds=duration,
    )


def test_payload_duration_is_cached_and_applied():
    meta = bsc._meta_from_map_payload({"id": "1", "versions": [{"hash": "a" * 40}], "metadata": {"duration": 144}})
    entry = _entry()
    pv._apply_beatsaver_meta(entry, meta)
    assert entry.duration_seconds == 144
    ranked = _entry(100)
    pv._apply_beatsaver_meta(ranked, meta)
    assert ranked.duration_seconds == 100


def test_old_cache_without_duration_is_refetched(monkeypatch, tmp_path):
    monkeypatch.setattr(bsc, "_CACHE_PATH", tmp_path / "meta.json")
    old = {"hash": "A" * 40, "beatsaver_key": "1", "beatsaver_curated": False, "beatsaver_votes": 1}
    bsc.upsert_beatsaver_meta_cache([old])
    monkeypatch.setattr(pv, "load_beatsaver_meta_cache", bsc.load_beatsaver_meta_cache)
    entry = _entry()
    entry.beatsaver_key = "1"
    assert pv._collect_beatsaver_cache_targets([entry])[0] == ["A" * 40]
    ranked = _entry(100)
    ranked.beatsaver_key = "1"
    assert pv._collect_beatsaver_cache_targets([ranked])[0] == []

    calls = []

    def fetch(_session, hashes):
        calls.append(list(hashes))
        return {hashes[0]: dict(old, beatsaver_duration=90)}

    monkeypatch.setattr(bsc, "_fetch_beatsaver_maps_by_hashes", fetch)
    bsc.update_beatsaver_meta_cache(["A" * 40], session=object())
    bsc.update_beatsaver_meta_cache(["A" * 40], session=object())
    assert len(calls) == 1
    assert pv._collect_beatsaver_cache_targets([entry])[0] == []


def test_accsaber_uses_its_own_duration_for_maps_unranked_on_beatleader(monkeypatch, tmp_path):
    from mybeatsaberstats import accsaber_reloaded as rl

    category = next(v for k, v in rl.CATEGORY_IDS.items() if k != "overall")
    song = {"songHash": "B" * 40, "songName": "n", "difficulties": [{
        "categoryId": category, "difficulty": "EXPERT", "characteristic": "Standard",
        "status": "RANKED", "metadata": {"duration": 163},
    }]}
    monkeypatch.setattr(pv, "_CACHE_DIR", tmp_path)
    monkeypatch.setattr(pv, "load_bl_maps", lambda *a, **k: [])
    monkeypatch.setattr(rl, "load_all_maps_from_cache", lambda: [song])
    monkeypatch.setattr(pv, "load_beatsaver_meta_cache", lambda: {})
    entries = pv.load_accsaber_reloaded_maps(None, "all", check_new_batches=False)
    assert [e.duration_seconds for e in entries] == [163]


def test_hash_without_result_is_not_requeued_until_reload(monkeypatch):
    from types import SimpleNamespace

    monkeypatch.setattr(pv, "load_beatsaver_meta_cache", lambda: {})
    started = []
    window = SimpleNamespace(
        _beatsaver_meta_pending_hashes=[], _beatsaver_meta_pending_set=set(), _beatsaver_meta_pending_seed_map={},
        _beatsaver_meta_inflight_hashes=set(), _beatsaver_meta_total_hashes=set(),
        _beatsaver_meta_completed_hashes=set(), _update_beatsaver_cache_status=lambda: None,
        _start_next_beatsaver_meta_batch=lambda: started.append(True),
    )
    pv.PlaylistWindow._queue_beatsaver_cache_entries(window, [_entry()])
    assert window._beatsaver_meta_pending_hashes == ["A" * 40]
    window._beatsaver_meta_pending_hashes.clear()
    window._beatsaver_meta_pending_set.clear()
    window._beatsaver_meta_completed_hashes.add("A" * 40)
    pv.PlaylistWindow._queue_beatsaver_cache_entries(window, [_entry()], prioritize=True)
    assert window._beatsaver_meta_pending_hashes == []
