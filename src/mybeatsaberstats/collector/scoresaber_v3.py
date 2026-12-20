"""ScoreSaber PPv3（realm 2）の取得と集計。スナップショット作成の PPv2 の処理の後に実行する。

譜面一覧・スコアの読み込み、途中からの再開、★別統計の集計、PP のずれの判定は PPv2 と同じ処理
（collector/scoresaber.py・collector.py）を realm=2 で使用し、キャッシュと状態ファイルはすべて
``cache/scoresaber_r2/`` に保存する。PPv2 と異なるのは次の点。
- 譜面一覧（★）は 1 日 1 回、全件を取得する（1 ページ 100 件で約 63 ページ）。日付の範囲での差分取得、
  月例リウェイトの反映（ss_reweights）、同梱データ（ranked_seed）は使用しない。
- プレイヤースコアの一覧には、ランク外の譜面のスコアも混ざって返る（絞り込む条件は無い）。ランク外の分は
  ss_realm が読み飛ばし、件数は一覧の総件数ではなくプロフィールのランク譜面のプレイ数と比べる。
- 普段は新しい順（sort=recent）の差分だけを読む。新しくランクになった譜面の古いプレイは差分に現れないため、
  キャッシュの件数がプロフィールと異なるときに、PP の高い順（sort=top）で全件を取得し直す。
- NF・NO などのスコアは PP が 0 で、一覧の後半にランク外のスコアと混ざって並ぶ。全件取得では PP ありの範囲を
  読み終えたら、キャッシュにある PP 0 のスコアを引き継ぐ。件数が合わなければ（初回を含む）続きを読む。
- プロフィールの PP とスコアの合計がずれたら、★と PP が再計算されたとみて譜面一覧とスコアを全件取得し直す。
- 一覧を最後まで読めていて件数だけがプロフィールと合わないときは、PP の合計が一致すれば★別統計を作り、警告だけを残す。
ここで失敗しても例外は出さず（キャンセルを除く）、取得できなかった項目を値なしにして errors に残す。
"""
from __future__ import annotations

import json
import math
import re
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Optional

import requests

from ..api_error_log import log_api_failure
from ..fileio import atomic_write_text
from ..http_client import retry_backoff_seconds
from ..ranked_sync import (
    load_newly_ranked_checked, save_newly_ranked_checked, star_sync_not_found_mark, star_sync_skip, stars_differ,
)
from ..snapshot import StarClearStat
from ..ss_realm import REALM_PPV3, realm_cache_dir, realm_session
from . import scoresaber as ss

PLAYER_BASIC_URL = "https://scoresaber.com/api/v2/players/{player_id}/basic"

#: 譜面一覧の取得に失敗した後、次の取得まで待つ時間
LIST_RETRY_HOURS = 1
#: 全件を取得し直しても PP・件数がプロフィールと合わなかったとき、次の全件取得まで待つ時間。
#: リレートの途中で取得した古い値を早く修正するため、短くする。
REFETCH_WAIT_HOURS = 1
_FULL_FETCH_UNTIL = datetime(2000, 1, 1)

PageProgress = Optional[Callable[[int, Optional[int]], None]]


@dataclass
class PPv3Result:
    #: ok（すべて取得）/ partial（一部を取得できなかった）/ failed（何も取得できなかった）/ skipped / missing_id
    status: str = "ok"
    errors: list[str] = field(default_factory=list)
    #: 値は表示できるが、利用者に知らせること（件数だけがプロフィールと合わない）
    warnings: list[str] = field(default_factory=list)
    pp: Optional[float] = None
    rank_global: Optional[int] = None
    rank_country: Optional[int] = None
    average_ranked_acc: Optional[float] = None
    ranked_play_count: Optional[int] = None
    #: ランク外を含む全譜面のプレイ数（スコア一覧の総件数。v1 の totalPlayCount と同じ値）。取得できなければ None
    total_play_count: Optional[int] = None
    star_stats: list[StarClearStat] = field(default_factory=list)
    name: Optional[str] = None
    country: Optional[str] = None


def cache_dir() -> Path:
    return realm_cache_dir(ss.CACHE_DIR, REALM_PPV3)


def _ranked_path() -> Path:
    return cache_dir() / "scoresaber_ranked_maps.json"


def _scores_path(player_id: str) -> Path:
    return cache_dir() / f"scoresaber_player_scores_{player_id}.json"


def _read_json(path: Path) -> dict:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        return raw if isinstance(raw, dict) else {}
    except Exception:  # noqa: BLE001
        return {}


def _state_path() -> Path:
    return cache_dir() / "fetch_state.json"


def _update_state(**updates: Any) -> None:
    """fetch_state.json（最後まで読めた日時など）を書き換える。None の項目は消す。"""
    state = _read_json(_state_path())
    for key, value in updates.items():
        if value is None:
            state.pop(key, None)
        else:
            state[key] = value
    try:
        cache_dir().mkdir(parents=True, exist_ok=True)
        atomic_write_text(_state_path(), json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception as exc:  # noqa: BLE001
        print(f"ScoreSaber PPv3: 状態ファイルを保存できませんでした（{exc}）")


def _now_z() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_aware(value: object) -> Optional[datetime]:
    try:
        when = datetime.fromisoformat(str(value).replace("Z", "+00:00")) if value else None
    except ValueError:
        return None
    return when.replace(tzinfo=timezone.utc) if when is not None and when.tzinfo is None else when


def _rethrow_if_cancelled(exc: BaseException) -> None:
    if isinstance(exc, RuntimeError) and str(exc) == "SNAPSHOT_CANCELLED":
        raise exc


# ── プロフィール ──────────────────────────────────────────────────────

def _number(value: object, conv: Callable[[Any], Any]) -> Any:
    try:
        number = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    return conv(value) if math.isfinite(number) else None


def fetch_profile(player_id: str, session: requests.Session, result: PPv3Result) -> None:
    """PPv3 の PP・順位・平均精度・ランク譜面のプレイ数を result に入れる。取得できなければ例外を出す。"""
    url = PLAYER_BASIC_URL.format(player_id=player_id)
    resp = session.get(url, params={"realmId": str(REALM_PPV3)}, timeout=10)
    resp.raise_for_status()
    profile = resp.json()
    stats = profile.get("stats")
    if not isinstance(stats, dict):
        raise ValueError("no PPv3 stats in the response")
    if stats.get("realmId") != REALM_PPV3:
        raise ValueError(f"unexpected realm {stats.get('realmId')!r}")
    for key in ("name", "country"):
        if isinstance(profile.get(key), str):
            setattr(result, key, profile[key])
    result.pp = _number(stats.get("totalPP"), float)
    if result.pp is None:
        raise ValueError("missing totalPP")
    result.rank_global = _number(stats.get("rank"), int) or None
    result.rank_country = _number(stats.get("countryRank"), int) or None
    result.average_ranked_acc = _number(stats.get("averageAccuracy"), float)
    result.ranked_play_count = _number(stats.get("totalPlayedRankedLeaderboards"), int)


# ── 譜面一覧 ──────────────────────────────────────────────────────────

def _listing_complete(state: dict) -> bool:
    return bool(state.get("scoresaber_last_ok") and state.get("scoresaber_unresolved_total") is None)


def ranked_list_due(now: Optional[datetime] = None) -> bool:
    """譜面一覧を取得するか。1 日（PC の日付）に 1 回。前回が失敗なら LIST_RETRY_HOURS 時間後に再試行する。"""
    state = _read_json(cache_dir() / "ranked_full_traversal.json")
    attempt = _parse_aware(state.get("scoresaber"))
    if attempt is None:
        return True
    now = now or datetime.now(timezone.utc)
    if _listing_complete(state):
        return not _ranked_path().exists() or attempt.astimezone().date() != now.astimezone().date()
    return not (timedelta(0) <= now - attempt < timedelta(hours=LIST_RETRY_HOURS))


def refresh_ranked_list(session: requests.Session, progress: PageProgress = None) -> bool:
    """譜面一覧を全件取得する。一覧を最後まで読めたら True。"""
    ss._get_scoresaber_leaderboards_ranked(
        session, progress=progress, fetch_until=_FULL_FETCH_UNTIL, status={}, realm=REALM_PPV3,
    )
    ok = _listing_complete(_read_json(cache_dir() / "ranked_full_traversal.json"))
    if ok and _ranked_path().exists():
        _update_state(ranked_listed_at=_now_z())
    return ok and _ranked_path().exists()


# ── プレイヤースコア ──────────────────────────────────────────────────

_PAGE_SIZE = 100
_NEXT_REFETCH_ALL = "the next snapshot will refetch all pages."


def _score_pp(item: object) -> float:
    score = item.get("score") if isinstance(item, dict) else None
    try:
        return float((score or {}).get("pp") or 0)
    except (TypeError, ValueError):
        return 0.0


def _read_top_page(player_id: str, session: Any, page: int) -> tuple[Optional[dict], str]:
    """PP の高い順の 1 ページを読む。(v1 の形の応答, 失敗の原因)。読めなければ応答は None。"""
    url = ss.SCORESABER_PLAYER_SCORES_URL.format(player_id=player_id)
    params = {"limit": str(_PAGE_SIZE), "sort": "top", "page": str(page)}
    for attempt in range(1, ss._PAGE_FETCH_ATTEMPTS + 1):
        retry = False
        try:
            resp = session.get(url, params=params, timeout=15)
            if ss._is_rate_limited(resp, "scoresaber_v3.refetch_all_scores", f"player={player_id} page={page}"):
                return None, "HTTP 429"
            retry = resp.status_code in ss._RETRYABLE_STATUS
            resp.raise_for_status()
            return resp.json(), ""
        except Exception as exc:  # noqa: BLE001
            _rethrow_if_cancelled(exc)
            log_api_failure(
                "scoresaber", "scoresaber_v3.refetch_all_scores",
                f"request failed player={player_id} params={params} attempt={attempt}/{ss._PAGE_FETCH_ATTEMPTS}", exc,
            )
            cause = ((str(exc).splitlines() or [""])[0] or type(exc).__name__)[:160]
            retry = retry or isinstance(exc, (requests.Timeout, requests.ConnectionError))
            if not retry or attempt == ss._PAGE_FETCH_ATTEMPTS:
                return None, cause
            time.sleep(retry_backoff_seconds(attempt))
    return None, "unknown error"


def _save_scores(path: Path, scores: dict) -> None:
    if path.exists():
        ss._resave_player_scores(path, scores)
    else:
        ss._save_cached_player_scores(path, scores)


def _zero_pp_scores(cached: dict) -> dict[str, dict]:
    """キャッシュにある PP 0 のスコアのうち、今もランク譜面のもの。★は譜面一覧の値にそろえる。"""
    listed = bool(_read_json(_state_path()).get("ranked_listed_at"))
    ranked = (ss._load_cached_rank_maps(_ranked_path()) or {}) if listed else {}
    zeros: dict[str, dict] = {}
    for key, item in cached.items():
        if _score_pp(item) > 0 or (ranked and key not in ranked):
            continue
        if key in ranked:
            item = {**item, "leaderboard": {**(item.get("leaderboard") or {}), "stars": ranked[key].get("stars")}}
        zeros[key] = item
    return zeros


def refetch_all_scores(
    player_id: str, session: requests.Session, progress: PageProgress, status: dict,
    ranked_play_count: Optional[int], fresh_ids: Iterable[str] = (),
) -> bool:
    """ランク譜面のスコアを PP の高い順に取得し直す。件数が一致するか、一覧を最後まで読めたら True。

    PP ありの範囲を読み終えたら、「今回読めたスコア＋キャッシュから引き継ぐ PP 0 のスコア」の件数を確かめる。
    一致しなければ続きを読み、一致するか一覧が終わるまで続ける。キャッシュでは PP ありだったのに今回読めなかった
    スコアは、ランク外になったか PP が 0 になった可能性があるため引き継がない。
    初回が途中で止まったときは、次の回に続きのページから読む（fresh_ids は、その前の差分取得で読めたスコア）。
    status には complete（件数も一致したか）・read_ids（今回読めた leaderboard id）・api_total（ランク外を含む総件数）・
    warnings を入れる。
    """
    status["complete"] = False
    status["read_ids"] = set()
    if ranked_play_count is None:
        return False  # 比べる件数が無いと、どこまで読めばよいか・そろったかを判定できない
    path = _scores_path(player_id)
    mismatch_key = f"count_mismatch_{player_id}"
    resume_key = f"scores_resume_{player_id}"
    cached = ss._load_cached_player_scores(path) or {}
    state = _read_json(_state_path())
    listed_at = state.get("ranked_listed_at")
    resume = state.get(resume_key)
    # 譜面一覧を取得し直した後は★と PP が変わっている可能性があるため、最初から読む
    if not (isinstance(resume, dict) and cached and resume.get("listed_at") == listed_at
            and isinstance(resume.get("page"), int) and isinstance(resume.get("ids"), list)):
        resume = None
    resumable = isinstance(state.get(resume_key), dict) or not cached

    zeros = _zero_pp_scores(cached)
    read: dict[str, dict] = {}
    page = 1
    if resume is not None:
        read = {k: cached[k] for k in {*resume["ids"], *fresh_ids} if k in cached}
        page = max(1, resume["page"] - 1)  # 並びが少し動いていても読み飛ばさないよう、1 ページ重ねる
        print(f"ScoreSaber PPv3: 前回の続き（page {page}）からスコアを取得します")
    v3 = realm_session(session, REALM_PPV3)
    expected_pages = max(1, math.ceil(ranked_play_count / _PAGE_SIZE))
    api_pages: Optional[int] = None
    carried: dict[str, dict] = {}
    pp_range_read = False
    read_to_end = False
    while True:
        if progress is not None:
            progress(page, expected_pages if page <= expected_pages else api_pages)
        data, cause = _read_top_page(player_id, v3, page)
        rows = data["rawScores"] if data is not None else []
        total = None
        if data is not None:
            total = _number((data.get("metadata") or {}).get("total"), int)
            api_pages = math.ceil(total / _PAGE_SIZE) if total else api_pages
            if total or (total == 0 and not rows):
                status["api_total"] = total
            if not rows:
                cause = "empty page"
        if not rows and total == 0 and ranked_play_count == 0:
            break  # スコアが 1 件も無いプレイヤー
        if not rows:
            if read:
                _save_scores(path, {**cached, **read})
            if resumable and read:
                _update_state(**{resume_key: {"page": page, "ids": sorted(read), "listed_at": listed_at}})
            next_step = "the next snapshot will refetch only the unfetched range." if resumable else _NEXT_REFETCH_ALL
            status["read_ids"] = set(read)
            status.setdefault("warnings", []).append(
                f"ScoreSaber player scores: page {page} could not be fetched ({cause}); "
                f"using existing cache for this snapshot; {next_step}"
            )
            return False
        for item in data["playerScores"]:
            lb_id = ss._ss_item_lb_id(item)
            if lb_id is not None:
                read[lb_id] = item
        pp_range_read = pp_range_read or any(_score_pp(row) <= 0 for row in rows)
        if api_pages is not None and page >= api_pages:
            read_to_end = True
            break
        if page >= ss._MAX_PAGES_GUARD:
            break
        if pp_range_read:
            # PP ありの範囲の途中では、件数が一致してもプロフィールの件数の方が誤っている（続きがある）ため止めない
            rest = {k: item for k, item in zeros.items() if k not in read}
            if len(read) == ranked_play_count:
                break
            if len(read) + len(rest) == ranked_play_count:
                carried = rest
                break
        page += 1

    scores = {**read, **carried}
    complete = len(scores) == ranked_play_count
    if not complete and not read_to_end:
        # 全件を確かめられていないので、キャッシュからは消さない
        scores = {**cached, **read}
    _save_scores(path, scores)
    removed = sum(1 for k in cached if k not in scores)
    print(
        f"ScoreSaber PPv3: {page} ページ目まで読みました（取得 {len(read)} 件＋引き継いだ PP 0 のスコア {len(carried)} 件"
        f" / プロフィール {ranked_play_count} 件、キャッシュから消したスコア {removed} 件）"
    )
    _update_state(**{
        resume_key: None,
        mismatch_key: None if complete else {
            "total": ranked_play_count, "cached": len(scores), "at": _now_z(), "read_to_end": read_to_end,
        },
    })
    status["complete"] = complete
    status["read_ids"] = set(read)
    return complete or read_to_end


def _recent_mismatch(player_id: str, total: int, cached: int) -> Optional[dict]:
    """最近に全件を取得し直しても、同じ数だけ合わなかった記録（REFETCH_WAIT_HOURS の間は取得し直さない）。

    新しくランク譜面をプレイすると両方の件数が増えるため、件数そのものではなく差を比べる。
    """
    previous = _read_json(_state_path()).get(f"count_mismatch_{player_id}")
    previous = previous if isinstance(previous, dict) else {}
    when = _parse_aware(previous.get("at"))
    before_total, before_cached = previous.get("total"), previous.get("cached")
    recent = (
        isinstance(before_total, int) and isinstance(before_cached, int) and when is not None
        and before_total - before_cached == total - cached
        and datetime.now(timezone.utc) - when < timedelta(hours=REFETCH_WAIT_HOURS)
    )
    return previous if recent else None


def _count_mismatch(player_id: str, ranked_play_count: Optional[int]) -> str:
    """スコアの件数がプロフィールと合わないときの警告。合っていれば空。"""
    cached = len(ss._load_cached_player_scores(_scores_path(player_id)) or {})
    if cached == ranked_play_count:
        return ""
    return f"ScoreSaber player scores do not match the profile (scores: {cached}, profile: {ranked_play_count})."


def refresh_scores(
    player_id: str, session: requests.Session, progress: PageProgress = None,
    fetch_until: Optional[datetime] = None, ranked_play_count: Optional[int] = None,
) -> dict:
    """スコアを更新する。普段は差分だけ、初回とプロフィールの件数（ranked_play_count）と合わないときは全件を取得する。

    戻り値: complete（件数までそろったか。件数を取得できず判定していないときは None）、full（今回全件を読んだか）、
    readable（一覧を最後まで読めたか。件数だけが合わないときも True）、api_total（ランク外を含む総件数）、warnings。
    readable で complete が False のときは、呼び出し側が PP の合計を確かめてからスコアを使用する。
    """
    path = _scores_path(player_id)
    complete_key = f"scores_complete_at_{player_id}"
    full_requested = fetch_until is not None and fetch_until <= _FULL_FETCH_UNTIL
    had_cache = bool(ss._load_cached_player_scores(path))
    warnings: list[str] = []
    fresh_ids: Iterable[str] = ()
    status: dict
    api_total: Optional[int] = None

    def _result(complete: Optional[bool], full: bool = False, readable: bool = False) -> dict:
        return {"complete": complete, "full": full, "readable": readable, "api_total": api_total, "warnings": warnings}

    if had_cache:
        # 全件取得の前にも差分を読む（PP 0 のスコアは全件取得で引き継ぐだけなので、新しいプレイをここで反映する）
        status = {"complete": True}
        ss._get_scoresaber_player_scores(
            player_id, session, progress=progress, fetch_until=None if full_requested else fetch_until,
            status=status, realm=REALM_PPV3,
        )
        warnings += status.get("warnings") or []
        fresh_ids = status.get("read_ids") or ()
        api_total = status.get("api_total")
        if status.get("complete") is False:
            if full_requested:
                warnings[:] = [
                    re.sub(r"(?<=for this snapshot; ).+",
                           "Fetch ALL did not run; select it again to refetch all pages.", w) for w in warnings
                ]
            _update_state(**{complete_key: None})
            return _result(False)
    if ranked_play_count is None:
        # 件数を確かめられない。前回までの「最後まで読めた」の記録は変えない
        return _result(None if had_cache and not full_requested else False)

    cached = len(ss._load_cached_player_scores(path) or {})
    complete = cached == ranked_play_count and path.exists()
    readable = complete
    full = False
    status = {}
    recent = None if full_requested or complete else _recent_mismatch(player_id, ranked_play_count, cached)
    if recent is not None:
        readable = recent.get("read_to_end") is True
        print(
            f"ScoreSaber PPv3: 件数の違い（キャッシュ {cached} / プロフィール {ranked_play_count}）は確認済みのため、"
            "取得し直しません"
        )
    elif full_requested or not complete:
        print(f"ScoreSaber PPv3: スコアを全件取得します（キャッシュ {cached} 件 / プロフィール {ranked_play_count} 件）")
        readable = full = refetch_all_scores(player_id, session, progress, status, ranked_play_count, fresh_ids)
        complete = status["complete"]
        api_total = status.get("api_total", api_total)
        for message in status.get("warnings") or []:
            if full_requested:
                message = message.replace(
                    _NEXT_REFETCH_ALL, "Fetch ALL stopped; select it again to refetch the remaining pages.",
                )
            warnings.append(message)
    if not complete and not status.get("warnings"):
        warnings.append(_count_mismatch(player_id, ranked_play_count))
    updates = {complete_key: _now_z() if complete else None}
    if complete:
        updates[f"count_mismatch_{player_id}"] = None
    _update_state(**updates)
    return _result(complete, full, readable)


def sync_changed_scores(
    player_id: str, session: requests.Session, progress: PageProgress = None,
    ranked_play_count: Optional[int] = None, fresh: bool = False,
) -> dict:
    """譜面一覧とスコアで★が異なる譜面だけ、自分のスコア（pp・★）を取得し直す。

    PPv2 の sync_changed_ranked_scores と同じ目的。v2 API は leaderboardId で絞り込めるため、曲名の検索は使用しない。
    対象の数が全件のページ数を超えるときは、全件を取得し直す。
    fresh=True は今回の実行で全件を取得済みのとき。API は使用せず、キャッシュ同士の★をそろえるだけにする。
    戻り値の list_outdated は、取得したスコアの★の方が譜面一覧より新しかったか（一覧を取得した後に★が変わった）。
    """
    summary: dict = {"targets": 0, "mode": "none", "complete": True, "full": False, "warnings": [],
                     "list_outdated": False}
    path = _scores_path(player_id)
    ranked_path = _ranked_path()
    checked_path = cache_dir() / "star_sync_checked.json"
    scores = ss._load_cached_player_scores(path)
    ranked = ss._load_cached_rank_maps(ranked_path)
    if not scores or not ranked:
        return summary
    checked = load_newly_ranked_checked(checked_path, "scoresaber", player_id)
    found = {k: why for k, (_, why) in ss._ss_star_sync_targets(scores, ranked).items()}
    targets = {k: why for k, why in found.items() if fresh or not star_sync_skip(checked.get(k), why)}
    summary["targets"] = len(targets)
    if not targets:
        return summary
    print(f"ScoreSaber PPv3 ★同期: 食い違い {len(targets)} 譜面")
    refreshed: dict[str, dict] = {}
    searched: set[str] = set()
    if fresh:
        summary["mode"] = "fresh"
        searched = set(targets)
        zeros = _zero_pp_scores({k: scores[k] for k in targets})
        if zeros:
            scores.update(zeros)
            ss._resave_player_scores(path, scores)
        refreshed = {k: scores[k] for k in targets if k not in zeros}
    elif len(targets) > math.ceil(len(scores) / 100):
        summary["mode"] = "bulk"
        status: dict = {"complete": True}
        summary["complete"] = refetch_all_scores(player_id, session, progress, status, ranked_play_count)
        summary["full"] = summary["complete"]
        summary["warnings"] = list(status.get("warnings") or [])
        if summary["complete"]:
            # 取得前の対象だけでなく、新しいスコアと譜面一覧のすべての★をそろえる
            summary["list_outdated"] = sync_changed_scores(player_id, session, fresh=True)["list_outdated"]
            return summary
        scores = ss._load_cached_player_scores(path) or {}
        refreshed = {k: scores[k] for k in targets if k in scores and k in status["read_ids"]}
    else:
        summary["mode"] = "per_map"
        url = ss.SCORESABER_PLAYER_SCORES_URL.format(player_id=player_id)
        v3 = realm_session(session, REALM_PPV3)
        for i, lb_id in enumerate(sorted(targets), start=1):
            if progress is not None:
                progress(i, len(targets))
            params = {"leaderboardId": lb_id, "limit": "100", "page": "1", "sort": "top"}
            try:
                resp = v3.get(url, params=params, timeout=15)
                if ss._is_rate_limited(resp, "scoresaber_v3.sync_changed_scores", f"leaderboard={lb_id}"):
                    summary["complete"] = False
                    break
                resp.raise_for_status()
                items = resp.json()["playerScores"]
            except Exception as exc:  # noqa: BLE001
                _rethrow_if_cancelled(exc)
                log_api_failure("scoresaber", "scoresaber_v3.sync_changed_scores", f"request failed params={params}", exc)
                summary["complete"] = False
                continue
            searched.add(lb_id)
            for item in items:
                if ss._ss_item_lb_id(item) == lb_id:
                    refreshed[lb_id] = item
                    break
        if refreshed:
            scores.update(refreshed)
            ss._resave_player_scores(path, scores)

    # 取得し直したスコアの★が譜面一覧と異なる＝一覧を取得した後に★が変わった。その譜面の★だけ書き換える
    raw = _read_json(ranked_path)
    raw_lbs = raw.get("leaderboards") if isinstance(raw.get("leaderboards"), dict) else {}
    changed = False
    for lb_id, item in refreshed.items():
        stars = (item.get("leaderboard") or {}).get("stars")
        if lb_id in raw_lbs and stars_differ(raw_lbs[lb_id].get("stars"), stars):
            raw_lbs[lb_id]["stars"] = stars
            ranked[lb_id]["stars"] = stars
            changed = True
    summary["list_outdated"] = changed
    if changed:
        atomic_write_text(ranked_path, json.dumps(raw, ensure_ascii=False, indent=2), encoding="utf-8")

    remaining = {k: why for k, (_, why) in ss._ss_star_sync_targets(scores, ranked).items()}
    marks = {k: v for k, v in checked.items() if k in remaining}
    for lb_id, why in remaining.items():
        if lb_id in targets and lb_id in searched:
            marks[lb_id] = why if lb_id in refreshed else star_sync_not_found_mark(checked.get(lb_id), why)
    save_newly_ranked_checked(checked_path, "scoresaber", player_id, marks)
    return summary


# ── ★別統計 ──────────────────────────────────────────────────────────

def star_stats_from_cache(player_id: str, scores_read: bool = False) -> list[StarClearStat]:
    """PPv3 のキャッシュから★別統計を作る。

    譜面一覧・スコアのどちらかを一度も最後まで読めていないときは、途中までの値を出さず空を返す（画面では「—」）。
    scores_read=True は、今回の実行でスコアを最後まで読めたことを確かめてあるとき（件数の不一致は呼び出し側が判定する）。
    """
    state = _read_json(_state_path())
    if not state.get("ranked_listed_at") or not (scores_read or state.get(f"scores_complete_at_{player_id}")):
        return []
    return ss.collect_scoresaber_star_stats_from_cache(player_id, realm=REALM_PPV3)


def _forget_missing_caches(player_id: str) -> None:
    """キャッシュのファイルが消されていたら、「最後まで読めた」の記録も消す。"""
    updates = {}
    if not _ranked_path().exists():
        updates["ranked_listed_at"] = None
    if not _scores_path(player_id).exists():
        updates[f"scores_complete_at_{player_id}"] = None
    if updates and _state_path().exists():
        _update_state(**updates)


# ── 全体 ──────────────────────────────────────────────────────────────

def collect_ppv3(
    player_id: Optional[str],
    steam_id: str,
    session: requests.Session,
    *,
    step: Callable[[float, str], None],
    fetch_ranked_maps: bool = True,
    fetch_player: bool = True,
    fetch_star_stats: bool = True,
    fetch_until: Optional[datetime] = None,
    add_warning: Callable[[str], None] = lambda _message: None,
) -> PPv3Result:
    """PPv3 の値をまとめて取得する。step(割合 0.0-1.0, 英語の進捗文)。キャンセル以外の例外は出さない。"""
    # PP のずれの判定は PPv2 / BeatLeader と共通（collector.py からこのモジュールを読むため、ここで読み込む）
    from . import collector as c

    result = PPv3Result()
    if not fetch_player and not fetch_ranked_maps and not fetch_star_stats:
        result.status = "skipped"
        return result
    if not player_id:
        result.status = "missing_id"
        return result

    def _error(message: str) -> None:
        if message not in result.errors:
            print(message)
            result.errors.append(message)
            add_warning(message)

    def _pages(start: float, end: float, text: str) -> PageProgress:
        frac = 0.0

        def _progress(page: int, max_pages: Optional[int]) -> None:
            # 差分の後に全件を読む・途中で総ページ数が変わるときも、バーを戻さない
            nonlocal frac
            frac = max(frac, min(1.0, page / max_pages)) if max_pages else frac
            step(start + (end - start) * frac, text.format(page=f"{page}/{max_pages or '?'}"))
        return _progress

    def _cause(exc: Exception) -> str:
        return ((str(exc).splitlines() or [""])[0] or type(exc).__name__)[:160]

    _forget_missing_caches(player_id)
    list_text = "Updating ScoreSaber PPv3 ranked maps (page {page})..."
    scores_text = "Fetching ScoreSaber PPv3 player scores (page {page})..."

    if fetch_player:
        step(0.0, "Fetching ScoreSaber PPv3 player stats...")
        try:
            fetch_profile(player_id, session, result)
        except Exception as exc:  # noqa: BLE001
            _rethrow_if_cancelled(exc)
            log_api_failure("scoresaber", "scoresaber_v3.fetch_profile", f"player={player_id}", exc)
            _error(f"ScoreSaber PPv3 player stats could not be fetched ({_cause(exc)}).")

    def _refresh_list(start: float, end: float, text: str, keep_listed: bool = False) -> bool:
        ok = False
        try:
            ok = refresh_ranked_list(session, _pages(start, end, text))
        except Exception as exc:  # noqa: BLE001
            _rethrow_if_cancelled(exc)
            print(f"ScoreSaber PPv3: 譜面一覧の取得に失敗しました（{exc}）")
        if not ok:
            if not keep_listed:
                _update_state(ranked_listed_at=None)
            _error("ScoreSaber PPv3 ranked maps could not be fetched to the end.")
        return ok

    list_fetched = False
    if fetch_ranked_maps:
        if ranked_list_due():
            list_fetched = _refresh_list(0.02, 0.45, list_text)
        elif not _listing_complete(_read_json(cache_dir() / "ranked_full_traversal.json")):
            _error("ScoreSaber PPv3 ranked maps could not be fetched to the end.")
        else:
            print("ScoreSaber PPv3: 譜面一覧は本日取得済みです")

    full_scores = False
    scores_read = False  # 今回の実行で、スコアの一覧を最後まで読めたことを確かめたか
    if fetch_player:
        try:
            fetched = refresh_scores(player_id, session, _pages(0.45, 0.80, scores_text), fetch_until,
                                     result.ranked_play_count)
            full_scores = fetched["full"]
            scores_read = fetched["readable"]
            result.total_play_count = fetched["api_total"]
            count_message = _count_mismatch(player_id, result.ranked_play_count) if scores_read else ""
            for message in fetched["warnings"]:
                if message == count_message:
                    continue  # 最後に PP の合計を確かめてから、エラーか警告かを決める
                message = message.replace("ScoreSaber", "ScoreSaber PPv3 ", 1).replace("PPv3  ", "PPv3 ", 1)
                (add_warning if scores_read or fetched["complete"] is None else _error)(message)
            if fetched["complete"] is False and not fetched["warnings"]:
                _error("ScoreSaber PPv3 player scores could not be fetched to the end.")
            if fetched["complete"] is None and not result.errors:
                _error("ScoreSaber PPv3 player scores could not be verified (missing play count).")
            if scores_read and not result.errors:
                synced = sync_changed_scores(player_id, session, _pages(0.80, 0.85, scores_text),
                                             result.ranked_play_count, fresh=full_scores)
                full_scores = full_scores or synced["full"]
                if synced.get("list_outdated") and fetch_ranked_maps and not list_fetched:
                    # 本日の一覧の取得後に★が変わった。未プレイの譜面の★も古いため、一覧を取得し直してそろえる
                    list_fetched = _refresh_list(0.80, 0.83, list_text)
                    if list_fetched and synced["complete"]:
                        synced = sync_changed_scores(player_id, session, _pages(0.83, 0.85, scores_text),
                                                     result.ranked_play_count, fresh=full_scores)
                        full_scores = full_scores or synced["full"]
                if not synced["complete"]:
                    _error("ScoreSaber PPv3 player scores could not be fetched to the end.")
        except Exception as exc:  # noqa: BLE001
            _rethrow_if_cancelled(exc)
            scores_read = False
            log_api_failure("scoresaber", "scoresaber_v3.refresh_scores", f"player={player_id}", exc)
            _error(f"ScoreSaber PPv3 player scores could not be updated ({_cause(exc)}).")

    if fetch_star_stats and not result.errors:
        step(0.85, "Collecting ScoreSaber PPv3 star stats...")
        try:
            result.star_stats = star_stats_from_cache(player_id, scores_read)
            if not fetch_ranked_maps and not _read_json(_state_path()).get("ranked_listed_at"):
                # 一覧の取得が OFF で、使用できる一覧も無い。取得できたように見せない
                _error("ScoreSaber PPv3 ranked maps could not be fetched to the end.")
            if result.star_stats and result.pp is not None and fetch_player:
                _reconcile(c, player_id, steam_id, session, result, full_scores, _pages, _error,
                           None if list_fetched else _refresh_list)
        except Exception as exc:  # noqa: BLE001
            _rethrow_if_cancelled(exc)
            print(f"ScoreSaber PPv3: ★別統計の集計に失敗しました（{exc}）")
            _error(f"ScoreSaber PPv3 star stats could not be collected ({_cause(exc)}).")

    if scores_read:
        _check_score_count(c, player_id, result, _error, add_warning)
    if result.errors:
        has_value = result.pp is not None or bool(result.star_stats)
        result.status = "partial" if has_value else "failed"
    elif not fetch_player:
        result.status = "skipped"
    return result


def _check_score_count(
    c: Any, player_id: str, result: PPv3Result, error: Callable[[str], None], add_warning: Callable[[str], None],
) -> None:
    """件数がプロフィールと合わないとき、PP の合計が一致すれば警告だけを残し、一致しなければ★別統計を使用しない。

    プロフィールの件数は反映が遅れることがある。PP も一致していれば、手元のスコアはそろっているとみてよい。
    """
    message = _count_mismatch(player_id, result.ranked_play_count).replace("ScoreSaber", "ScoreSaber PPv3", 1)
    if not message:
        if not result.errors:
            # PP のずれの再取得などで、途中で消えた「最後まで読めた」の記録を戻す
            _update_state(**{f"scores_complete_at_{player_id}": _now_z(), f"count_mismatch_{player_id}": None})
        return
    stats = result.star_stats or star_stats_from_cache(player_id, scores_read=True)
    if (
        not result.errors and stats and result.pp is not None
        and abs(result.pp - c._sum_pp_contribution(stats)) < c._PP_RECONCILE_THRESHOLD
    ):
        message += " The PP totals match, so the fetched scores are used."
        print(message)
        result.warnings.append(message)
        add_warning(message)
        _update_state(**{f"scores_complete_at_{player_id}": _now_z()})
        return
    result.star_stats = []
    _update_state(**{f"scores_complete_at_{player_id}": None})
    error(message)


def _reconcile(
    c: Any, player_id: str, steam_id: str, session: requests.Session, result: PPv3Result, full_scores: bool,
    pages: Callable[[float, float, str], PageProgress], error: Callable[[str], None],
    refresh_list: Optional[Callable[[float, float, str, bool], bool]],
) -> None:
    """プロフィールの PP と★別統計の PP 合計がずれていたら、譜面一覧とスコアを全件取得し直す。

    譜面一覧は、本日取得済みでもその後に★が変わった可能性があるため取得し直す。今回の実行で取得済みのもの
    （refresh_list が None・full_scores が True）は再度取得しない。
    """
    api_pp = float(result.pp or 0.0)
    state_path = cache_dir() / "score_reconcile_state.json"
    state = c._get_service_reconcile_state("scoresaber", steam_id, path=state_path)
    local_pp = c._sum_pp_contribution(result.star_stats)
    drift = abs(api_pp - local_pp)
    print(f"ScoreSaber PPv3 PP check: profile={api_pp:.3f} local={local_pp:.3f} drift={drift:.3f}")
    if drift < c._PP_RECONCILE_THRESHOLD:
        c._clear_pp_mismatch("scoresaber", steam_id, state, path=state_path)
        return
    reason = c._pp_reconcile_skip_reason(state, api_pp, drift, wait_hours=REFETCH_WAIT_HOURS)
    if reason is not None:
        print(f"ScoreSaber PPv3 PP reconcile: スキップ（{reason}）")
        return
    complete = True
    if refresh_list is not None:
        # 失敗したときの警告は refresh_list が行う。前回の一覧は残っているため、「最後まで読めた」の記録は消さない
        complete = refresh_list(0.85, 0.92, "Reconciling ScoreSaber PPv3 ranked maps (page {page})...", True)
        if not complete:
            result.star_stats = []
    if complete:
        try:
            if not full_scores:
                complete = refetch_all_scores(
                    player_id, session, pages(0.92, 1.0, "Reconciling ScoreSaber PPv3 player scores (page {page})..."),
                    {}, result.ranked_play_count,
                )
            if complete:
                sync_changed_scores(player_id, session, fresh=True)
        except Exception as exc:  # noqa: BLE001
            _rethrow_if_cancelled(exc)
            print(f"ScoreSaber PPv3 PP reconcile: 失敗しました（{exc}）")
            complete = False
        if not complete:
            result.star_stats = []
            _update_state(**{f"scores_complete_at_{player_id}": None})
            error("ScoreSaber PPv3 PP reconcile: failed to refetch all scores.")
    new_stats = star_stats_from_cache(player_id, scores_read=True) if complete else []
    if new_stats:
        result.star_stats = new_stats
    c._record_pp_reconcile_result(
        "scoresaber", steam_id, api_pp, c._sum_pp_contribution(new_stats) if new_stats else None,
        complete=complete, path=state_path, retry_hours=REFETCH_WAIT_HOURS,
    )
