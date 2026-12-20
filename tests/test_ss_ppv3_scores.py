"""PPv3 のスコア一覧（ランク外のスコアが混ざる v2 API）の取得・件数の確認・PP のずれの反映のテスト。"""
import json
from datetime import datetime, timedelta
from unittest.mock import Mock

import pytest

from mybeatsaberstats import ss_realm as realm
from mybeatsaberstats.collector import collector as c, scoresaber_v3 as v3
from mybeatsaberstats.ranked_sync import record_full_traversal
from mybeatsaberstats.snapshot_progress_text import translate_progress

FULL = datetime(2000, 1, 1)


class FakeApi:
    """v2 API の代わり。scores は {id: (pp, プレイした日の番号)}、ranked は {id: ★}（無い id はランク外）。"""

    def __init__(self, scores, ranked, pp=None, count=None, stats=None):
        self.scores, self.ranked = dict(scores), dict(ranked)
        self.pp, self.count, self.stats = pp, count, stats
        self.calls, self.fail = [], set()

    def _lb(self, key):
        stars = self.ranked.get(key)
        state = dict(realmId=1, leaderboardStatus="UNRANKED", stars=0) if stars is None else dict(
            realmId=2, leaderboardStatus="RANKED", stars=stars, rankedAt="2026-01-01T00:00:00Z")
        return dict(id=int(key), map=dict(songName=f"Song {key}"), realm=state)

    def _scores(self, params):
        keys = list(self.scores)
        if params.get("leaderboardId"):
            keys = [k for k in keys if k == params["leaderboardId"]]
        by = (lambda k: self.scores[k][1]) if params["sort"] == "recent" else (
            lambda k: (self.scores[k][0] if k in self.ranked else 0, int(k)))
        return [dict(leaderboard=self._lb(k), score=dict(
            id=int(k), pp=self.scores[k][0] if k in self.ranked else 0, mods=[],
            createdAt=f"20{self.scores[k][1] // 336 + 10:02}-{self.scores[k][1] % 336 // 28 + 1:02}-"
                      f"{self.scores[k][1] % 28 + 1:02}T00:00:00.000Z",
        )) for k in sorted(keys, key=by, reverse=True)]

    def get(self, url, params=None, **kwargs):
        resp = Mock(url=url, status_code=200)
        kind = "list" if url.endswith("/leaderboards") else params.get("sort", "basic")
        page = int((params or {}).get("page", 1))
        self.calls.append((kind, page))
        if (kind, page) in self.fail:
            raise ValueError("broken")
        if kind == "basic":
            count = self.count if self.count is not None else sum(k in self.ranked for k in self.scores)
            pp = self.pp if self.pp is not None else weighted(self)
            resp.json.return_value = dict(name="P", stats=self.stats or dict(
                realmId=2, totalPP=pp, rank=1, countryRank=1, totalPlayedRankedLeaderboards=count))
            return resp
        rows = [self._lb(k) for k in self.ranked] if kind == "list" else self._scores(params)
        resp.json.return_value = dict(
            data=rows[(page - 1) * 100:page * 100], metadata=dict(totalItems=len(rows), itemsPerPage=100, page=page))
        return resp

    def count_calls(self, kind):
        return sum(1 for k, _ in self.calls if k == kind)


def weighted(api):
    values = sorted((pp for k, (pp, _) in api.scores.items() if k in api.ranked), reverse=True)
    return sum(pp * 0.965 ** i for i, pp in enumerate(values))


def big_api(with_pp=150, nf=5, unranked=400, **kwargs):
    """PP あり・PP 0 のランク譜面・ランク外が混ざる一覧。PP 0 のランク譜面は一覧の最後のページに並ぶ。"""
    scores = {str(1000 + i): (float(1 + i), i * 3) for i in range(with_pp)}
    scores.update({str(10 + i): (0.0, 100 + i) for i in range(nf)})
    ranked = {k: 5.0 for k in scores}
    scores.update({str(5000 + i): (0.0, 300 + i) for i in range(unranked)})
    return FakeApi(scores, ranked, **kwargs)


@pytest.fixture(autouse=True)
def cache(tmp_path, monkeypatch):
    monkeypatch.setattr(v3.ss, "CACHE_DIR", tmp_path)
    monkeypatch.setattr(v3.ss.time, "sleep", lambda _s: None)
    return tmp_path


def saved():
    return v3._read_json(v3._scores_path("9")).get("scores", {})


def collect(api, **kwargs):
    warnings = []
    result = v3.collect_ppv3("9", "9", api, step=Mock(), add_warning=warnings.append, **kwargs)
    return result, warnings


def ranked_keys(api):
    return {k for k in api.scores if k in api.ranked}


# ── 変換 ──────────────────────────────────────────────────────────────

def _page(*states):
    return dict(metadata=dict(totalItems=len(states)), data=[dict(
        score=dict(createdAt=f"2026-01-0{i + 1}T00:00:00Z", pp=i), leaderboard=dict(id=i, realm=state),
    ) for i, state in enumerate(states)])


def test_page_skips_unranked_and_keeps_raw_rows():
    ranked, unranked = dict(realmId=2, leaderboardStatus="RANKED"), dict(realmId=1, leaderboardStatus="UNRANKED")
    page = realm.player_scores_page_to_v1(_page(unranked, ranked, unranked))
    assert [i["leaderboard"]["id"] for i in page["playerScores"]] == [1]
    assert [r["score"]["pp"] for r in page["rawScores"]] == [0, 1, 2]
    page = realm.player_scores_page_to_v1(_page(unranked, unranked))
    assert page["playerScores"] == [] and len(page["rawScores"]) == 2


@pytest.mark.parametrize("state", [dict(realmId=1, leaderboardStatus="RANKED"), dict(realmId=1), {}])
def test_ranked_in_other_realm_is_an_error(state):
    with pytest.raises(ValueError, match="realm"):
        realm.player_scores_page_to_v1(_page(dict(realmId=2, leaderboardStatus="RANKED"), state))


def test_leaderboards_still_reject_unranked_realm():
    with pytest.raises(ValueError, match="realm 1"):
        realm.leaderboards_page_to_v1(dict(data=[dict(id=1, realm=dict(realmId=1, leaderboardStatus="UNRANKED"))]))


# ── 差分取得 ──────────────────────────────────────────────────────────

def test_difference_reads_past_fully_unranked_pages():
    api = big_api(unranked=0)
    assert v3.refresh_scores("9", api, ranked_play_count=155)["complete"]
    # 250 件のランク外（1・2 ページ目は全件ランク外）の後に、新しいランク譜面のプレイがある
    api.ranked["9999"] = 5.0
    api.scores["9999"] = (500.0, 1000)
    api.scores.update({str(6000 + i): (0.0, 1100 + i) for i in range(250)})
    api.calls.clear()
    got = v3.refresh_scores("9", api, ranked_play_count=156)
    assert got["complete"] and not got["full"] and "9999" in saved()
    assert api.calls == [("recent", 1), ("recent", 2), ("recent", 3)]
    assert set(saved()) == ranked_keys(api)
    assert "resume_ranges" not in v3._read_json(v3._scores_path("9"))


def test_difference_resumes_the_unread_range():
    api = big_api(unranked=0)
    v3.refresh_scores("9", api, ranked_play_count=155)
    api.ranked["9999"] = 5.0
    api.scores["9999"] = (500.0, 1000)
    api.scores.update({str(6000 + i): (0.0, 1100 + i) for i in range(250)})
    api.fail = {("recent", 2)}
    got = v3.refresh_scores("9", api, ranked_play_count=156)
    assert got["complete"] is False and "page 2 could not be fetched" in got["warnings"][0]
    assert v3._read_json(v3._scores_path("9"))["resume_ranges"]
    api.fail = set()
    assert v3.refresh_scores("9", api, ranked_play_count=156)["complete"] and "9999" in saved()


# ── 全件取得と件数 ────────────────────────────────────────────────────

def test_first_fetch_stops_when_the_profile_count_is_reached():
    api = big_api(with_pp=250, nf=3, unranked=900)
    # PP 0 のランク譜面のうち 2 件は 2 つ先のページに並ぶ
    api.scores["5895"], api.ranked["5895"] = (0.0, 1), 5.0
    api.scores["5500"], api.ranked["5500"] = (0.0, 1), 5.0
    for key in ("10", "11", "12"):
        del api.scores[key]
    got = v3.refresh_scores("9", api, ranked_play_count=252)
    assert got["complete"] and got["full"] and set(saved()) == ranked_keys(api)
    assert api.count_calls("recent") == 0 and api.count_calls("top") == 7  # 全 12 ページのうち


def test_refetch_carries_zero_pp_scores_and_stops_after_the_pp_range():
    api = big_api()
    v3.refresh_scores("9", api, ranked_play_count=155)
    v3.refresh_ranked_list(api)
    api.ranked = {k: 6.0 for k in api.ranked}
    v3.refresh_ranked_list(api)
    api.calls.clear()
    got = v3.refresh_scores("9", api, fetch_until=FULL, ranked_play_count=155)
    assert got["complete"] and got["full"] and api.count_calls("top") == 2  # 全 6 ページのうち
    assert set(saved()) == ranked_keys(api)
    # 引き継いだ PP 0 のスコアの★も新しい一覧に合い、★同期の対象に残らない
    assert {i["leaderboard"]["stars"] for i in saved().values()} == {6.0}
    api.calls.clear()
    assert v3.sync_changed_scores("9", api)["targets"] == 0 and not api.calls


def test_scores_that_left_the_ranks_are_removed():
    api = big_api()
    v3.refresh_ranked_list(api)
    v3.refresh_scores("9", api, ranked_play_count=155)
    for key in ("1100", "12"):  # PP ありと PP 0 の譜面が 1 つずつランク外になった
        del api.ranked[key]
    v3.refresh_ranked_list(api)
    api.calls.clear()
    got = v3.refresh_scores("9", api, ranked_play_count=153)
    assert got["complete"] and set(saved()) == ranked_keys(api) and len(saved()) == 153
    assert api.count_calls("top") == 2


def test_score_that_became_zero_pp_is_not_carried_over():
    api = big_api()
    v3.refresh_scores("9", api, ranked_play_count=155)
    api.scores["1100"] = (0.0, api.scores["1100"][1])
    got = v3.refresh_scores("9", api, fetch_until=FULL, ranked_play_count=155)
    assert got["complete"] and api.count_calls("top") > 2
    assert saved()["1100"]["score"]["pp"] == 0  # 続きを読んで確かめた値


def test_count_mismatch_reads_to_the_end_once_and_waits():
    api = big_api()
    got = v3.refresh_scores("9", api, ranked_play_count=160)
    assert got["complete"] is False and got["full"] and got["readable"]
    assert "do not match the profile (scores: 155, profile: 160)" in got["warnings"][0]
    assert api.count_calls("top") == 6
    assert "scores_complete_at_9" not in v3._read_json(v3._state_path())
    api.calls.clear()
    assert v3.refresh_scores("9", api, ranked_play_count=160)["complete"] is False
    assert api.count_calls("top") == 0
    # 件数が変われば待たずに取得し直す
    got = v3.refresh_scores("9", api, ranked_play_count=155)
    assert got["complete"]
    assert "count_mismatch_9" not in v3._read_json(v3._state_path())


def test_repeated_mismatch_does_not_refetch_after_each_new_play():
    api = big_api()
    v3.refresh_scores("9", api, ranked_play_count=160)
    api.calls.clear()
    for i in range(3):
        api.scores[f"{9000 + i}"], api.ranked[f"{9000 + i}"] = (300.0 + i, 1000 + i), 5.0
        assert v3.refresh_scores("9", api, ranked_play_count=161 + i)["complete"] is False
    assert api.count_calls("top") == 0 and len(saved()) == 158


@pytest.mark.parametrize("wrong", [0, 100])
def test_too_small_profile_count_does_not_remove_scores(wrong):
    api = big_api(with_pp=250)
    v3.refresh_scores("9", api, ranked_play_count=255)
    got = v3.refresh_scores("9", api, ranked_play_count=wrong)
    assert got["complete"] is False and len(saved()) == 255
    assert v3.refresh_scores("9", api, ranked_play_count=255)["complete"]


@pytest.mark.parametrize("unranked", [0, 30])
def test_player_without_ranked_scores(unranked):
    api = big_api(with_pp=0, nf=0, unranked=unranked)
    for _ in range(2):
        assert v3.refresh_scores("9", api, ranked_play_count=0)["complete"] and saved() == {}


def test_unknown_count_is_neither_complete_nor_mismatch():
    api = big_api()
    assert v3.refresh_scores("9", api)["complete"] is False and not api.calls  # 初回は終わりを判定できない
    v3.refresh_scores("9", api, ranked_play_count=155)
    before = v3._read_json(v3._state_path())
    assert v3.refresh_scores("9", api)["complete"] is None
    assert v3._read_json(v3._state_path()) == before
    # プロフィールは取得できたがプレイ数だけ無い
    api.stats = dict(realmId=2, totalPP=1.0)
    result, warnings = collect(api, fetch_ranked_maps=False)
    assert result.status == "partial" and not result.star_stats
    assert warnings == ["ScoreSaber PPv3 player scores could not be verified (missing play count)."]


def test_interrupted_first_fetch_resumes_from_the_failed_page():
    api = big_api(with_pp=350)
    api.fail = {("top", 3)}
    got = v3.refresh_scores("9", api, ranked_play_count=355)
    assert got["complete"] is False and "only the unfetched range" in got["warnings"][0] and len(saved()) == 200
    api.fail = set()
    api.calls.clear()
    # 止まっている間の新しいプレイ（PP が高く、読み終えた側のページに入る）も取りこぼさない
    api.scores["9999"], api.ranked["9999"] = (999.0, 2000), 5.0
    got = v3.refresh_scores("9", api, ranked_play_count=356)
    assert got["complete"] and set(saved()) == ranked_keys(api)
    assert ("top", 1) not in api.calls and ("top", 2) in api.calls


def test_first_fetch_interrupted_again_after_a_new_list_still_resumes():
    api = big_api(with_pp=350)
    v3._update_state(ranked_listed_at="day1")
    api.fail = {("top", 2)}
    v3.refresh_scores("9", api, ranked_play_count=355)
    v3._update_state(ranked_listed_at="day2")
    api.fail, api.calls = {("top", 3)}, []
    v3.refresh_scores("9", api, ranked_play_count=355)
    assert ("top", 1) in api.calls  # 一覧が新しくなったので最初から
    api.fail, api.calls = set(), []
    assert v3.refresh_scores("9", api, ranked_play_count=355)["complete"]
    assert ("top", 1) not in api.calls and set(saved()) == ranked_keys(api)


def test_failed_refetch_keeps_the_cached_scores():
    api = big_api()
    v3.refresh_scores("9", api, ranked_play_count=155)
    api.fail = {("top", 2)}
    got = v3.refresh_scores("9", api, fetch_until=FULL, ranked_play_count=155)
    assert got["complete"] is False and set(saved()) == ranked_keys(api)
    assert got["warnings"][0].endswith("Fetch ALL stopped; select it again to refetch the remaining pages.")
    assert v3.refresh_scores("9", api, ranked_play_count=155)["complete"]


def test_empty_page_before_the_end_does_not_clear_the_cache(monkeypatch):
    api = big_api()
    v3.refresh_scores("9", api, ranked_play_count=155)
    empty = dict(playerScores=[], rawScores=[], metadata=dict(total=555))
    monkeypatch.setattr(v3, "_read_top_page", lambda *_: (empty, ""))
    status = {}
    assert not v3.refetch_all_scores("9", api, None, status, 155)
    assert len(saved()) == 155 and "empty page" in status["warnings"][0]


def test_cancel_during_refetch_is_raised():
    def cancel(_page, _total):
        raise RuntimeError("SNAPSHOT_CANCELLED")

    with pytest.raises(RuntimeError, match="SNAPSHOT_CANCELLED"):
        v3.refresh_scores("9", big_api(), progress=cancel, ranked_play_count=155)
    api = Mock()
    api.get.side_effect = RuntimeError("SNAPSHOT_CANCELLED")
    with pytest.raises(RuntimeError, match="SNAPSHOT_CANCELLED"):
        v3.refresh_scores("9", api, ranked_play_count=155)


# ── PP のずれ ─────────────────────────────────────────────────────────

@pytest.mark.parametrize("recent_too", [True, False])
def test_collect_then_reweight_on_the_same_day(recent_too):
    api = big_api()
    result, warnings = collect(api)
    assert result.status == "ok" and not warnings and len(result.star_stats)
    api.calls.clear()
    assert collect(api)[0].status == "ok"
    assert api.count_calls("list") == 0 and api.count_calls("top") == 0  # 普段は差分だけ

    # 同じ日に★と PP が再計算された（プレイし直していない）。recent_too でなければ、差分で読む範囲には現れない
    changed = {k for k in api.ranked if recent_too or not 1100 <= int(k) < 2000}
    api.ranked = {k: 7.0 if k in changed else 5.0 for k in api.ranked}
    api.scores = {k: (pp * 1.1 if k in changed else pp, day) for k, (pp, day) in api.scores.items()}
    api.calls.clear()
    result, warnings = collect(api)
    assert result.status == "ok" and not warnings
    assert api.count_calls("list") == 2 and api.count_calls("top") == 2  # 一覧は 155 譜面で 2 ページ
    assert c._sum_pp_contribution(result.star_stats) == pytest.approx(weighted(api), abs=0.01)
    assert {s.star for s in result.star_stats if s.map_count} == ({7} if recent_too else {5, 7})
    assert saved()["1000"]["score"]["pp"] == pytest.approx(1.1)
    assert v3.sync_changed_scores("9", api)["targets"] == 0


@pytest.fixture
def clock(monkeypatch):
    class Clock(datetime):
        seconds = 0

        @classmethod
        def utcnow(cls):
            return cls(2026, 12, 20) + timedelta(seconds=cls.seconds)

    monkeypatch.setattr(c, "datetime", Clock)
    return Clock


@pytest.mark.parametrize("case", ["same", "changed", "failed"])
def test_reconcile_hour(case, clock, capsys):
    api = big_api()
    collect(api)
    api.pp = weighted(api) + 5
    if case == "failed":
        api.fail.add(("list", 1))
    collect(api)
    if case == "failed":
        assert "1 時間後に再試行" in capsys.readouterr().out
    api.fail.clear()
    if case == "changed":
        api.pp -= 1
    api.calls.clear()
    clock.seconds = 3599
    collect(api, fetch_ranked_maps=False)
    assert api.count_calls("top") == 0
    assert "1 時間待ち" in capsys.readouterr().out
    clock.seconds = 3600
    collect(api, fetch_ranked_maps=False)
    assert api.count_calls("top") > 0


def test_rerate_resolves_after_one_hour(clock):
    api = big_api()
    updated = {k: (pp * 1.1 if int(k) < 1100 else pp, day) for k, (pp, day) in api.scores.items()}
    api.pp = weighted(FakeApi(updated, api.ranked))
    path = v3.cache_dir() / "score_reconcile_state.json"
    collect(api)
    assert "pp_mismatch_api_pp" in c._get_service_reconcile_state("scoresaber", "9", path)
    api.scores = updated
    api.calls.clear()
    clock.seconds = 3600
    result, warnings = collect(api)
    assert not warnings and api.count_calls("top") > 0
    assert c._sum_pp_contribution(result.star_stats) == pytest.approx(api.pp, abs=0.01)
    assert set(c._get_service_reconcile_state("scoresaber", "9", path)) == {"full_scan_at"}


def test_larger_drift_bypasses_wait(clock):
    api = big_api(pp=99999.0)
    collect(api)
    api.calls.clear()
    api.pp += 1
    collect(api)
    assert api.count_calls("top") > 0


@pytest.mark.parametrize("service", ["scoresaber", "beatleader"])
def test_default_reconcile_waits(service, clock, tmp_path, capsys):
    path = tmp_path / "state.json"
    c._record_pp_reconcile_result(service, "9", 100, 99, True, path)
    state = c._get_service_reconcile_state(service, "9", path)
    clock.seconds = 7 * 86400 - 1
    assert "7 日待ち" in c._pp_reconcile_skip_reason(state, 101, 1)
    assert c._pp_reconcile_skip_reason(state, 101, 2) is None
    clock.seconds += 1
    assert c._pp_reconcile_skip_reason(state, 101, 1) is None
    assert c._pp_reconcile_skip_reason(state, 100, 1) == "この pp では全件取得済み"
    c._record_pp_reconcile_result(service, "9", 101, None, False, path)
    assert "24 時間後に再試行" in capsys.readouterr().out
    state = c._get_service_reconcile_state(service, "9", path)
    clock.seconds += 86400 - 1
    assert "24 時間待ち" in c._pp_reconcile_skip_reason(state, 101, 1)
    clock.seconds += 1
    assert c._pp_reconcile_skip_reason(state, 101, 1) is None


def test_reconcile_does_not_fetch_the_same_thing_twice():
    api = big_api(pp=99999.0)  # 取得し直しても合わない PP
    result, _ = collect(api)
    assert result.star_stats
    assert api.count_calls("list") == 2 and api.count_calls("top") == 6  # 初回の 1 回ずつだけ
    api.calls.clear()
    collect(api)
    assert api.count_calls("list") == 0 and api.count_calls("top") == 0  # 再試行の間隔を守る


def test_reconcile_list_failure_is_reported():
    api = big_api()
    collect(api)
    api.pp = 99999.0
    api.fail = {("list", 1)}
    api.calls.clear()
    result, warnings = collect(api)
    assert result.status == "partial" and not result.star_stats and api.count_calls("top") == 0
    assert warnings == ["ScoreSaber PPv3 ranked maps could not be fetched to the end."]


def test_reconcile_list_failure_with_list_fetching_off():
    api = big_api()
    collect(api)
    api.pp, api.fail = 99999.0, {("list", 1)}
    result, warnings = collect(api, fetch_ranked_maps=False)
    assert result.status == "partial" and warnings
    api.pp, api.fail = None, set()
    result, warnings = collect(api, fetch_ranked_maps=False)  # 前回までの一覧で集計できる
    assert result.status == "ok" and result.star_stats and not warnings
    v3._update_state(ranked_listed_at=None)
    result, warnings = collect(api, fetch_ranked_maps=False)
    assert result.status == "partial" and warnings


def test_bulk_star_sync_is_not_repeated():
    api = big_api()
    collect(api)
    api.ranked = {k: 7.0 for k in api.ranked}
    # 翌日の一覧の取得で★の変更が分かった状態
    record_full_traversal(v3.cache_dir() / "ranked_full_traversal.json", "scoresaber", False, None)
    v3.refresh_ranked_list(api)
    api.calls.clear()
    result, warnings = collect(api, fetch_ranked_maps=False)
    assert result.status == "ok" and not warnings and api.count_calls("top") == 2
    assert {i["leaderboard"]["stars"] for i in saved().values()} == {7.0}


# ── 件数だけが合わないとき ────────────────────────────────────────────

MATCHED = ("ScoreSaber PPv3 player scores do not match the profile (scores: 155, profile: {}). "
           "The PP totals match, so the fetched scores are used.")


@pytest.mark.parametrize("count", [156, 154, 100, 200])
def test_count_mismatch_with_matching_pp_shows_star_stats(count, clock):
    api = big_api(count=count)
    for _ in range(2):  # 2 回目は、確認済みの不一致として全件取得を繰り返さない
        result, warnings = collect(api)
        assert result.status == "ok" and not result.errors
        assert result.warnings == warnings == [MATCHED.format(count)]
        assert sum(s.map_count for s in result.star_stats) == 155
        assert c._sum_pp_contribution(result.star_stats) == pytest.approx(weighted(api), abs=0.01)
        assert not realm.ppv3_cache_missing(v3.ss.CACHE_DIR, "9")
    assert api.count_calls("top") == 6 and api.count_calls("list") == 2
    # 差分取得・★の同期・PP のずれの確認は、次の回も動く
    api.scores["9999"], api.ranked["9999"] = (500.0, 1000), 5.0
    api.count += 1
    api.ranked["1100"] = 8.0
    record_full_traversal(v3.cache_dir() / "ranked_full_traversal.json", "scoresaber", False, None)
    v3.refresh_ranked_list(api)
    api.calls.clear()
    result, warnings = collect(api)
    assert len(warnings) == 1 and "scores: 156" in warnings[0] and result.star_stats
    assert api.count_calls("top") == 1  # ★が変わった 1 譜面だけ
    assert saved()["1100"]["leaderboard"]["stars"] == 8.0 and "9999" in saved()
    api.scores = {k: (pp * 1.1, day) for k, (pp, day) in api.scores.items()}
    api.calls.clear()
    result, _ = collect(api)
    assert api.count_calls("top") > 1 and result.star_stats
    assert c._sum_pp_contribution(result.star_stats) == pytest.approx(weighted(api), abs=0.01)
    # 件数が一致すれば、警告と記録が消える
    api.count = None
    result, warnings = collect(api)
    assert result.status == "ok" and not warnings and not result.warnings
    assert "count_mismatch_9" not in v3._read_json(v3._state_path())


def test_reconcile_that_fixes_the_count_is_recorded_as_complete():
    """プロフィールの件数が先に増え、後から古いプレイの譜面がランクになっても「未取得」と扱わない。"""
    api = big_api(count=156)
    assert collect(api)[0].warnings
    api.scores["1200"], api.ranked["1200"] = (900.0, 400), 9.0
    v3.refresh_ranked_list(api)
    result, warnings = collect(api)
    assert result.status == "ok" and not warnings and result.star_stats
    assert not realm.ppv3_cache_missing(v3.ss.CACHE_DIR, "9")
    assert "count_mismatch_9" not in v3._read_json(v3._state_path())


def test_count_and_pp_mismatch_keeps_the_dash():
    api = big_api(count=160, pp=99999.0)
    result, warnings = collect(api)
    assert result.status == "partial" and not result.star_stats and result.pp == 99999.0
    assert warnings == ["ScoreSaber PPv3 player scores do not match the profile (scores: 155, profile: 160)."]
    assert realm.ppv3_cache_missing(v3.ss.CACHE_DIR, "9")
    api.calls.clear()
    result, _ = collect(api)
    assert not result.star_stats and api.count_calls("top") == 0 and api.count_calls("list") == 0


@pytest.mark.parametrize("page", [1, 2, 4])
def test_interrupted_scores_are_not_used_even_if_pp_matches(page):
    """PP ありの範囲（2 ページ）を読み終えた後の失敗では PP は一致するが、途中までの値は表示しない。"""
    api = big_api(count=160)
    api.fail = {("top", page)}
    for _ in range(2):
        result, warnings = collect(api)
        assert result.status == "partial" and not result.star_stats and not result.warnings
        assert f"page {page} could not be fetched" in warnings[0]
        assert realm.ppv3_cache_missing(v3.ss.CACHE_DIR, "9")


def test_count_mismatch_without_profile_pp_keeps_the_dash():
    api = big_api(count=160)
    assert collect(api)[0].star_stats
    api.fail = {("basic", 1)}
    result, warnings = collect(api)
    assert result.pp is None and not result.star_stats and result.errors and len(warnings) == 1


@pytest.mark.parametrize("minutes,refetched", [(59, False), (61, True)])
def test_count_mismatch_waits_one_hour(minutes, refetched):
    api = big_api()
    v3.refresh_scores("9", api, ranked_play_count=160)
    record = v3._read_json(v3._state_path())["count_mismatch_9"]
    at = datetime.fromisoformat(record["at"].replace("Z", "+00:00")) - timedelta(minutes=minutes)
    v3._update_state(count_mismatch_9={**record, "at": at.strftime("%Y-%m-%dT%H:%M:%SZ")})
    api.calls.clear()
    got = v3.refresh_scores("9", api, ranked_play_count=160)
    assert (api.count_calls("top") > 0) == refetched and got["readable"]


def test_old_mismatch_record_is_not_trusted():
    """最後まで読めたかの記録が無い以前の記録では、★別統計を作らない。"""
    api = big_api(count=160)
    collect(api)
    record = v3._read_json(v3._state_path())["count_mismatch_9"]
    record.pop("read_to_end")
    v3._update_state(count_mismatch_9=record)
    result, _ = collect(api)
    assert result.status == "partial" and not result.star_stats


def test_total_play_count_includes_unranked_scores():
    api = big_api()
    assert collect(api)[0].total_play_count == 555  # 初回（全件取得）
    api.scores["7000"] = (0.0, 1000)
    assert collect(api)[0].total_play_count == 556  # 差分取得
    api.fail = {("recent", 1)}
    assert collect(api)[0].total_play_count is None
    api.fail = {("basic", 1)}
    assert collect(api)[0].total_play_count == 556


def test_new_warnings_are_translated():
    for text in (
        MATCHED.format(156),
        "ScoreSaber PPv3 player scores could not be verified (missing play count).",
        "ScoreSaber PPv3 player scores do not match the profile (scores: 5688, profile: 5689).",
    ):
        assert translate_progress(text, "ja") != text
