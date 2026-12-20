"""ScoreSaber の PPv2 / PPv3（レルム）の切り替えと、v2 API の応答の変換。

ScoreSaber は PP の計算方式ごとに「レルム」を分けている（https://scoresaber.com/api/v2/realms：1 = Default、2 = PPv3）。
- PPv2：既存の v1 API と ``cache/`` をそのまま使用する。
- PPv3：v1 API は realmId を無視するため、v2 API に realmId=2 を毎回付けて取得する（省略すると PPv2 が返る）。
  応答は受信直後に v1 と同じ形へ変換し（PPv3Session）、``cache/scoresaber_r2/`` に PPv2 と同じファイル名で保存する。

画面の選択（PPv2 / PPv3）は settings.json の ``ss_pp_mode`` に保存する。AccSaber・マップ検索・リプレイ・★のリウェイト履歴は、
選択にかかわらず PPv2 側のデータを使用する（PPv3 だけを取得するときも、スコアの差分とリウェイト履歴は更新する）。
総プレイ数（ランク外を含む全譜面）は両方式で同じ値のため、共通の 1 項目に保存する。PPv2 を取得したときは v1 API の
totalPlayCount、PPv3 だけを取得したときは v2 API のスコア一覧の総件数（metadata.totalItems）を使用する。
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Callable, Optional
from weakref import WeakMethod

from . import settings_store

PPV2 = "ppv2"
PPV3 = "ppv3"
MODES: tuple[str, ...] = (PPV2, PPV3)
DEFAULT_MODE = PPV3
LABELS: dict[str, str] = {PPV2: "PPv2.9", PPV3: "PPv3"}

REALM_PPV2 = 1
REALM_PPV3 = 2
PPV3_CACHE_DIR_NAME = "scoresaber_r2"

SETTINGS_KEY = "ss_pp_mode"
INCLUDE_KEY = "ss_include_ppv2"


def load_include_ppv2() -> bool:
    return settings_store.load_settings().get(INCLUDE_KEY) is not False


def save_include_ppv2(enabled: bool) -> None:
    if enabled != load_include_ppv2():
        settings_store.save_settings({INCLUDE_KEY: enabled})
        notify_listeners()


_V1_LEADERBOARDS = re.compile(r"^(https?://[^/]+)/api/leaderboards/?$")
_V1_PLAYER_SCORES = re.compile(r"^(https?://[^/]+)/api/player/([^/]+)/scores/?$")


# ── 選択 ──────────────────────────────────────────────────────────────

def normalize_mode(value: Any) -> str:
    return value if value in MODES else DEFAULT_MODE


def load_mode() -> str:
    """Stats 画面で選択した PP の方式（PPV2 / PPV3）。保存が無い・不正な値なら PPv3。"""
    return normalize_mode(settings_store.load_settings().get(SETTINGS_KEY))


def save_mode(mode: str) -> str:
    """選択を保存し、変わったときだけ開いている画面に知らせる。保存後の値を返す。"""
    before = load_mode()
    settings_store.save_settings({SETTINGS_KEY: normalize_mode(mode)})
    after = load_mode()
    if after != before:
        notify_listeners()
    return after


_listeners: list[WeakMethod] = []


def add_listener(method: Callable[[], None]) -> None:
    """選択が変わったときに呼ぶメソッドを登録する（持ち主が消えたら自動で外れる）。"""
    _listeners.append(WeakMethod(method))


def notify_listeners() -> None:
    from PySide6.QtCore import QObject
    from shiboken6 import isValid

    for ref in list(_listeners):
        method = ref()
        owner = getattr(method, "__self__", None)
        if method is None or (isinstance(owner, QObject) and not isValid(owner)):
            _listeners.remove(ref)
            continue
        # 1 つの画面で反映に失敗しても、残りの画面には知らせる
        try:
            method()
        except Exception as exc:  # noqa: BLE001
            print(f"[ss_realm] failed to apply PP mode: {exc!r}")


# ── キャッシュの場所 ──────────────────────────────────────────────────

def realm_cache_dir(cache_dir: Path, realm: int) -> Path:
    """realm のキャッシュフォルダ。PPv2 は cache/ そのもの、PPv3 は cache/scoresaber_r2/。"""
    return cache_dir / PPV3_CACHE_DIR_NAME if realm == REALM_PPV3 else cache_dir


def mode_cache_dir(cache_dir: Path, mode: str) -> Path:
    return realm_cache_dir(cache_dir, REALM_PPV3 if mode == PPV3 else REALM_PPV2)


def ppv3_cache_missing(cache_dir: Path, steam_id: Optional[str] = None) -> bool:
    """PPv3 の譜面一覧（または、PPv2 側にはある steam_id のスコア）をまだ取得していないか。"""
    v3 = realm_cache_dir(cache_dir, REALM_PPV3)
    if not (v3 / "scoresaber_ranked_maps.json").exists():
        return True
    try:
        state = json.loads((v3 / "fetch_state.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return True
    if not isinstance(state, dict) or not state.get("ranked_listed_at"):
        return True
    if not steam_id:
        return False
    name = f"scoresaber_player_scores_{steam_id}.json"
    return not (v3 / name).exists() or not state.get(f"scores_complete_at_{steam_id}")


# ── 表示する値 ────────────────────────────────────────────────────────

#: 共通の名前 → (PPv2 のフィールド, PPv3 のフィールド)
SNAPSHOT_FIELDS: dict[str, tuple[str, str]] = {
    "pp": ("scoresaber_pp", "scoresaber_v3_pp"),
    "rank_global": ("scoresaber_rank_global", "scoresaber_v3_rank_global"),
    "rank_country": ("scoresaber_rank_country", "scoresaber_v3_rank_country"),
    "average_ranked_acc": ("scoresaber_average_ranked_acc", "scoresaber_v3_average_ranked_acc"),
    "ranked_play_count": ("scoresaber_ranked_play_count", "scoresaber_v3_ranked_play_count"),
    "star_stats": ("star_stats", "scoresaber_v3_star_stats"),
}


def has_snapshot_data(snap: Any, candidate: str) -> bool:
    for name in SNAPSHOT_FIELDS:
        value = snapshot_value(snap, name, candidate)
        if (bool(value) if name == "star_stats" else value is not None):
            return True
    return False


def snapshot_field(name: str, mode: str) -> str:
    """snapshot の共通の名前（pp・rank_global など）を、mode のフィールド名にする。"""
    v2, v3 = SNAPSHOT_FIELDS[name]
    return v3 if mode == PPV3 else v2


def snapshot_value(snap: Any, name: str, mode: str) -> Any:
    """snap から mode の値を返す。PPv3 の値が無いときは None（PPv2 の値で代用しない）。★統計は空リスト。"""
    value = getattr(snap, snapshot_field(name, mode), None)
    return (value or []) if name == "star_stats" else value


#: PPv3 の取得状態（Snapshot.scoresaber_v3_fetch_status）の表示。ok は表示しない
_STATUS_TEXTS: dict[Optional[str], tuple[str, str]] = {
    "partial": ("Partially fetched", "一部未取得"),
    "failed": ("Fetch failed", "取得失敗"),
    "skipped": ("Fetching disabled", "取得OFF"),
    "missing_id": ("Cannot fetch (missing ID)", "取得不可（IDなし）"),
    None: ("Not recorded in this snapshot", "このスナップショットには記録なし"),
}


def ppv3_status_text(snap: Any) -> Optional[tuple[str, str]]:
    """PPv3 の値がそろっていない理由（英語, 日本語）。すべて取得できていれば None。"""
    status = getattr(snap, "scoresaber_v3_fetch_status", None)
    return None if status == "ok" else _STATUS_TEXTS.get(status, _STATUS_TEXTS[None])


# ── v2 → v1 の変換 ────────────────────────────────────────────────────

def _dict(value: Any) -> dict:
    return value if isinstance(value, dict) else {}


def leaderboard_to_v1(lb: dict) -> dict:
    """v2 の leaderboard（realm 付き）を v1 の leaderboard の形にする。

    v2 に無い maxPP は入れない。maxScore は v1 の maxScore と同じ値（legacyMaxScore は使用しない）。
    """
    song = _dict(lb.get("map"))
    diff = _dict(lb.get("difficulty"))
    realm = _dict(lb.get("realm"))
    status = realm.get("leaderboardStatus")
    return {
        "id": lb.get("id"),
        "songHash": song.get("hash"),
        "songName": song.get("songName"),
        "songSubName": song.get("songSubName"),
        "songAuthorName": song.get("songAuthorName"),
        "levelAuthorName": song.get("levelAuthorName"),
        "difficulty": {
            "leaderboardId": diff.get("id", lb.get("id")),
            "difficulty": diff.get("difficulty"),
            "gameMode": diff.get("gameMode"),
            "difficultyRaw": diff.get("rawDifficulty"),
        },
        "maxScore": lb.get("maxScore"),
        "createdDate": lb.get("createdAt"),
        "rankedDate": realm.get("rankedAt"),
        "qualifiedDate": realm.get("qualifiedAt"),
        "lovedDate": realm.get("lovedAt"),
        "ranked": status == "RANKED",
        "qualified": status == "QUALIFIED",
        "loved": status == "LOVED",
        "stars": realm.get("stars"),
        "plays": lb.get("totalScores"),
        "dailyPlays": lb.get("dailyScores"),
        "positiveModifiers": realm.get("positiveModifiers"),
        "coverImage": song.get("coverUrl"),
    }


def player_score_to_v1(item: dict) -> dict:
    """v2 のプレイヤースコア 1 件を v1 の playerScores の要素の形にする。"""
    score = _dict(item.get("score"))
    device = _dict(score.get("device"))
    mods = score.get("mods")
    return {
        "score": {
            "id": score.get("id"),
            "rank": score.get("rank"),
            "baseScore": score.get("unmodifiedScore"),
            "modifiedScore": score.get("modifiedScore"),
            "pp": score.get("pp"),
            "weight": score.get("weight"),
            "modifiers": ",".join(str(m) for m in mods) if isinstance(mods, list) else "",
            "badCuts": score.get("badCuts"),
            "missedNotes": score.get("missedNotes"),
            "maxCombo": score.get("maxCombo"),
            "fullCombo": score.get("fullCombo"),
            "timeSet": score.get("createdAt"),
            "hasReplay": score.get("hasReplay"),
            "deviceHmd": device.get("hmd"),
            "deviceControllerLeft": device.get("controllerLeft"),
            "deviceControllerRight": device.get("controllerRight"),
        },
        "leaderboard": leaderboard_to_v1(_dict(item.get("leaderboard"))),
    }


def _check_realm(lb: dict) -> None:
    realm_id = _dict(lb.get("realm")).get("realmId")
    if realm_id != REALM_PPV3:
        # PPv2 の値を PPv3 のキャッシュに保存しない
        raise ValueError(f"ScoreSaber v2 API returned realm {realm_id!r} instead of {REALM_PPV3}")


def _is_ppv3_ranked(lb: dict) -> bool:
    """スコア一覧の譜面が PPv3 のランク譜面か。ランク外の譜面（realm 1・UNRANKED などで返る）は False。

    ランク譜面なのに realm 2 以外で返ったとき・状態が分からないときは、PPv2 の値を保存しないよう例外にする。
    """
    realm = _dict(lb.get("realm"))
    status = realm.get("leaderboardStatus")
    if realm.get("realmId") is not None and isinstance(status, str) and status and status != "RANKED":
        return False
    _check_realm(lb)
    return True


def _metadata_to_v1(payload: dict) -> dict:
    meta = _dict(payload.get("metadata"))
    return {"total": meta.get("totalItems"), "page": meta.get("page"), "itemsPerPage": meta.get("itemsPerPage")}


def leaderboards_page_to_v1(payload: Any) -> dict:
    items = _dict(payload).get("data")
    if not isinstance(items, list):
        raise ValueError("ScoreSaber v2 leaderboards: invalid response")
    for lb in items:
        _check_realm(_dict(lb))
    return {"leaderboards": [leaderboard_to_v1(lb) for lb in items], "metadata": _metadata_to_v1(payload)}


def player_scores_page_to_v1(payload: Any) -> dict:
    """スコア一覧の 1 ページを変換する。v2 API は全譜面のスコアを返すため、ランク外の譜面は playerScores に入れない。

    rawScores は読み飛ばす前の全件（timeSet と pp だけ）。playerScores は 0 件でも、一覧の終わりとは限らない。
    """
    items = _dict(payload).get("data")
    if not isinstance(items, list):
        raise ValueError("ScoreSaber v2 player scores: invalid response")
    converted = [player_score_to_v1(item) for item in map(_dict, items) if _is_ppv3_ranked(_dict(item.get("leaderboard")))]
    # ページの終わりと timeSet の判定には、読み飛ばす前の一覧を使用する
    raw = [{"score": {"timeSet": s.get("createdAt"), "pp": s.get("pp")}}
           for s in (_dict(_dict(item).get("score")) for item in items)]
    return {"playerScores": converted, "rawScores": raw, "metadata": _metadata_to_v1(payload)}


class _V1Response:
    """v2 の応答を、json() だけ v1 の形に変換して返す。"""

    def __init__(self, resp: Any, convert: Callable[[Any], dict]) -> None:
        self._resp = resp
        self._convert = convert

    def __getattr__(self, name: str) -> Any:
        return getattr(self._resp, name)

    def json(self, **kwargs: Any) -> dict:
        return self._convert(self._resp.json(**kwargs))


class PPv3Session:
    """v1 の URL への get() を、v2 API（realmId=2）への get() に置き換えるセッション。

    collector/scoresaber.py の取得処理（差分取得・再開・全件取得）を PPv3 でもそのまま使用するためのもの。
    対応するのは譜面一覧（全件）とプレイヤースコアの 2 つで、それ以外の URL は誤って PPv2 を取らないよう例外にする。
    """

    def __init__(self, session: Any) -> None:
        self.raw = session

    def get(self, url: str, params: Optional[dict] = None, **kwargs: Any) -> _V1Response:
        params = dict(params or {})
        match = _V1_LEADERBOARDS.match(url)
        if match:
            v2_params = {
                "realmId": str(REALM_PPV3),
                "status": "RANKED",
                "limit": "100",
                "page": str(params.get("page", "1")),
                # rankedAt は約 300 件が null で並びが定まらない。毎回全件を読むので、値が必ずある createdAt で並べる
                "sortBy": "createdAt",
                "sortDirection": "desc",
            }
            resp = self.raw.get(f"{match.group(1)}/api/v2/leaderboards", params=v2_params, **kwargs)
            return _V1Response(resp, leaderboards_page_to_v1)
        match = _V1_PLAYER_SCORES.match(url)
        if match:
            v2_params = {"realmId": str(REALM_PPV3)}
            for key in ("page", "limit", "sort", "leaderboardId"):
                if params.get(key) is not None:
                    v2_params[key] = str(params[key])
            resp = self.raw.get(f"{match.group(1)}/api/v2/players/{match.group(2)}/scores", params=v2_params, **kwargs)
            return _V1Response(resp, player_scores_page_to_v1)
        raise ValueError(f"PPv3 (v2 API) is not supported for {url}")


def realm_session(session: Any, realm: int) -> Any:
    """realm の API を読むセッション。PPv2 は session そのもの。"""
    if realm != REALM_PPV3 or isinstance(session, PPv3Session):
        return session
    return PPv3Session(session)
