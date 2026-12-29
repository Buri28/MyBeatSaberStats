"""リウェイトの履歴（ss_reweight_history）のテスト。wiki は保存済みの HTML とモックだけを使い、通信しない。"""
import json
from datetime import timedelta

import pytest

from mybeatsaberstats import ss_reweight_history as rh, ss_reweights as sr
from test_ss_reweights import (
    INDEX_HTML, NOV_HTML, NOV_URL, NOW, OCT_HTML, OCT_URL, FakeSession, _all_reflected_maps, _lb, _read, _setup,
)

INDEX = sr.parse_index(INDEX_HTML)


def _song(stars):
    return {**_lb(1, "Song", "M", 5, stars), "rankedDate": "2020-01-01T00:00:00Z"}


def _small_index(*months):
    return "".join(f'<a href="/ranking/reweights/{m}">x</a>' for m in months)


def _html(title, *rows):
    cells = "".join(f"<tr><td>{n}</td><td>{d}</td><td>{m}</td><td>⭐ {o} → ⭐ {w}</td></tr>" for n, d, m, o, w in rows)
    return (f"<h1>{title}</h1><table><tr><th>Map Name</th><th>Difficulty</th><th>Mapper(s)</th>"
            f"<th>Star Rating Change</th></tr>{cells}</table>")


def _url(slug):
    return f"{sr.WIKI_BASE_URL}/ranking/reweights/{slug}.html"


def _session(pages, index=None, **kw):
    """pages: {slug: HTML}。"""
    return FakeSession(pages={sr.REWEIGHTS_INDEX_URL: index or _small_index(*pages),
                              **{_url(slug): text for slug, text in pages.items()}}, **kw)


def _urls(session):
    return [url for url, _ in session.calls]


def _run(session, cache, now=NOW, progress=None):
    """Snapshot と同じ順（★の更新 → 履歴）。"""
    history = rh.ReweightHistory(cache, now)
    applied = sr.apply_scoresaber_reweights(session, cache, now=now, history=history)
    return applied, rh.update_reweight_history(session, history, progress)


AUG = "2022/August-2022"
GLOBAL = "2023/Global-May-2023"
DEC = "2026/December-2026"
PAGES = {
    AUG: _html("Monthly Reweight - 11 August 2022", ("Song", "Hard", "M", "11.48", "12.78")),
    GLOBAL: _html("Global Reweight - 21 May 2023", ("Song", "Hard", "M", "12.60", "13.00"), ("Song", "Easy", "M", "1", "2.5")),
    "2026/October-2026": _html("Monthly Reweight - 11 October 2026", ("Song", "Hard", "M", "13.00", "13.10")),
}


def test_first_run_reads_every_page_once_and_keeps_star_update(tmp_path):
    """初回は全ページ（全件取得より前・全体リウェイトも）を 1 回ずつ読み、★の更新の結果は履歴なしのときと同じ。"""
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    maps = _all_reflected_maps()
    maps[0]["stars"] = 1.0  # どちらとも合わない行 → 印
    pages = {p["url"]: NOV_HTML for p in INDEX}
    pages.update({sr.REWEIGHTS_INDEX_URL: INDEX_HTML, OCT_URL: OCT_HTML, NOV_URL: NOV_HTML})
    plain_cache = _setup(tmp_path / "a", maps)
    plain = sr.apply_scoresaber_reweights(FakeSession(pages=pages), plain_cache, now=NOW)

    cache = _setup(tmp_path / "b", maps)
    session = FakeSession(pages=pages)
    applied, summary = _run(session, cache)
    assert applied == plain
    for name in (sr.STATE_FILE_NAME, "scoresaber_ranked_maps.json"):
        assert (cache / name).read_text("utf-8") == (plain_cache / name).read_text("utf-8")
    assert _read(cache, "ranked_full_traversal.json").keys() == _read(plain_cache, "ranked_full_traversal.json").keys()
    # 一覧も各ページも 1 回だけ（★の更新が読んだ 10・11 月の分は使い回す）。譜面ごとの API は呼ばない
    assert sorted(_urls(session)) == sorted([sr.REWEIGHTS_INDEX_URL, *(p["url"] for p in INDEX)])
    assert len(_read(cache, rh.HISTORY_FILE_NAME)["pages"]) == len(INDEX)
    assert summary["fetched"] == len(INDEX) - 2
    assert summary["rows"] == summary["matched"] + summary["none"] + summary["multiple"]


@pytest.mark.parametrize("complete", [None, "2026-11-30T00:00:00Z"])
def test_history_is_read_even_when_star_update_returns_early(tmp_path, complete):
    """全件取得を終えていない・全件取得より後のページが無いときも、過去分を読む。"""
    cache = _setup(tmp_path, [_song(13.1)], complete=complete)
    session = _session(PAGES)
    _run(session, cache)
    assert sorted(_urls(session)) == sorted([sr.REWEIGHTS_INDEX_URL, *map(_url, PAGES)])
    events = rh.chart_history(cache, "h1", "Standard")["Hard"]
    assert events == [["2022-08-11", 11.48, 12.78], ["2023-05-21", 12.6, 13.0], ["2026-10-11", 13.0, 13.1]]


def test_saved_fields(tmp_path):
    cache = _setup(tmp_path, [])
    _run(_session(PAGES), cache)
    page = _read(cache, rh.HISTORY_FILE_NAME)["pages"][AUG]
    assert (page["date"], page["rows"]) == ("2022-08-11", [["Song", "Hard", "M", 11.48, 12.78]])


def test_failure_keeps_pages_and_resumes(tmp_path):
    cache = _setup(tmp_path, [_song(13.1)], complete="2026-12-30T00:00:00Z")
    broken = _session({**PAGES, GLOBAL: RuntimeError("timeout")})
    _, summary = _run(broken, cache)
    assert summary["status"] == "page_failed"
    assert set(_read(cache, rh.HISTORY_FILE_NAME)["pages"]) == {AUG}
    assert rh.chart_history(cache, "H1", "Standard")["Hard"] == [["2022-08-11", 11.48, 12.78]]
    # 同じ日のうちでも、一覧を読み直さずに残りだけを読む。失敗したページは最後に回す
    again = _session(PAGES)
    _, summary = _run(again, cache, NOW + timedelta(hours=1))
    assert _urls(again) == [_url("2026/October-2026"), _url(GLOBAL)]
    assert summary["status"] == "done" and not _read(cache, rh.HISTORY_FILE_NAME)["failed"]
    last = _session(PAGES)
    _run(last, cache, NOW + timedelta(hours=2))
    assert last.calls == []


def test_repeatedly_broken_page_does_not_block_others(tmp_path):
    cache = _setup(tmp_path, [])
    for hours, expected in ((0, {AUG}), (1, {AUG, "2026/October-2026"})):
        _run(_session({**PAGES, GLOBAL: "<h1>changed</h1>"}), cache, NOW + timedelta(hours=hours))
        assert set(_read(cache, rh.HISTORY_FILE_NAME)["pages"]) == expected
    third = _session(PAGES)
    _run(third, cache, NOW + timedelta(hours=2))
    assert third.calls == []  # 2 回続けて失敗したページは 1 日空ける


def test_cancel_keeps_pages_and_resumes(tmp_path):
    cache = _setup(tmp_path, [])
    seen = []

    def _cancel(page, total):
        seen.append((page, total))
        if page == 2:
            raise RuntimeError("SNAPSHOT_CANCELLED")

    with pytest.raises(RuntimeError, match="SNAPSHOT_CANCELLED"):
        _run(_session(PAGES), cache, progress=_cancel)
    assert seen == [(1, 3), (2, 3)]
    again = _session(PAGES)
    _run(again, cache, NOW + timedelta(minutes=5))
    assert _urls(again) == [_url(GLOBAL), _url("2026/October-2026")]


@pytest.mark.parametrize("history_only", [False, True])
def test_first_history_ignores_recent_legacy_check(tmp_path, history_only):
    # 旧バージョンの★更新から 1 時間後でも、履歴は初回のスナップショットで取得する。
    checked = sr._iso(NOW - timedelta(hours=1))
    # 翌月の新しい★も反映済みとし、譜面別の再取得が不要な状態で一覧の通信回数を確認する。
    cache = _setup(tmp_path, [_song(14.0)], state={"index_checked_at": checked})
    session = _session(PAGES)
    if history_only:  # PPv3 のみ
        rh.update_reweight_history(session, rh.ReweightHistory(cache, NOW))
    else:
        applied, _ = _run(session, cache)
        assert applied["status"] == "checked_recently"
    assert sorted(_urls(session)) == sorted([sr.REWEIGHTS_INDEX_URL, *map(_url, PAGES)])
    assert rh.chart_history(cache, "H1", "Standard")["Hard"][-1][1:] == [13.0, 13.1]
    assert _read(cache, sr.STATE_FILE_NAME) == {"index_checked_at": checked}
    # ★の更新の期限を迎えても、直近の履歴の一覧を再利用する。
    _run(session, cache, NOW + timedelta(hours=23))
    assert _urls(session).count(sr.REWEIGHTS_INDEX_URL) == 1
    _run(session, cache, NOW + timedelta(hours=40))
    assert _urls(session).count(sr.REWEIGHTS_INDEX_URL) == 1
    # 翌日に新しい月が増えたら、一覧と新しいページだけを読む
    later = _session({**PAGES, DEC: _html("Monthly Reweight - 13 December 2026", ("Song", "Hard", "M", "13.10", "14"))})
    _run(later, cache, NOW + timedelta(hours=48))
    assert _urls(later) == [sr.REWEIGHTS_INDEX_URL, _url(DEC)]


def test_initial_history_failure_with_recent_legacy_check(tmp_path):
    cache = _setup(tmp_path, [], state={"index_checked_at": sr._iso(NOW - timedelta(hours=1))})
    session = _session(PAGES, index="<html></html>")
    assert _run(session, cache)[1]["status"] == "index_failed"
    _run(session, cache, NOW + timedelta(hours=23))
    assert _urls(session) == [sr.REWEIGHTS_INDEX_URL]
    retry = _session(PAGES)
    _run(retry, cache, NOW + timedelta(hours=24))
    assert _urls(retry).count(sr.REWEIGHTS_INDEX_URL) == 1


def test_index_failure_counts_for_both(tmp_path):
    """全件取得前に履歴が一覧を読めなかったとき、同じ日に★の更新も読み直さない。"""
    cache = _setup(tmp_path, [], complete=None)
    _run(_session(PAGES, index="<html></html>"), cache)
    (cache / "ranked_full_traversal.json").write_text(json.dumps({"scoresaber_complete": sr._iso(NOW)}), "utf-8")
    session = _session(PAGES)
    applied, _ = _run(session, cache, NOW + timedelta(hours=1))
    assert applied["status"] == "checked_recently" and session.calls == []
    applied, _ = _run(session, cache, NOW + timedelta(hours=25))
    assert _urls(session).count(sr.REWEIGHTS_INDEX_URL) == 1


def test_pending_page_is_reread_next_day(tmp_path):
    """SS 未反映で持ち越したページは、従来どおり翌日に wiki から読み直す。"""
    from test_ss_reweights import _Resp
    cache = _setup(tmp_path, [_song(13.0)], complete="2026-10-01T00:00:00Z")
    slug = "2026/October-2026"
    pages = {slug: PAGES[slug]}
    old = {("H1", 5): _Resp(200, payload={"id": 1, "stars": 13.0})}
    session = _session(pages, infos=old)
    applied, _ = _run(session, cache)
    assert applied["status"] == "pending" and _urls(session).count(_url(slug)) == 1
    new = {("H1", 5): _Resp(200, payload={"id": 1, "stars": 13.1, "maxPP": 1})}
    session = _session(pages, infos=new)
    applied, _ = _run(session, cache, NOW + timedelta(hours=25))
    assert applied["pages"][0]["refetched"] == 1 and _urls(session).count(_url(slug)) == 1


def test_history_failures_do_not_raise(tmp_path, monkeypatch):
    cache = _setup(tmp_path, [_song(13.0)])
    monkeypatch.setattr(sr, "atomic_write_text", lambda *a, **k: (_ for _ in ()).throw(OSError("disk full")))
    history = rh.ReweightHistory(cache, NOW)
    assert rh.update_reweight_history(_session(PAGES), history)["fetched"] == 0
    (cache / rh.HISTORY_FILE_NAME).write_text("{broken", "utf-8")
    assert rh.chart_history(cache, "H1", "Standard") == {}
    monkeypatch.undo()
    _run(_session(PAGES), cache)
    assert rh.chart_history(cache, "H1", "Standard")


def test_match_excludes_none_multiple_and_other_versions():
    row = ["Song", "Hard", "M", 1.0, 2.0]
    pages = {"p": {"date": "2025-12-13", "rows": [row, ["Twice", "Hard", "M", 1.0, 2.0], ["Gone", "Hard", "M", 1.0, 2.0],
                                                  ["Later", "Hard", "M", 1.0, 2.0], ["Sub Title", "Expert+", "B & A", 3.0, 4.0],
                                                  ["Song", "Hard", "M", None, None]]}}
    lbs = [_lb(1, "Song", "M", 5, 2.0), _lb(2, "Song", "Other", 5, 2.0), _lb(3, "Twice", "M", 5, 2.0),
           _lb(4, "Twice", "M", 5, 2.0), _lb(5, "Later", "M", 5, 2.0), _lb(6, "Sub", "A, B", 9, 4.0, sub="Title")]
    for lb in lbs:
        lb["rankedDate"] = "2020-01-01T00:00:00Z"
    lbs[4]["rankedDate"] = "2026-01-01T00:00:00Z"  # リウェイトより後にランクになった別バージョン
    charts, counts = rh.match_rows(pages, {str(lb["id"]): lb for lb in lbs})
    assert charts == {"H1": {"Standard": {"Hard": [["2025-12-13", 1.0, 2.0]]}},
                      "H6": {"Standard": {"Expert+": [["2025-12-13", 3.0, 4.0]]}}}
    assert counts == {"rows": 6, "matched": 2, "none": 3, "multiple": 1}


def test_lookup_by_hash_and_mode(tmp_path):
    charts = {"AB": {"Standard": {"Expert+": [["d", 1, 2]], "Easy": [["d", 1, 2]]}, "OneSaber": {"Hard": [["d", 3, 4]]}}}
    (tmp_path / rh.HISTORY_FILE_NAME).write_text(json.dumps({"charts": charts}), "utf-8")
    assert list(rh.chart_history(tmp_path, "ab", "Standard")) == ["Easy", "Expert+"]
    assert list(rh.chart_history(tmp_path, "AB", "OneSaber")) == ["Hard"]
    assert rh.chart_history(tmp_path, "AB", "90Degree") == {} == rh.chart_history(tmp_path, "CD", "Standard")
    assert rh.chart_history(tmp_path / "none", "AB", "Standard") == {}


def test_star_chain():
    assert rh.star_chain([["a", 11.48, 12.78], ["b", 12.78, 13]]) == ["11.48", "12.78", "13.00"]
    assert rh.star_chain([["a", 11.48, 12.78], ["b", 12.6, 13]]) == ["11.48", "12.78", "12.60", "13.00"]


def test_collector_updates_history_after_ranked_list_failure(tmp_path, monkeypatch):
    """ランク譜面一覧の取得に失敗しても履歴を更新し、キャンセルは止める。"""
    from unittest import mock
    from mybeatsaberstats.collector import collector as col
    monkeypatch.setattr(col, "CACHE_DIR", tmp_path)
    monkeypatch.setattr(col, "import_ranked_seed", lambda *a, **kw: None)
    monkeypatch.setattr(col, "apply_scoresaber_reweights", lambda *a, **k: None)
    monkeypatch.setattr(col, "_get_scoresaber_leaderboards_ranked", mock.Mock(side_effect=OSError("down")))
    messages = []

    def _update(session, history, progress):
        progress(3, 49)
        raise RuntimeError("SNAPSHOT_CANCELLED")

    monkeypatch.setattr(col, "update_reweight_history", _update)
    options = col.SnapshotOptions(fetch_bl_ranked_maps=False, ss_mode="ppv2")
    with pytest.raises(RuntimeError, match="SNAPSHOT_CANCELLED"):
        col._create_snapshot_for_steam_id("1", session=mock.Mock(), options=options,
                                          progress=lambda text, frac: messages.append(text))
    from mybeatsaberstats.snapshot_progress_text import translate_progress
    assert translate_progress(messages[-1], "ja") == "ScoreSaber のリウェイトの履歴を更新中...（3/49）"


def test_panel_wraps_and_hides():
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QApplication, QVBoxLayout, QWidget
    from mybeatsaberstats.playlist.reweight_panel import ReweightPanel
    from mybeatsaberstats.ss_reweight_history import lookup_history
    app = QApplication.instance() or QApplication([])
    host = QWidget()
    host.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
    layout = QVBoxLayout(host)
    panel = ReweightPanel()
    layout.addWidget(panel)
    host.resize(900, 200)
    host.show()
    assert panel.isHidden()
    long = [[f"2026-0{i}-01", 10 + i, 10.5 + i] for i in range(1, 8)]
    events = {"Hard": long, "Expert+": [["2026-12-13", 13.55, 14.94]]}
    history = lookup_history({"H": {"Standard": events}}, ({}, {("H", "Standard"): {"Expert+": 13.01}}), "h", "Standard")
    panel.set_history(history, events)
    assert panel._title.text() == "Reweight history"
    assert [x.text() for x in panel._labels[::2]] == ["H ", "E+"]
    assert panel._labels[3].text().replace("\u00a0", " ") == "⭐13.55(v2.9) → ⭐14.94 → ⭐13.01(v3)"
    assert panel._labels[0].toolTip().splitlines()[0] == "2026-01-01  ⭐11.00 → ⭐11.50"

    def _fits():
        for _ in range(3):
            app.processEvents()
        for label in panel._labels[1::2]:
            assert label.height() >= label.heightForWidth(label.width())
            assert label.width() > 0 and label.geometry().bottom() <= panel.height()
        return panel.height()

    wide = _fits()
    # 表示中のまま別の譜面の履歴に切り替えても、全行が入る高さになる
    panel.set_history({"Easy": ["⭐1.00(v2.9)", "⭐2.00(v3)"]})
    for _ in range(3):
        app.processEvents()
    assert panel.height() >= panel._labels[0].sizeHint().height() + panel._title.sizeHint().height()
    assert panel._labels[0].isVisible()
    panel.set_history(history, events)
    assert _fits() == wide
    host.resize(160, 400)
    assert _fits() > wide
    panel.set_history({})
    assert panel.isHidden()
    host.close()


def test_lookup_history_adds_current_ppv3_star():
    from mybeatsaberstats.ss_reweight_history import lookup_history
    charts = {"AB": {"Standard": {"Easy": [["2026-01-01", 4.59, 5.21]], "Hard": [["2026-01-01", 5.09, 6.62]]}}}
    stars = ({("AB", "Standard"): {"Easy": 5.21, "Normal": 4.32, "Expert": 7.35, "Hard": 6.62}},
             {("AB", "Standard"): {"Easy": 3.46, "Normal": 4.43, "Expert+": 9.21}})
    assert lookup_history(charts, stars, "ab", "Standard") == {
        "Easy": ["⭐4.59(v2.9)", "⭐5.21", "⭐3.46(v3)"],
        "Normal": ["⭐4.32(v2.9)", "⭐4.43(v3)"],  # PPv2.9 のリウェイトが無い難易度
        "Hard": ["⭐5.09(v2.9)", "⭐6.62"],  # PPv3 の★が無ければ (v3) を出さない
    }  # Expert は PPv3 の★、Expert+ は PPv2.9 の★が無いので出さない
    assert lookup_history(charts, ({}, {}), "ab", "Standard")["Easy"] == ["⭐4.59(v2.9)", "⭐5.21"]
    assert lookup_history(charts, stars, "ab", "OneSaber") == {}


def test_load_stars_reads_ranked_stars_of_both_realms(tmp_path):
    from mybeatsaberstats.ss_reweight_history import load_stars, reweight_history
    assert load_stars(tmp_path) == ({}, {})
    for folder, stars in ((tmp_path, 4.32), (tmp_path / "scoresaber_r2", 4.43)):
        folder.mkdir(exist_ok=True)
        board = {"songHash": "ab", "stars": stars, "ranked": True,
                 "difficulty": {"difficulty": 3, "gameMode": "SoloStandard"}}
        unranked = {**board, "ranked": False, "difficulty": {"difficulty": 5, "gameMode": "SoloStandard"}}
        (folder / "scoresaber_ranked_maps.json").write_text(
            json.dumps({"leaderboards": {"1": board, "2": unranked}}), encoding="utf-8")
    assert load_stars(tmp_path) == ({("AB", "Standard"): {"Normal": 4.32}}, {("AB", "Standard"): {"Normal": 4.43}})
    assert reweight_history(tmp_path, "AB", "Standard") == {"Normal": ["⭐4.32(v2.9)", "⭐4.43(v3)"]}


def test_show_setting_defaults_on_and_is_saved():
    from mybeatsaberstats import ss_reweight_history as history
    assert history.load_show() is True
    history.save_show(False)
    assert history.load_show() is False
    history.save_show(True)
    assert history.load_show() is True


def test_panel_collapses_and_remembers_state():
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QApplication, QVBoxLayout, QWidget
    from mybeatsaberstats.playlist.reweight_panel import ReweightPanel
    from mybeatsaberstats.ss_reweight_history import load_expanded
    app = QApplication.instance() or QApplication([])

    def _make():
        host = QWidget()
        host.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        layout = QVBoxLayout(host)
        panel = ReweightPanel()
        layout.addWidget(panel)
        layout.addStretch(1)
        host.resize(300, 400)
        host.show()
        return host, panel

    def _settle():
        for _ in range(3):
            app.processEvents()

    history = {"Hard": ["⭐1.00(v2.9)", "⭐2.00", "⭐3.00(v3)"], "Expert+": ["⭐4.00(v2.9)", "⭐5.00(v3)"]}
    host, panel = _make()
    panel.set_history(history)
    _settle()
    opened = panel.height()
    assert load_expanded() and panel._title.isChecked() and all(x.isVisible() for x in panel._labels)

    panel._title.click()
    _settle()
    closed = panel._title.sizeHint().height()
    assert not load_expanded() and panel.height() == closed < opened
    assert panel._title.arrowType() == Qt.ArrowType.RightArrow and not any(x.isVisible() for x in panel._labels)
    # 別の譜面の履歴に切り替えても、幅を変えても畳んだまま
    panel.set_history({"Easy": ["⭐1.00(v2.9)", "⭐2.00(v3)"]})
    host.resize(160, 400)
    _settle()
    assert panel.height() == closed and not any(x.isVisible() for x in panel._labels)
    # 履歴が無い譜面では欄ごと隠し、戻っても畳んだまま
    panel.set_history({})
    assert panel.isHidden()
    panel.set_history(history)
    _settle()
    assert panel.height() == closed
    host.close()

    # 作り直しても（再起動後）畳んだまま。開くと全行が入る高さになる
    host, panel = _make()
    panel.set_history(history)
    _settle()
    assert not panel._title.isChecked() and panel.height() == closed
    panel._title.click()
    _settle()
    assert load_expanded() and panel.height() == opened and all(x.isVisible() for x in panel._labels)
    host.close()
