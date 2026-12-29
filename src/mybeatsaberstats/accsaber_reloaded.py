from __future__ import annotations

import json
import time
import threading
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional, Tuple
from weakref import WeakKeyDictionary

import requests

from .api_error_log import log_api_failure
from .beatsaver_cache import BEATSAVER_API_BASE
from .snapshot import BASE_DIR
from .http_client import make_session
from .fileio import atomic_write_bytes, atomic_write_text, mark_now, recently_marked

BASE_URL = "https://api.accsaberreloaded.com/v1"

# AccSaber Reloaded カテゴリ UUID（/v1/categories で確認済み）
CATEGORY_IDS: Dict[str, str] = {
    "overall":  "b0000000-0000-0000-0000-000000000005",
    "true":     "b0000000-0000-0000-0000-000000000001",
    "standard": "b0000000-0000-0000-0000-000000000002",
    "tech":     "b0000000-0000-0000-0000-000000000003",
}

# overall は maps エンドポイントでは集計しない（true+standard+tech の合計で算出）
_MAP_COUNT_CATEGORY_IDS: Dict[str, str] = {k: v for k, v in CATEGORY_IDS.items() if k != "overall"}

# AccSaber Reloaded は個人運営の小規模サービスなので、リクエスト回数を最小限にしたい。
# API は size=200 まで受け付ける（マイルストーン取得で実績あり）ため、
# 50 → 200 に引き上げてページング回数を約 1/4 に削減する。
_PAGE_SIZE = 200

#: 想定外の応答（last が常に false など）で無限にページを取り続けないための保険。
#: 正常系を打ち切ってしまわないよう、実データより十分大きく取る。
#: _PAGE_SIZE=200 なので 500 ページ = 10 万件相当で、リーダーボードの全プレイヤー数や
#: 全譜面数を大きく上回る。ここに到達するのは API 異常時だけ。
_MAX_PAGES_GUARD = 500

_MAP_COUNTS_CACHE_FILE: Path = BASE_DIR / "cache" / "accsaber_reloaded_map_counts.json"

# AccSaber Reloaded 全マップデータのキャッシュファイル
_ALL_MAPS_CACHE_FILE: Path = BASE_DIR / "cache" / "accsaber_reloaded_maps.json"


def _is_rate_limited(resp: requests.Response, api_name: str, detail: str) -> bool:
    """レート制限を受けたレスポンスか判定し、そうならログに残す。

    http_client が Retry-After に従ってリトライした上でなお 429 の場合にここへ来る。
    黙って打ち切ると欠損に気付けないため、明示的に記録する。
    """
    if getattr(resp, "status_code", None) != 429:
        return False
    log_api_failure(
        "accsaber_reloaded",
        api_name,
        f"rate limited (HTTP 429) after retries: {detail} / "
        "取得を中断しました。しばらく時間を置いて再試行してください。",
    )
    print(f"AccSaber APIのレート制限に達しました。取得を中断します: {detail}")
    return True


def is_pending_difficulty(diff: dict) -> bool:
    """AccSaber Reloaded difficulty が pending 扱いかを返す。"""
    if not isinstance(diff, dict):
        return False

    status = str(diff.get("status") or "").upper()
    if status in {"QUEUE", "PENDING"}:
        return True
    return False


def is_active_difficulty(diff: dict) -> bool:
    """AccSaber Reloaded difficulty が有効譜面かを返す。

    新 API では difficulty.active が省略されることがあるため、
    active が無い場合は status から判定する。
    """
    if not isinstance(diff, dict):
        return False

    active = diff.get("active")
    if isinstance(active, bool):
        return active

    status = str(diff.get("status") or "").upper()
    if status in {"RANKED", "APPROVED", "PASSED"}:
        return True
    if status in {"QUEUE", "PENDING"}:
        return False

    return active is not None and bool(active)


def _count_non_pending_map_counts(all_maps: List[Dict]) -> Dict[str, int]:
    """全マップ一覧から pending を除いたカテゴリ別譜面数を返す。"""
    uuid_to_cat: Dict[str, str] = {v: k for k, v in _MAP_COUNT_CATEGORY_IDS.items()}
    counts: Dict[str, int] = {cat: 0 for cat in _MAP_COUNT_CATEGORY_IDS}

    for song in all_maps:
        if not isinstance(song, dict):
            continue
        for diff in song.get("difficulties", []):
            if not isinstance(diff, dict):
                continue
            if not is_active_difficulty(diff):
                continue
            if is_pending_difficulty(diff):
                continue
            cat = uuid_to_cat.get(diff.get("categoryId", ""))
            if cat:
                counts[cat] += 1

    overall_parts = [counts[k] for k in ("true", "standard", "tech") if counts.get(k, 0) > 0]
    if overall_parts:
        counts["overall"] = sum(overall_parts)
    return counts


def _load_map_counts_file_cache() -> Dict[str, Dict]:
    """ファイルキャッシュから前回の総譜面数を読み込む。"""
    payload = _load_map_counts_cache_payload()
    if not isinstance(payload, dict):
        return {}

    result: Dict[str, Dict] = {}
    for k in ("true", "standard", "tech"):
        entry = payload.get(k)
        if isinstance(entry, dict):
            count = entry.get("count")
            if isinstance(count, (int, float)) and count > 0:
                result[k] = {"count": int(count)}
    return result


def _load_map_counts_cache_payload() -> Dict:
    """総譜面数キャッシュの生データを返す。"""
    try:
        data = json.loads(_MAP_COUNTS_CACHE_FILE.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return data
    except Exception:  # noqa: BLE001
        pass
    return {}


def _save_map_counts_file_cache(per_cat: Dict[str, Dict]) -> None:
    """総譜面数をファイルキャッシュに保存する。"""
    try:
        now_z = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        data: Dict = {"fetched_at": now_z}
        data.update(per_cat)
        _MAP_COUNTS_CACHE_FILE.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_text(_MAP_COUNTS_CACHE_FILE, 
            json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8"
        )
    except Exception:  # noqa: BLE001
        pass


def _save_map_counts_from_all_maps(all_maps: List[Dict], *, never_lower: bool = False) -> None:
    """全マップ一覧から総譜面数キャッシュを同期更新する。

    never_lower: True なら、カテゴリごとに前回の値より下げない（途中までしか読めなかった全件取得の保存用）。
    """
    raw_counts = {
        k: v
        for k, v in _count_non_pending_map_counts(all_maps).items()
        if k != "overall"
    }
    if never_lower:
        for cat, entry in _load_map_counts_file_cache().items():
            raw_counts[cat] = max(raw_counts.get(cat, 0), int(entry["count"]))
    per_cat: Dict[str, Dict] = {
        cat: {"count": cnt}
        for cat, cnt in raw_counts.items()
        if cnt > 0
    }
    if per_cat:
        _save_map_counts_file_cache(per_cat)


def _load_all_maps_cache_payload() -> Dict:
    """全マップキャッシュの生データを返す。"""
    try:
        data = json.loads(_ALL_MAPS_CACHE_FILE.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return data
    except Exception:  # noqa: BLE001
        pass
    return {}


def _save_all_maps_cache(
    all_maps: List[Dict], fetched_at: Optional[str] = None, batches_merged_at: Optional[str] = None,
    *, mark_fetched: bool = True, counts_never_lower: bool = False,
) -> None:
    """全マップキャッシュを保存し、総譜面数キャッシュも同期する。

    fetched_at: 全件取得を最後に終えた時刻。省略すると今の時刻（全件取得を終えたとき用）。
    batches_merged_at: recent batch をここまで取り込んだ時刻（次はこれ以降の batch だけ見る）。
    mark_fetched: False で fetched_at も無いときは、fetched_at を書かない
        （全件取得を一度も終えていないまま、途中まで読めた分だけを残すとき用）。
    counts_never_lower: 総譜面数キャッシュをカテゴリごとに前回の値より下げない（同上）。
    """
    data: Dict = {}
    now_z = fetched_at or (datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ") if mark_fetched else None)
    if now_z:
        data["fetched_at"] = now_z
    data["maps"] = all_maps
    if batches_merged_at:
        data["batches_merged_at"] = batches_merged_at
    _ALL_MAPS_CACHE_FILE.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_text(_ALL_MAPS_CACHE_FILE, 
        json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    _save_map_counts_from_all_maps(all_maps, never_lower=counts_never_lower)


#: 全マップキャッシュを「新しい」とみなす時間。
#: AccSaber の譜面追加は batch 単位（数日〜週次）で、かつ batch 差分の取り込みで
#: 前進できるため、全件取得はこの間隔で十分。
_ALL_MAPS_CACHE_TTL_HOURS = 24


#: 全件取得の歯止めの記録（全マップキャッシュとは別のファイル。キャッシュが無いときも残せるように）。
_FULL_FETCH_STATE_FILE: Path = BASE_DIR / "cache" / "accsaber_reloaded_full_fetch_state.json"

#: 全件取得が totalElements に届かなかった（途中で止まった・ガードで打ち切った）後、次の全件取得まで待つ時間。
#: ranked_sync.py の MISMATCH_RETRY_HOURS（総数が食い違った 1 回目の後 24 時間）と同じ考え方で 24 時間。
#: AccSaber の全件取得は /maps/difficulties/all 1 回＋ /maps/difficulties 4 ページの約 5 リクエスト
#: （logs/api_requests.log、2026-11 の Snapshot）で、24 時間ごとの通常の全件取得と同じ間隔・同じ負荷になる。
#: ranked_sync.py の「同じ総数で 2 回続いたら 14 日」は入れない。AccSaber では全件取得が
#: ランクから外れた譜面や status の変化を拾う唯一の経路で、14 日止めると通常（24 時間）より古くなるため。
_FULL_FETCH_INCOMPLETE_BACKOFF_HOURS = 24
#: 全件取得が例外で失敗した後、次の全件取得まで待つ時間。
#: ranked_sync.py の ATTEMPT_BACKOFF_HOURS（失敗直後 1 時間）と同じ。Snapshot を続けて取るたびに
#: 失敗する全件取得を繰り返さないため（待つ間は batch の取り込みだけ行う）。
_FULL_FETCH_FAILURE_BACKOFF_HOURS = 1


def _load_full_fetch_state() -> Dict:
    try:
        data = json.loads(_FULL_FETCH_STATE_FILE.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return data
    except Exception:  # noqa: BLE001
        pass
    return {}


def _save_full_fetch_state(data: Dict) -> None:
    try:
        _FULL_FETCH_STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_text(
            _FULL_FETCH_STATE_FILE, json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8"
        )
    except Exception:  # noqa: BLE001
        pass


def _record_full_fetch_result(
    status: str, expected_total: Optional[int] = None, read_count: Optional[int] = None,
) -> None:
    """全件取得の結果を記録する。status = "complete" / "incomplete" / "failed"。"""
    if status == "complete":
        if _load_full_fetch_state():
            _save_full_fetch_state({})
        return
    data: Dict = {
        "status": status,
        "attempted_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    if expected_total is not None:
        data["expected_total"] = expected_total
    if read_count is not None:
        data["read_count"] = read_count
    _save_full_fetch_state(data)


def _is_full_fetch_backed_off() -> bool:
    """直前の全件取得が未完了・失敗で、まだ待つ時間の中か。"""
    data = _load_full_fetch_state()
    status = data.get("status")
    if status == "incomplete":
        wait_hours = _FULL_FETCH_INCOMPLETE_BACKOFF_HOURS
    elif status == "failed":
        wait_hours = _FULL_FETCH_FAILURE_BACKOFF_HOURS
    else:
        return False
    attempted_at = _parse_utc_timestamp(data.get("attempted_at"))
    if attempted_at is None:
        return False
    age_hours = (datetime.now(timezone.utc) - attempted_at).total_seconds() / 3600.0
    return 0 <= age_hours < wait_hours


def _song_key(song: Dict) -> str:
    return str(song.get("id") or song.get("mapId") or song.get("beatsaverCode") or "").strip()


def _merge_difficulties(cached: object, fresh: object) -> List[Dict]:
    """前回の難易度に今回読めた難易度を重ねる（id が同じものは今回の内容。今回読めなかった難易度は前回のまま）。"""
    out: List[Dict] = []
    index: Dict[str, int] = {}
    for diff in list(cached if isinstance(cached, list) else []) + list(fresh if isinstance(fresh, list) else []):
        if not isinstance(diff, dict):
            continue
        diff_key = str(diff.get("id") or "").strip()
        if diff_key and diff_key in index:
            out[index[diff_key]] = diff
            continue
        if diff_key:
            index[diff_key] = len(out)
        out.append(diff)
    return out


def _merge_partial_full_fetch(partial_maps: List[Dict], keep_new_songs: bool = True) -> List[Dict]:
    """途中まで読めた全件取得の結果を、前回のキャッシュに足す。

    読めた譜面は新しい内容で置き換え、読めなかった譜面は前回のまま残す
    （途中で止まった取得では、ランクから外れたかどうかを判断できないので消さない）。
    全件取得は難易度単位のページングなので、途中で止まると 1 つの曲の難易度が一部しか読めていないことがある。
    - 前回のキャッシュにある曲：難易度は id ごとに重ね、今回読めなかった難易度は前回のまま残す
      （一部の難易度だけの曲で上書きしない）。
    - 前回のキャッシュに無い曲：
      - 途中で止まった回（last まで読めなかった。keep_new_songs=False）は保存しない（次の全件取得・batch の
        取り込みで入る）。難易度の一覧は曲ごとに並んでいるとは限らず（sort を指定していない）、1 つの曲の難易度が
        離れたページにあることがあるので、最後に読めたページの曲だけを除いても、難易度の欠けた曲が残る。
      - last まで読めたが件数が totalElements に届かなかった回（keep_new_songs=True）は、今までどおり足す
        （全ページは読んでいる。欠けた難易度があっても、次の全件取得で id ごとに重ねて埋まる）。
    """
    payload = _load_all_maps_cache_payload()
    cached_maps = payload.get("maps") if isinstance(payload, dict) else None
    if not isinstance(cached_maps, list):
        cached_maps = []
    merged: Dict[str, Dict] = {}
    ordered: List[str] = []
    for song in cached_maps:
        if not isinstance(song, dict):
            continue
        key = _song_key(song)
        if not key:
            continue
        if key not in merged:
            ordered.append(key)
        merged[key] = song
    skipped: List[str] = []
    for song in partial_maps:
        if not isinstance(song, dict):
            continue
        key = _song_key(song)
        if not key:
            continue
        previous = merged.get(key)
        if previous is None:
            if not keep_new_songs:
                skipped.append(key)
                continue
            ordered.append(key)
            merged[key] = song
            continue
        combined = dict(song)
        combined["difficulties"] = _merge_difficulties(previous.get("difficulties"), song.get("difficulties"))
        merged[key] = combined
    if skipped:
        print(f"AccSaber 全件取得: 途中で止まったため、前回のキャッシュに無い譜面 {len(skipped)} 件は、難易度が揃っていないかもしれないので保存しません")
    return [merged[key] for key in ordered]


def _is_all_maps_cache_fresh(ttl_hours: int = _ALL_MAPS_CACHE_TTL_HOURS) -> bool:
    """全マップキャッシュが TTL 内かどうかを返す。"""
    payload = _load_all_maps_cache_payload()
    if not isinstance(payload, dict):
        return False
    if not isinstance(payload.get("maps"), list) or not payload["maps"]:
        return False
    fetched_at = _parse_utc_timestamp(payload.get("fetched_at"))
    if fetched_at is None:
        return False
    age_hours = (datetime.now(timezone.utc) - fetched_at).total_seconds() / 3600.0
    return 0 <= age_hours < ttl_hours


def _parse_utc_timestamp(value: object) -> Optional[datetime]:
    if not isinstance(value, str) or not value:
        return None
    try:
        normalized = value[:-1] + "+00:00" if value.endswith("Z") else value
        return datetime.fromisoformat(normalized).astimezone(timezone.utc)
    except ValueError:
        return None


def _count_non_pending_batch_difficulties(difficulties: List[Dict]) -> Dict[str, int]:
    """batch difficulties から pending を除いたカテゴリ別譜面数を返す。"""
    uuid_to_cat: Dict[str, str] = {v: k for k, v in _MAP_COUNT_CATEGORY_IDS.items()}
    counts: Dict[str, int] = {cat: 0 for cat in _MAP_COUNT_CATEGORY_IDS}

    for diff in difficulties:
        if not isinstance(diff, dict):
            continue
        if not is_active_difficulty(diff):
            continue
        if is_pending_difficulty(diff):
            continue
        cat = uuid_to_cat.get(str(diff.get("categoryId") or ""))
        if cat:
            counts[cat] += 1
    return counts


def _fetch_batch_count_deltas_since(
    since: datetime,
    session: requests.Session,
) -> Dict[str, int]:
    """指定日時以後に公開された batch の譜面数差分を返す。"""
    counts: Dict[str, int] = {cat: 0 for cat in _MAP_COUNT_CATEGORY_IDS}
    page = 0
    page_size = 20

    while True:
        resp = session.get(
            f"{BASE_URL}/batches",
            params={"page": page, "size": page_size},
            timeout=30,
        )
        resp.raise_for_status()
        data = resp.json()
        content = data.get("content", [])
        if not isinstance(content, list) or not content:
            break

        reached_older_batch = False
        for batch in content:
            if not isinstance(batch, dict):
                continue
            released_at = _parse_utc_timestamp(batch.get("releasedAt") or batch.get("createdAt"))
            if released_at is not None and released_at <= since:
                reached_older_batch = True
                continue

            diff_counts = _count_non_pending_batch_difficulties(batch.get("difficulties", []))
            for cat, value in diff_counts.items():
                counts[cat] += value

        if reached_older_batch or data.get("last", True):
            break
        if page >= _MAX_PAGES_GUARD:
            # 応答が終端を示さない場合でも暴走しないよう打ち切る
            break
        page += 1

    return counts


def _iter_recent_batches_since(
    since: datetime,
    session: requests.Session,
) -> List[Dict]:
    """指定日時以後に公開された batch 一覧を新しい順で返す。"""
    batches: List[Dict] = []
    page = 0
    page_size = 20

    while True:
        resp = session.get(
            f"{BASE_URL}/batches",
            params={"page": page, "size": page_size},
            timeout=30,
        )
        resp.raise_for_status()
        data = resp.json()
        content = data.get("content", [])
        if not isinstance(content, list) or not content:
            break

        reached_older_batch = False
        for batch in content:
            if not isinstance(batch, dict):
                continue
            released_at = _parse_utc_timestamp(batch.get("releasedAt") or batch.get("createdAt"))
            if released_at is not None and released_at <= since:
                reached_older_batch = True
                continue
            batches.append(batch)

        if reached_older_batch or data.get("last", True):
            break
        if page >= _MAX_PAGES_GUARD:
            # 応答が終端を示さない場合でも暴走しないよう打ち切る
            break
        page += 1

    return batches


#: セッション単位の by-code 取得キャッシュ。
#: /v1/maps が 500 を返すとき、譜面数の集計と全マップ取得の 2 系統が別々に
#: batch フォールバックへ落ちて同じコードを二重に取りに行っていたため。
_MAP_BY_CODE_CACHE: "WeakKeyDictionary[requests.Session, Dict[str, Optional[Dict]]]" = WeakKeyDictionary()
_MAP_BY_CODE_LOCK = threading.Lock()


def _fetch_map_by_code(
    beatsaver_code: str,
    session: requests.Session,
) -> Optional[Dict]:
    """map by code endpoint から full map レコードを取得する。

    同一セッション内では結果をキャッシュし、同じコードを二度取りに行かない。
    """
    code = str(beatsaver_code or "").strip()
    if not code:
        return None

    with _MAP_BY_CODE_LOCK:
        cached = _MAP_BY_CODE_CACHE.get(session, {})
        if code in cached:
            return cached[code]

    resp = session.get(f"{BASE_URL}/maps/by-code/{code}", timeout=30)
    resp.raise_for_status()
    data = resp.json()
    result = data if isinstance(data, dict) else None

    try:
        with _MAP_BY_CODE_LOCK:
            _MAP_BY_CODE_CACHE.setdefault(session, {})[code] = result
    except TypeError:
        # weakref を張れないセッション実装（テストのフェイクなど）は素通し
        pass
    return result


# recent batch の確認は、アプリを開いている間はこの間隔より頻繁にしない。
# 以前はプレイリストの読み込み・スナップショットの復元のたびに API を呼んでいた。
_RECENT_BATCH_CHECK_INTERVAL_SEC = 600.0
_recent_batch_checked_at: float = 0.0


def _merge_all_maps_with_recent_batches(
    session: requests.Session,
) -> Optional[List[Dict]]:
    """全マップキャッシュを recent batch で前進させる。"""
    global _recent_batch_checked_at
    payload = _load_all_maps_cache_payload()
    if not isinstance(payload, dict):
        return None

    cached_maps = payload.get("maps")
    fetched_at = _parse_utc_timestamp(payload.get("fetched_at"))
    if not isinstance(cached_maps, list) or fetched_at is None:
        return None
    # 前回 batch を取り込んだ時刻があれば、そこから先だけを見る
    merged_at = _parse_utc_timestamp(payload.get("batches_merged_at"))
    since = max(fetched_at, merged_at) if merged_at is not None else fetched_at

    now_mono = time.monotonic()
    if _recent_batch_checked_at and now_mono - _recent_batch_checked_at < _RECENT_BATCH_CHECK_INTERVAL_SEC:
        return cached_maps
    _recent_batch_checked_at = now_mono

    recent_batches = _iter_recent_batches_since(since, session)
    if not recent_batches:
        mark_now(_batch_check_file(), "checked_at")
        return cached_maps

    recent_codes: List[str] = []
    seen_codes: set[str] = set()
    for batch in recent_batches:
        for diff in batch.get("difficulties", []):
            if not isinstance(diff, dict):
                continue
            code = str(diff.get("beatsaverCode") or "").strip()
            if not code or code in seen_codes:
                continue
            seen_codes.add(code)
            recent_codes.append(code)

    if not recent_codes:
        mark_now(_batch_check_file(), "checked_at")
        return cached_maps

    merged_by_map_id: Dict[str, Dict] = {}
    ordered_keys: List[str] = []
    for song in cached_maps:
        if not isinstance(song, dict):
            continue
        key = str(song.get("id") or song.get("mapId") or song.get("beatsaverCode") or "").strip()
        if not key:
            continue
        if key not in merged_by_map_id:
            ordered_keys.append(key)
        merged_by_map_id[key] = song

    changed = False
    all_fetched = True
    for code in recent_codes:
        try:
            full_map = _fetch_map_by_code(code, session)
        except Exception as exc:  # noqa: BLE001
            # 1 件の失敗で、取れた分まで捨てない。取れなかった譜面は batches_merged_at を進めずに
            # 次の回に読み直させる（下の保存を参照）。
            all_fetched = False
            log_api_failure(
                "accsaber_reloaded",
                "_merge_all_maps_with_recent_batches",
                f"failed to fetch map by code beatsaverCode={code}",
                exc,
            )
            status = getattr(getattr(exc, "response", None), "status_code", None)
            if status in (429, 503):
                # レート制限中・サービス停止中（リトライを使い切った後）に残りを続けて叩かない
                break
            continue
        if not isinstance(full_map, dict):
            all_fetched = False
            continue
        key = str(full_map.get("id") or full_map.get("mapId") or full_map.get("beatsaverCode") or "").strip()
        if not key:
            continue
        if key not in merged_by_map_id:
            ordered_keys.append(key)
        if merged_by_map_id.get(key) != full_map:
            merged_by_map_id[key] = full_map
            changed = True

    merged_maps = [merged_by_map_id[key] for key in ordered_keys if key in merged_by_map_id]
    # fetched_at は「全件取得を最後に終えた時刻」で、24 時間ごとの全件取得の判定に使う。
    # batch の取り込みでは、中身が変わっても進めない（進めると全件取得が延び続ける。
    # 2026-11-09 11:39 の batch 取り込みで進み、翌 06:59 の Snapshot が全件取得を飛ばしていた）。
    prev_fetched_at = str(payload.get("fetched_at"))
    prev_merged_at = payload.get("batches_merged_at")
    prev_merged_at = str(prev_merged_at) if isinstance(prev_merged_at, str) and prev_merged_at else None
    if all_fetched:
        # 全部取り直せたときだけ、batch を取り込んだ時刻を進める。記録しないと、同じ batch の譜面を
        # 次も by-code で取り直してしまう。
        _save_all_maps_cache(
            merged_maps,
            fetched_at=prev_fetched_at,
            batches_merged_at=datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        )
    elif changed:
        # 一部失敗：取れた分の中身だけ保存し、batches_merged_at は前の値のままにする
        # （次の回に同じ batch を読み直し、失敗した譜面を取り直す）。
        _save_all_maps_cache(
            merged_maps,
            fetched_at=prev_fetched_at,
            batches_merged_at=prev_merged_at,
        )
    return merged_maps


def _batch_check_file() -> Path:
    """recent batch を最後に確認した時刻の記録（新しい batch が無いと全マップキャッシュは書き換わらないため）。"""
    return _ALL_MAPS_CACHE_FILE.with_name("accsaber_reloaded_batch_check.json")


def update_all_maps_cache_if_stale(session: Optional[requests.Session] = None) -> bool:
    """保存済みの全マップが古いときだけ、recent batch を取り込む。書き換えたら True。

    プレイリストの表示は保存済みの全マップだけを使用し、表示のたびには通信しない。通常は Snapshot の取得が
    全マップを更新する。Snapshot を取得していない間も新しい譜面が載るよう、最後の全件取得・batch の確認から
    _ALL_MAPS_CACHE_TTL_HOURS を過ぎている場合に 1 回だけ確認する。
    """
    payload = _load_all_maps_cache_payload()
    if not isinstance(payload.get("maps"), list):
        return False
    now = datetime.now(timezone.utc)
    for key in ("fetched_at", "batches_merged_at"):
        updated_at = _parse_utc_timestamp(payload.get(key))
        if updated_at is not None and (now - updated_at).total_seconds() < _ALL_MAPS_CACHE_TTL_HOURS * 3600:
            return False
    if recently_marked(_batch_check_file(), "checked_at", _ALL_MAPS_CACHE_TTL_HOURS):
        return False
    try:
        before = _ALL_MAPS_CACHE_FILE.stat()
        _merge_all_maps_with_recent_batches(session or make_session())
        after = _ALL_MAPS_CACHE_FILE.stat()
    except Exception as exc:  # noqa: BLE001
        log_api_failure("accsaber_reloaded", "update_all_maps_cache_if_stale", "recent batch check failed", exc)
        return False
    return (before.st_mtime_ns, before.st_size) != (after.st_mtime_ns, after.st_size)


def load_all_maps_with_recent_batch_fallback(
    session: Optional[requests.Session] = None,
) -> Optional[List[Dict]]:
    """全マップキャッシュを読み込み、必要なら recent batch で補完する。"""
    cached_maps = load_all_maps_from_cache()
    if cached_maps is None:
        return None
    if session is None:
        session = make_session()
    try:
        merged_maps = _merge_all_maps_with_recent_batches(session)
        if isinstance(merged_maps, list):
            return merged_maps
    except Exception as exc:  # noqa: BLE001
        log_api_failure(
            "accsaber_reloaded",
            "load_all_maps_with_recent_batch_fallback",
            "recent batch fallback failed while updating full map cache",
            exc,
        )
    return cached_maps


def _merge_file_cache_with_recent_batches(
    session: requests.Session,
) -> Optional[Dict[str, int]]:
    """/maps 失敗時に batch API から総譜面数キャッシュを前進させる。"""
    payload = _load_map_counts_cache_payload()
    if not isinstance(payload, dict):
        return None

    fetched_at = _parse_utc_timestamp(payload.get("fetched_at"))
    file_cache = _load_map_counts_file_cache()
    if fetched_at is None or not file_cache:
        return None

    counts: Dict[str, int] = {k: int(v["count"]) for k, v in file_cache.items()}
    deltas = _fetch_batch_count_deltas_since(fetched_at, session)
    if not any(value > 0 for value in deltas.values()):
        overall_parts = [counts[k] for k in ("true", "standard", "tech") if k in counts]
        if overall_parts:
            counts["overall"] = sum(overall_parts)
        return counts

    merged_per_cat: Dict[str, Dict] = {}
    for cat in _MAP_COUNT_CATEGORY_IDS:
        merged = counts.get(cat, 0) + deltas.get(cat, 0)
        if merged > 0:
            merged_per_cat[cat] = {"count": merged}
            counts[cat] = merged

    if merged_per_cat:
        _save_map_counts_file_cache(merged_per_cat)

    overall_parts = [counts[k] for k in ("true", "standard", "tech") if k in counts]
    if overall_parts:
        counts["overall"] = sum(overall_parts)
    return counts


def _fetch_song_hashes_by_difficulty_id(session: requests.Session) -> Dict[str, str]:
    """/v1/maps/difficulties/all から difficulty ID → songHash の辞書を作る。

    difficulties 系のページング API は songHash を返さないため、
    ここで取得したものを後から合成する（ranked 以外は songHash を持たない）。
    """
    resp = session.get(f"{BASE_URL}/maps/difficulties/all", timeout=60)
    resp.raise_for_status()
    data = resp.json()
    if not isinstance(data, list):
        return {}

    hashes: Dict[str, str] = {}
    for diff in data:
        if not isinstance(diff, dict):
            continue
        diff_id = str(diff.get("id") or "").strip()
        song_hash = str(diff.get("songHash") or "").strip()
        if diff_id and song_hash:
            hashes[diff_id] = song_hash
    return hashes


# map レコードへコピーする曲単位の項目（difficulty にも同じ値が入っている）
_MAP_LEVEL_FIELDS = (
    "beatsaverCode",
    "cdnCoverUrl",
    "coverUrl",
    "createdAt",
    "mapAuthor",
    "songAuthor",
    "songName",
    "songSubName",
)


class _AllMapsResult(list):
    """_fetch_all_maps_via_difficulties の戻り値。中身は map のリストで、全件を読み切れたかを持つ。

    list のまま返すので、従来どおり list として使える。
    """

    #: 1 ページ目の totalElements（無ければ None）
    expected_total: Optional[int] = None
    #: 実際に読んだ難易度の件数（id で重複を除く。status は問わない）
    read_count: int = 0
    #: last=true のページまで読んだか（ガードや空ページで止まったら False）
    reached_last: bool = True
    @property
    def complete(self) -> bool:
        """全件を読み切れたか。totalElements が無い応答では、last まで読めたかだけで決める。"""
        if not self.reached_last:
            return False
        if self.expected_total is None:
            return True
        return self.read_count >= self.expected_total


def _is_full_fetch_complete(all_maps: object) -> bool:
    """全件取得の結果が完了しているか。

    _AllMapsResult でない list（テストの差し替えなど、完了の情報を持たないもの）は、
    従来どおり完了として扱う。
    """
    if isinstance(all_maps, _AllMapsResult):
        return all_maps.complete
    return True


#: セッション単位の difficulties フォールバック結果キャッシュ。
#: /v1/maps が 500 のとき「譜面数の集計」と「全マップ取得」の 2 系統が
#: それぞれ全件クロールを走らせてしまうため、1 回分に畳む。
_ALL_MAPS_VIA_DIFF_CACHE: "WeakKeyDictionary[requests.Session, List[Dict]]" = WeakKeyDictionary()
_ALL_MAPS_VIA_DIFF_LOCK = threading.Lock()


def _fetch_all_maps_via_difficulties(
    session: requests.Session,
    on_progress=None,
) -> List[Dict]:
    """/v1/maps の代替として difficulty 一覧から map 形式のレコードを組み立てる。

    /v1/maps が 500 を返す間の回避策。難易度単位のページング API を全ページ取得し、
    mapId でまとめ直して /v1/maps と同じ {..., "difficulties": [...]} 形状にする。

    全件クロールになるため、同一セッション内では結果をキャッシュして再利用する。
    """
    with _ALL_MAPS_VIA_DIFF_LOCK:
        cached = _ALL_MAPS_VIA_DIFF_CACHE.get(session)
    if cached is not None:
        if on_progress is not None:
            on_progress(1, 1)
        return cached

    song_hashes = _fetch_song_hashes_by_difficulty_id(session)

    maps_by_id: Dict[str, Dict] = {}
    ordered_ids: List[str] = []
    page = 0
    total_pages: Optional[int] = None
    # 全件を読み切れたかの確認用（_AllMapsResult を参照）
    expected_total: Optional[int] = None
    read_keys: set = set()
    read_without_id = 0
    reached_last = False

    while True:
        resp = session.get(
            f"{BASE_URL}/maps/difficulties",
            params={"page": page, "size": _PAGE_SIZE},
            timeout=30,
        )
        resp.raise_for_status()
        data = resp.json()

        if page == 0:
            raw_total = data.get("totalElements")
            if isinstance(raw_total, (int, float)) and not isinstance(raw_total, bool):
                expected_total = int(raw_total)

        content = data.get("content", [])
        if not isinstance(content, list):
            content = []
        for diff in content:
            if not isinstance(diff, dict):
                continue
            # totalElements と比べる件数。status で絞らずに呼んでいる（AccSaber のフロントエンドは
            # getDifficulties に status:"RANKED" を渡して絞るが、ここでは渡していない）ので、
            # totalElements には応答に来る全 status が入る。実キャッシュ（2026-11-20）で見えた status は
            # RANKED 611 / QUEUE 15 / QUALIFIED 7。どれも content に来るので、全部数える。
            # mapId の無い難易度は保存できないが、応答には来ているので「読んだ」に数える
            # （数えないと、取り直しても増えないのに毎回未完了になる）。
            # ページの境目で同じ難易度が2回来ることがあるので、id で重複を除いて数える。
            diff_key = str(diff.get("id") or "").strip()
            if diff_key:
                read_keys.add(diff_key)
            else:
                read_without_id += 1
            map_id = str(diff.get("mapId") or "").strip()
            if not map_id:
                continue
            song_hash = song_hashes.get(str(diff.get("id") or ""), "")
            song = maps_by_id.get(map_id)
            if song is None:
                song = {key: diff.get(key) for key in _MAP_LEVEL_FIELDS}
                song["id"] = map_id
                song["songHash"] = song_hash
                song["difficulties"] = []
                maps_by_id[map_id] = song
                ordered_ids.append(map_id)
            elif song_hash and not song.get("songHash"):
                song["songHash"] = song_hash
            difficulties = song["difficulties"]
            if isinstance(difficulties, list):
                difficulties.append(diff)

        if total_pages is None:
            total_pages = data.get("totalPages", 1)
        if on_progress is not None:
            on_progress(page + 1, total_pages)

        if data.get("last", True):
            reached_last = True
            break
        if not content:
            # last が false なのに空のページ。この先を読んでも空が続くだけなので止める（未完了扱い）。
            break
        if page >= _MAX_PAGES_GUARD:
            # 応答が終端を示さない場合でも暴走しないよう打ち切る（未完了扱い）
            break
        page += 1

    _backfill_missing_song_hashes(maps_by_id.values(), session)

    result = _AllMapsResult(maps_by_id[map_id] for map_id in ordered_ids)
    result.expected_total = expected_total
    result.read_count = len(read_keys) + read_without_id
    result.reached_last = reached_last
    if not result.complete:
        # 途中までの結果は同じセッションで使い回さない（次の呼び出しでもう一度取らせる）
        return result
    if result:
        try:
            with _ALL_MAPS_VIA_DIFF_LOCK:
                _ALL_MAPS_VIA_DIFF_CACHE[session] = result
        except TypeError:
            # weakref を張れないセッション実装（テストのフェイクなど）は素通し
            pass
    return result


# beatsaverCode → songHash の永続キャッシュ。
# BeatSaver コードとハッシュの対応は不変なので、期限を設けず使い回せる。
_SONG_HASH_CACHE_FILE: Path = BASE_DIR / "cache" / "accsaber_reloaded_song_hash_by_code.json"
_SONG_HASH_CACHE_LOCK = threading.Lock()


def _load_song_hash_by_code() -> Dict[str, str]:
    try:
        data = json.loads(_SONG_HASH_CACHE_FILE.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return {}
    entries = data.get("entries") if isinstance(data, dict) else None
    if not isinstance(entries, dict):
        return {}
    return {
        str(code): str(song_hash)
        for code, song_hash in entries.items()
        if str(code) and str(song_hash or "")
    }


def _save_song_hash_by_code(entries: Dict[str, str]) -> None:
    payload = {
        "fetched_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "entries": entries,
    }
    try:
        _SONG_HASH_CACHE_FILE.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_text(_SONG_HASH_CACHE_FILE, json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    except Exception:  # noqa: BLE001
        pass


#: BeatSaver の一括 ID 取得が 1 リクエストで受け付ける件数。
_BEATSAVER_IDS_BATCH_SIZE = 50


def _resolve_song_hashes_via_beatsaver(
    codes: List[str],
    session: requests.Session,
) -> Dict[str, str]:
    """beatsaverCode → songHash を BeatSaver の一括 API でまとめて解決する。

    AccSaber の /v1/maps/difficulties/all は ranked 分の songHash しか返さないため、
    pending 譜面は 1 件ずつ /v1/maps/by-code を叩く必要があった（数十リクエスト）。
    beatsaverCode は BeatSaver のマップ ID なので、BeatSaver の
    /api/maps/ids/{id1,id2,...}（50 件/リクエスト）で一括解決できる。

    小規模な AccSaber ではなく BeatSaver 側へ寄せることで、
    リクエスト数を約 1/50 に減らしつつ AccSaber の負荷をほぼゼロにする。
    ranked 譜面 50 件で AccSaber の songHash と完全一致することを確認済み。
    """
    resolved: Dict[str, str] = {}
    unique = [c for c in dict.fromkeys(codes) if c]
    if not unique:
        return resolved

    for offset in range(0, len(unique), _BEATSAVER_IDS_BATCH_SIZE):
        batch = unique[offset:offset + _BEATSAVER_IDS_BATCH_SIZE]
        url = f"{BEATSAVER_API_BASE}/maps/ids/{','.join(batch)}"
        try:
            resp = session.get(url, timeout=30)
            resp.raise_for_status()
            payload = resp.json()
        except Exception as exc:  # noqa: BLE001
            log_api_failure(
                "accsaber_reloaded",
                "_resolve_song_hashes_via_beatsaver",
                f"bulk hash lookup failed codes={len(batch)}",
                exc,
            )
            continue

        if not isinstance(payload, dict):
            continue
        for code in batch:
            entry = payload.get(code) or payload.get(code.lower())
            if not isinstance(entry, dict):
                continue
            versions = entry.get("versions") or []
            song_hash = ""
            for version in versions:
                if isinstance(version, dict) and version.get("hash"):
                    song_hash = str(version["hash"]).upper()
                    break
            if song_hash:
                resolved[code] = song_hash

    return resolved


def _backfill_missing_song_hashes(songs, session: requests.Session) -> None:
    """songHash が埋まらなかった曲を maps/by-code から個別に補う。

    /v1/maps/difficulties/all は ranked 分の songHash しか返さないため、
    pending（QUEUE / QUALIFIED）の曲はここで補完しないと bplist から落ちてしまう。
    1 曲ごとの取得なので、失敗しても他の曲の処理は続行する。

    解決の優先順:

    1. 永続キャッシュ（beatsaverCode → songHash は不変なので期限なし）
    2. BeatSaver の一括 ID 取得（50 件/リクエスト）
    3. それでも埋まらない分だけ AccSaber の /v1/maps/by-code を 1 件ずつ

    AccSaber は小規模なので、まとめ取りできる BeatSaver 側へ寄せる。
    """
    with _SONG_HASH_CACHE_LOCK:
        known = _load_song_hash_by_code()

    # まずキャッシュで埋め、残った未解決コードを集める
    pending: Dict[str, List[dict]] = {}
    for song in songs:
        if song.get("songHash"):
            continue
        code = str(song.get("beatsaverCode") or "").strip()
        if not code:
            continue
        cached_hash = known.get(code)
        if cached_hash:
            song["songHash"] = cached_hash
            continue
        pending.setdefault(code, []).append(song)

    if not pending:
        return

    fetched: Dict[str, str] = {}

    # BeatSaver でまとめて解決する
    resolved = _resolve_song_hashes_via_beatsaver(list(pending), session)
    for code, song_hash in resolved.items():
        for song in pending.get(code, []):
            song["songHash"] = song_hash
        fetched[code] = song_hash

    # BeatSaver で解決できなかった分だけ AccSaber へ問い合わせる
    for code, waiting in pending.items():
        if code in fetched:
            continue
        try:
            full = _fetch_map_by_code(code, session)
        except Exception as exc:  # noqa: BLE001
            log_api_failure(
                "accsaber_reloaded",
                "_backfill_missing_song_hashes",
                f"failed to fetch songHash beatsaverCode={code}",
                exc,
            )
            continue
        if not isinstance(full, dict):
            continue
        song_hash = str(full.get("songHash") or "").strip()
        if song_hash:
            for song in waiting:
                song["songHash"] = song_hash
            fetched[code] = song_hash

    if fetched:
        with _SONG_HASH_CACHE_LOCK:
            merged = _load_song_hash_by_code()
            merged.update(fetched)
            _save_song_hash_by_code(merged)


def fetch_reloaded_map_counts(
    session: Optional[requests.Session] = None,
) -> Dict[str, int]:
    """AccSaber Reloaded の各カテゴリのランク済み難易度数を取得してキャッシュする。

    難易度一覧 (/v1/maps/difficulties) から各 difficulty の categoryId を数える。
    overall = true + standard + tech の合計で算出。
    取得失敗時はファイルキャッシュの前回値を使用。
    戻り値: {"true": N, "standard": N, "tech": N, "overall": N}

    全マップキャッシュが新しい場合はそれを数えるだけで済ませ、API は叩かない。
    """
    if session is None:
        session = make_session()

    # キャッシュが十分新しいなら、そこから数えるだけでリクエストは不要
    if _is_all_maps_cache_fresh():
        cached_maps = load_all_maps_from_cache()
        if cached_maps:
            return _count_non_pending_map_counts(cached_maps)

    try:
        if _is_full_fetch_backed_off():
            # 直前の全件取得が未完了・失敗で待つ時間の中。下の batch フォールバックで前回値から前進させる。
            raise RuntimeError("全件取得の待ち時間中のため、batch 差分で前進します")
        # /v1/maps は 500 を返し続けているため、難易度一覧から組み立てる。
        # （同一セッション内では fetch_all_maps_full と結果を共有する）
        all_maps = _fetch_all_maps_via_difficulties(session)
        if all_maps and not _is_full_fetch_complete(all_maps):
            # 途中までの件数で分母を下げない。下の batch フォールバックで前回値から前進させる。
            _record_full_fetch_result(
                "incomplete",
                getattr(all_maps, "expected_total", None),
                getattr(all_maps, "read_count", None),
            )
            raise RuntimeError(
                f"difficulties の全件取得が未完了です read={getattr(all_maps, 'read_count', None)} "
                f"totalElements={getattr(all_maps, 'expected_total', None)}"
            )
        if all_maps:
            _save_map_counts_from_all_maps(all_maps)
            return _count_non_pending_map_counts(all_maps)
        raise RuntimeError("difficulties から譜面数を取得できませんでした")

    except Exception as exc:  # noqa: BLE001
        log_api_failure(
            "accsaber_reloaded",
            "fetch_reloaded_map_counts",
            "failed to count maps via /maps/difficulties",
            exc,
        )
        try:
            batch_counts = _merge_file_cache_with_recent_batches(session)
            if batch_counts:
                return batch_counts
        except Exception as batch_exc:  # noqa: BLE001
            log_api_failure(
                "accsaber_reloaded",
                "fetch_reloaded_map_counts",
                "batch fallback failed while updating cached counts",
                batch_exc,
            )
        # API 失敗時はファイルキャッシュにフォールバック
        return get_reloaded_map_counts_from_cache()


def get_reloaded_map_counts_from_cache() -> Dict[str, int]:
    """ファイルキャッシュから AccSaber Reloaded の総譜面数を返す。API は叩かない。

    戻り値: {"true": 109, "standard": ..., "tech": ..., "overall": ...}
    存在しないカテゴリのキーは含まれない。
    """
    file_cache = _load_map_counts_file_cache()
    if file_cache:
        counts: Dict[str, int] = {k: v["count"] for k, v in file_cache.items()}
    else:
        all_maps = load_all_maps_from_cache()
        if isinstance(all_maps, list) and all_maps:
            return _count_non_pending_map_counts(all_maps)
        counts = {}

    overall_parts = [counts[k] for k in ("true", "standard", "tech") if k in counts]
    if overall_parts:
        counts["overall"] = sum(overall_parts)
    return counts


@dataclass
class AccSaberReloadedPlayer:
    player_id: str
    name: str
    country: str
    ap: float
    average_acc: float
    ranked_plays: int
    rank_global: int
    rank_country: int


#: search で名前が衝突した場合に見に行くページ数の上限。
#: これを超えたら諦めて従来の全走査へフォールバックする。
_SEARCH_MAX_PAGES = 3


#: セッション単位のプロフィールキャッシュ。同一スナップショット取得中に
#: /users/{id} を何度も叩かないようにする（名前・称号・XP で参照するため）。
_USER_PROFILE_CACHE: "WeakKeyDictionary[requests.Session, Dict[str, Optional[Dict]]]" = WeakKeyDictionary()
_USER_PROFILE_LOCK = threading.Lock()
#: /users/{id} が 404（AccSaber に登録していないプレイヤー）だった ID。API の失敗と分けるために覚える。
_USER_NOT_FOUND: "WeakKeyDictionary[requests.Session, set]" = WeakKeyDictionary()


def user_not_registered(player_id: str, session: requests.Session) -> bool:
    """このセッションで /users/{id} が 404 だった（AccSaber に登録していない）か。"""
    with _USER_PROFILE_LOCK:
        try:
            return str(player_id) in _USER_NOT_FOUND.get(session, set())
        except TypeError:
            return False


def fetch_user_profile(
    player_id: str,
    session: requests.Session,
    use_cache: bool = True,
) -> Optional[Dict]:
    """/v1/users/{id} のプロフィールを取得する。

    name / country / levelData / xpRanking などが入っている。
    リーダーボードを名前で絞り込むための名前取得にも使う。

    同じセッションでの再取得はキャッシュから返す。称号・XP・カテゴリ順位が
    それぞれこの情報を必要とするため、素直に呼ぶと同じ URL を 3 回叩いてしまう。
    """
    if not player_id:
        return None

    if use_cache:
        with _USER_PROFILE_LOCK:
            cached = _USER_PROFILE_CACHE.get(session, {})
            if player_id in cached:
                return cached[player_id]

    try:
        resp = session.get(f"{BASE_URL}/users/{player_id}", timeout=30)
        if _is_rate_limited(resp, "fetch_user_profile", f"player_id={player_id}"):
            return None
        if resp.status_code == 404:
            # 登録していないプレイヤー。API の失敗ではないので失敗の記録には残さない
            try:
                with _USER_PROFILE_LOCK:
                    _USER_NOT_FOUND.setdefault(session, set()).add(str(player_id))
            except TypeError:
                pass
            return None
        resp.raise_for_status()
        data = resp.json()
    except Exception as exc:  # noqa: BLE001
        log_api_failure("accsaber_reloaded", "fetch_user_profile", f"request failed player_id={player_id}", exc)
        return None

    profile = data if isinstance(data, dict) else None
    if use_cache and profile is not None:
        # 失敗（None）はキャッシュしない。一時的なエラーを固定化しないため。
        try:
            with _USER_PROFILE_LOCK:
                _USER_PROFILE_CACHE.setdefault(session, {})[player_id] = profile
        except TypeError:
            # weakref を張れないセッション実装（テストのフェイクなど）は素通し
            pass
    return profile


def _entry_user_id(entry: Dict) -> str:
    """リーダーボードの 1 行からプレイヤー ID を取り出す。

    カテゴリ別リーダーボードは `userId`、XP リーダーボードは `player.id`（入れ子）。
    XP 側は以前 `userId` だったが、2026-10-28 に確かめた時点では `player.id` になっていた。
    """
    user_id = entry.get("userId")
    if user_id is None:
        player = entry.get("player")
        if isinstance(player, dict):
            user_id = player.get("id")
    return str(user_id) if user_id is not None else ""


def _find_entry_by_search(
    url: str,
    player_id: str,
    player_name: str,
    session: requests.Session,
    api_name: str,
) -> Optional[Dict]:
    """リーダーボードを名前で絞り込み、該当プレイヤーの行を返す。

    リーダーボードは userId で直接引く API が無く、従来は先頭から
    全ページを走査していた（順位が低いほど大量のリクエストが必要だった）。
    `search` クエリで名前一致に絞ると、ほとんどの場合 1 リクエストで済む。

    見つからない場合は None を返し、呼び出し元は全走査へフォールバックする。
    同名プレイヤーが多いケースを考慮して数ページだけ追う。
    """
    if not player_name:
        return None

    for page in range(_SEARCH_MAX_PAGES):
        try:
            resp = session.get(
                url,
                params={"size": _PAGE_SIZE, "page": page, "search": player_name},
                timeout=30,
            )
            if _is_rate_limited(resp, api_name, f"search player_id={player_id} page={page}"):
                return None
            resp.raise_for_status()
            data = resp.json()
        except Exception as exc:  # noqa: BLE001
            log_api_failure(
                "accsaber_reloaded",
                api_name,
                f"search failed url={url} player_id={player_id} name={player_name} page={page}",
                exc,
            )
            return None

        content = data.get("content")
        if not isinstance(content, list) or not content:
            return None

        for entry in content:
            if isinstance(entry, dict) and _entry_user_id(entry) == player_id:
                return entry

        if data.get("last", True):
            return None

    return None


def _entry_to_player(player_id: str, entry: Dict) -> Optional[AccSaberReloadedPlayer]:
    """リーダーボードの 1 行を AccSaberReloadedPlayer に変換する。"""
    try:
        return AccSaberReloadedPlayer(
            player_id=player_id,
            name=str(entry.get("userName", "")),
            country=str(entry.get("country", "")),
            ap=float(entry.get("ap", 0.0)),
            average_acc=float(entry.get("averageAcc", 0.0)),
            ranked_plays=int(entry.get("rankedPlays", 0)),
            rank_global=int(entry.get("ranking", 0)),
            rank_country=int(entry.get("countryRanking", 0)),
        )
    except (TypeError, ValueError):
        return None


def _search_in_leaderboard(
    category_uuid: str,
    player_id: str,
    country: Optional[str],
    session: requests.Session,
    player_name: Optional[str] = None,
    *, raise_errors: bool = False,
) -> Optional[AccSaberReloadedPlayer]:
    """指定カテゴリのリーダーボードからプレイヤーを検索する。

    country を指定すると country クエリで国別に絞り込み、ページ数を大幅に削減できる。
    （旧 /leaderboards/{uuid}/country/{cc} は廃止され 404 になったため、
    XP ランキングと同じクエリパラメータ方式に統一している）
    見つからない場合は None を返す。
    レスポンスの `ranking` フィールドには全体順位が、`countryRanking` には国内順位が入る。

    player_name が分かっている場合は `search` クエリで名前一致に絞り込み、
    ほぼ 1 リクエストで解決する。見つからなければ従来どおり全ページを走査する
    （名前変更直後や同名プレイヤーが多い場合の保険）。
    """
    url = f"{BASE_URL}/leaderboards/{category_uuid}"

    if player_name:
        entry = _find_entry_by_search(url, player_id, player_name, session, "_search_in_leaderboard")
        if entry is not None:
            player = _entry_to_player(player_id, entry)
            if player is not None:
                return player

    params: Dict = {"size": _PAGE_SIZE}
    if country:
        params["country"] = country.upper()

    page = 0
    while True:
        try:
            resp = session.get(url, params={**params, "page": page}, timeout=30)
            if _is_rate_limited(
                resp,
                "_search_in_leaderboard",
                f"category_uuid={category_uuid} player_id={player_id} page={page}",
            ):
                if raise_errors:
                    resp.raise_for_status()
                break
            resp.raise_for_status()
            data = resp.json()
        except Exception as exc:  # noqa: BLE001
            log_api_failure("accsaber_reloaded", "_search_in_leaderboard", f"request failed url={url} category_uuid={category_uuid} player_id={player_id} country={country} page={page}", exc)
            if raise_errors:
                raise
            break

        content = data.get("content")
        if not isinstance(content, list) or not content:
            break

        for entry in content:
            if not isinstance(entry, dict):
                continue
            if _entry_user_id(entry) == player_id:
                return _entry_to_player(player_id, entry)

        # 最終ページなら終了
        if data.get("last", True):
            break
        if page >= _MAX_PAGES_GUARD:
            # 応答が終端を示さない場合でも暴走しないよう打ち切る
            break
        page += 1

    return None


def fetch_player_all_categories(
    player_id: str,
    country: Optional[str] = None,
    session: Optional[requests.Session] = None,
    *, on_warning=None,
    failed: Optional[set] = None,
) -> Dict[str, Optional[AccSaberReloadedPlayer]]:
    """指定プレイヤーの AccSaber Reloaded 全カテゴリのランク情報を取得する。

    戻り値: {"overall": ..., "true": ..., "standard": ..., "tech": ...}
    各カテゴリで見つからない / API エラーの場合は None。
    failed に set を渡すと、API エラーだったカテゴリを入れる（None でも failed に無ければ、そのカテゴリに未登録）。
    """
    if not player_id:
        return {cat: None for cat in CATEGORY_IDS}

    if session is None:
        session = make_session()

    # 名前が分かればリーダーボードを search で絞り込めるので、
    # プロフィールを 1 回だけ引いて 4 カテゴリで使い回す。
    profile = fetch_user_profile(player_id, session)
    player_name = str((profile or {}).get("name") or "")

    result: Dict[str, Optional[AccSaberReloadedPlayer]] = {}
    for category, uuid in CATEGORY_IDS.items():
        try:
            result[category] = _search_in_leaderboard(
                uuid, player_id, country, session, player_name=player_name,
                raise_errors=on_warning is not None,
            )
        except Exception as exc:  # noqa: BLE001
            if str(exc) == "SNAPSHOT_CANCELLED":
                raise
            if on_warning is not None:
                on_warning(f"AccSaber {category}: {exc}")
            if failed is not None:
                failed.add(category)
            result[category] = None

    return result


# ---------------------------------------------------------------------------
# XP ランキング
# ---------------------------------------------------------------------------

@dataclass
class AccSaberReloadedXP:
    xp: Optional[float]  # XP リーダーボードからしか取れない。プロフィールで補ったときは None
    level: int
    rank_global: Optional[int]
    rank_country: Optional[int]


def fetch_player_xp(
    player_id: str,
    country: Optional[str] = None,
    session: Optional[requests.Session] = None,
) -> Optional[AccSaberReloadedXP]:
    """プレイヤーの XP・レベル・XP ランクを取得する。

    /v1/leaderboards/xp から対象プレイヤーを探して AccSaberReloadedXP を返す。

    まず名前で `search` 絞り込みを試し、駄目なら country フィルターで全走査する。
    それでも見つからなければ、プロフィール（/v1/users/{id}）のレベルと XP 順位で補う。
    totalXp はこのリーダーボードにしか無いので、補ったときの xp は None。
    プロフィールも取れなければ None。
    """
    if not player_id:
        return None

    if session is None:
        session = make_session()

    url = f"{BASE_URL}/leaderboards/xp"

    profile = fetch_user_profile(player_id, session)
    player_name = str((profile or {}).get("name") or "")
    if player_name:
        entry = _find_entry_by_search(url, player_id, player_name, session, "fetch_player_xp")
        if entry is not None:
            try:
                return AccSaberReloadedXP(
                    xp=float(entry.get("totalXp", 0.0)),
                    level=int(entry.get("level", 0)),
                    rank_global=int(entry.get("ranking", 0)),
                    rank_country=int(entry.get("countryRanking", 0)),
                )
            except (TypeError, ValueError):
                pass

    params: Dict = {"size": _PAGE_SIZE}
    if country:
        params["country"] = country.upper()

    page = 0
    while True:
        try:
            resp = session.get(url, params={**params, "page": page}, timeout=30)
            resp.raise_for_status()
            data = resp.json()
        except Exception as exc:  # noqa: BLE001
            log_api_failure("accsaber_reloaded", "fetch_player_xp", f"request failed url={url} player_id={player_id} country={country} page={page}", exc)
            break

        content = data.get("content")
        if not isinstance(content, list) or not content:
            break

        for entry in content:
            if not isinstance(entry, dict):
                continue
            if _entry_user_id(entry) == player_id:
                try:
                    return AccSaberReloadedXP(
                        xp=float(entry.get("totalXp", 0.0)),
                        level=int(entry.get("level", 0)),
                        rank_global=int(entry.get("ranking", 0)),
                        rank_country=int(entry.get("countryRanking", 0)),
                    )
                except (TypeError, ValueError):
                    return None

        if data.get("last", True):
            break
        if page >= _MAX_PAGES_GUARD:
            # 応答が終端を示さない場合でも暴走しないよう打ち切る
            break
        page += 1

    return _xp_from_profile(profile)


def _xp_from_profile(profile: Optional[Dict]) -> Optional[AccSaberReloadedXP]:
    """XP リーダーボードで見つからないとき、プロフィールのレベルと XP 順位で補う。

    プロフィールには totalXp が無いので xp は None になる。
    """
    if not isinstance(profile, dict):
        return None
    level_data = profile.get("levelData")
    if not isinstance(level_data, dict):
        return None
    def _opt_int(value: object) -> Optional[int]:
        try:
            return int(value) if value is not None else None
        except (TypeError, ValueError):
            return None

    level = _opt_int(level_data.get("level")) or 0
    rank_global = _opt_int(profile.get("xpRanking"))
    rank_country = _opt_int(profile.get("xpCountryRanking"))
    if level <= 0:
        return None
    return AccSaberReloadedXP(xp=None, level=level, rank_global=rank_global, rank_country=rank_country)


def fetch_player_level_title(
    player_id: str,
    session: Optional[requests.Session] = None,
) -> Optional[str]:
    """プレイヤーの XP レベル称号（例: "Legend"）を返す。

    /v1/users/{id} の levelData.title を読む。取得失敗時は None。
    """
    if not player_id:
        return None
    if session is None:
        session = make_session()
    # 同一セッションで既に取得済みならキャッシュから返る（追加リクエストなし）
    data = fetch_user_profile(player_id, session)
    if data is None:
        return None
    level_data = data.get("levelData") if isinstance(data, dict) else None
    if isinstance(level_data, dict):
        title = level_data.get("title")
        if isinstance(title, str) and title:
            return title
    return None


def fetch_player_milestone_counts(
    player_id: str,
    session: Optional[requests.Session] = None,
) -> Optional[Tuple[int, int]]:
    """プレイヤーのマイルストーン達成数と総数を (completed, total) で返す。

    /v1/users/{id}/milestones を全ページ走査する。取得失敗時は None。
    """
    if not player_id:
        return None

    if session is None:
        session = make_session()

    url = f"{BASE_URL}/users/{player_id}/milestones"
    completed = 0
    total = 0
    page = 0
    while True:
        try:
            resp = session.get(url, params={"size": 200, "page": page}, timeout=30)
            resp.raise_for_status()
            data = resp.json()
        except Exception as exc:  # noqa: BLE001
            log_api_failure("accsaber_reloaded", "fetch_player_milestone_counts", f"request failed url={url} player_id={player_id} page={page}", exc)
            return None

        content = data.get("content")
        if not isinstance(content, list):
            return None
        completed += sum(1 for m in content if isinstance(m, dict) and m.get("completed"))
        try:
            total = int(data.get("totalElements", total))
        except (TypeError, ValueError):
            pass

        if data.get("last", True) or not content:
            break
        if page >= _MAX_PAGES_GUARD:
            # 応答が終端を示さない場合でも暴走しないよう打ち切る
            break
        page += 1

    if total <= 0:
        return None
    return completed, total


# ---------------------------------------------------------------------------
# キャンペーン称号バッジ
# ---------------------------------------------------------------------------

# AccSaber キャンペーン称号バッジ（値が大きいほど高位）
_TITLE_RANK: Dict[str, int] = {
    "ACC Mercenary": 1,
    "ACC Champ": 2,
    "ACC Elder": 3,
    "ACC God": 4,
    "ACC Celestial": 5,
}

_TITLE_ICON_CACHE_DIR: Path = BASE_DIR / "cache" / "accsaber_titles"


@dataclass
class AccSaberTitle:
    name: str
    icon_url: str
    item_id: str
    rank: int


def fetch_player_highest_title(
    player_id: str,
    session: Optional[requests.Session] = None,
) -> Optional[AccSaberTitle]:
    """プレイヤーのインベントリから最も高いキャンペーン称号バッジを返す。

    /v1/users/{id}/inventory の typeKey=="badge" のうち、_TITLE_RANK に
    含まれる称号で最上位のものを返す。取得失敗 / 未所持なら None。
    """
    if not player_id:
        return None
    if session is None:
        session = make_session()

    best: Optional[AccSaberTitle] = None
    page = 0
    while True:
        try:
            resp = session.get(
                f"{BASE_URL}/users/{player_id}/inventory",
                params={"page": page, "size": _PAGE_SIZE},
                timeout=30,
            )
            resp.raise_for_status()
            data = resp.json()
        except Exception as exc:  # noqa: BLE001
            log_api_failure("accsaber_reloaded", "fetch_player_highest_title", f"request failed player_id={player_id} page={page}", exc)
            break

        content = data.get("content")
        if not isinstance(content, list) or not content:
            break

        for entry in content:
            if not isinstance(entry, dict):
                continue
            item = entry.get("item")
            if not isinstance(item, dict):
                continue
            if item.get("typeKey") != "badge":
                continue
            name = str(item.get("name") or "")
            rank = _TITLE_RANK.get(name)
            if rank is None:
                continue
            if best is None or rank > best.rank:
                best = AccSaberTitle(
                    name=name,
                    icon_url=str(item.get("iconUrl") or ""),
                    item_id=str(item.get("id") or ""),
                    rank=rank,
                )

        if data.get("last", True):
            break
        if page >= _MAX_PAGES_GUARD:
            # 応答が終端を示さない場合でも暴走しないよう打ち切る
            break
        page += 1

    return best


def _title_icon_cache_path(icon_url: str) -> Optional[Path]:
    """iconUrl からローカルキャッシュのファイルパスを求める（拡張子込み）。"""
    if not icon_url:
        return None
    base = icon_url.split("?", 1)[0].rsplit("/", 1)[-1]
    if not base:
        return None
    return _TITLE_ICON_CACHE_DIR / base


def download_title_icon(
    icon_url: str,
    session: Optional[requests.Session] = None,
) -> Optional[Path]:
    """称号バッジ画像をダウンロードしてキャッシュし、ローカルパスを返す。

    既にキャッシュ済みなら再取得しない。取得失敗時は None。
    """
    path = _title_icon_cache_path(icon_url)
    if path is None:
        return None
    if path.exists() and path.stat().st_size > 0:
        return path
    if session is None:
        session = make_session()
    try:
        resp = session.get(icon_url, timeout=30)
        resp.raise_for_status()
        # 書きかけのファイルを画面側が読んで壊れた画像にならないよう、一時ファイルから置き換える
        atomic_write_bytes(path, resp.content)
        return path
    except Exception as exc:  # noqa: BLE001
        log_api_failure("accsaber_reloaded", "download_title_icon", f"download failed url={icon_url}", exc)
        return None


def get_title_icon_cache_path(icon_url: str) -> Optional[Path]:
    """ダウンロード済み称号バッジ画像のパスを返す（存在すれば）。無ければ None。"""
    path = _title_icon_cache_path(icon_url)
    if path is not None and path.exists() and path.stat().st_size > 0:
        return path
    return None


# ---------------------------------------------------------------------------
# スキルレベル
# ---------------------------------------------------------------------------

# AccSaber スキルレベル categoryCode → 内部カテゴリ名
_SKILL_CODE_TO_CAT: Dict[str, str] = {
    "overall":      "overall",
    "true_acc":     "true",
    "standard_acc": "standard",
    "tech_acc":     "tech",
}


def fetch_player_skill_levels(
    player_id: str,
    session: Optional[requests.Session] = None,
) -> Dict[str, Optional[float]]:
    """プレイヤーの AccSaber スキルレベルをカテゴリ別に取得する。

    /v1/users/{id}/skill から各カテゴリの skillLevel を読み取る。
    戻り値: {"overall": 56.6, "true": ..., "standard": ..., "tech": ...}
    取得失敗 / 未登録カテゴリは None。
    """
    result: Dict[str, Optional[float]] = {cat: None for cat in CATEGORY_IDS}
    if not player_id:
        return result

    if session is None:
        session = make_session()

    try:
        resp = session.get(f"{BASE_URL}/users/{player_id}/skill", timeout=30)
        resp.raise_for_status()
        data = resp.json()
    except Exception as exc:  # noqa: BLE001
        log_api_failure("accsaber_reloaded", "fetch_player_skill_levels", f"request failed player_id={player_id}", exc)
        return result

    skills = data.get("skills") if isinstance(data, dict) else None
    if not isinstance(skills, list):
        return result

    for entry in skills:
        if not isinstance(entry, dict):
            continue
        cat = _SKILL_CODE_TO_CAT.get(str(entry.get("categoryCode") or ""))
        if not cat:
            continue
        # None / 空文字 / 数値化できない値は未取得扱い（None）のままにする
        raw_level = entry.get("skillLevel")
        if raw_level is None or (isinstance(raw_level, str) and not raw_level.strip()):
            continue
        try:
            result[cat] = float(raw_level)
        except (TypeError, ValueError):
            result[cat] = None

    return result


# ---------------------------------------------------------------------------
# 未プレイ抽出用
# ---------------------------------------------------------------------------

# AccSaber Reloaded の difficulty 名 → Beat Saber bplist 形式の難易度名
_RL_DIFF_TO_BS: Dict[str, str] = {
    "EASY":         "Easy",
    "NORMAL":       "Normal",
    "HARD":         "Hard",
    "EXPERT":       "Expert",
    "EXPERT_PLUS":  "ExpertPlus",
}


def fetch_all_maps_full(
    session: Optional[requests.Session] = None,
    on_progress=None,
) -> List[Dict]:
    """AccSaber Reloaded の全マップ情報を全ページ取得して返す。

    戻り値: content 配列の要素をそのまま結合したリスト。
    各要素には songHash, songName, beatsaverCode, difficulties[] が含まれる。

    on_progress(current_page: int, total_pages: int) が指定されていれば各ページで呼び出す。
    RuntimeError を投げると取得を中断できる（キャンセル用）。

    取得元は /v1/maps/difficulties（難易度単位のページング API）。
    かつて使っていた /v1/maps は 2026-06-22 以降 INTERNAL_ERROR (500) を返し続けており、
    AccSaber 自身のフロントエンドも getMaps を使わず getDifficulties に移行している。
    毎回 500 を踏んでからフォールバックするのは無駄なリクエストなので、
    最初から difficulties 経由で組み立てる。
    """
    if session is None:
        session = make_session()

    return _fetch_all_maps_via_difficulties(session, on_progress)


def fetch_and_store_all_maps(session: requests.Session, on_progress=None) -> List[Dict]:
    """保存済みの全マップが無いときに全件を取得する。最後まで取得できたら保存し、次回は保存済みを使用する。"""
    all_maps = fetch_all_maps_full(session=session, on_progress=on_progress)
    if all_maps and _is_full_fetch_complete(all_maps):
        try:
            _save_all_maps_cache(all_maps)
            _record_full_fetch_result("complete")
        except OSError as exc:
            log_api_failure("accsaber_reloaded", "fetch_and_store_all_maps", "failed to save the map cache", exc)
    return all_maps


def fetch_player_scored_diff_ids(
    player_id: str,
    session: Optional[requests.Session] = None,
) -> Dict[str, set]:
    """AccSaber Reloaded でプレイヤーがスコアを持つ難易度 UUID をカテゴリ別に取得する。

    Returns:
        {"true": {uuid, ...}, "standard": {uuid, ...}, "tech": {uuid, ...}}
    空のセットも含む辞書を返す。API エラー時も同様に空辞書を返す。
    """
    if not player_id:
        return {}

    if session is None:
        session = make_session()

    _uuid_to_cat = {v: k for k, v in CATEGORY_IDS.items()}
    result: Dict[str, set] = {"true": set(), "standard": set(), "tech": set()}

    page = 0
    while True:
        try:
            resp = session.get(
                f"{BASE_URL}/users/{player_id}/scores",
                params={"page": page, "size": _PAGE_SIZE},
                timeout=30,
            )
            resp.raise_for_status()
            data = resp.json()
        except Exception as exc:  # noqa: BLE001
            log_api_failure("accsaber_reloaded", "fetch_player_scored_diff_ids", f"request failed player_id={player_id} page={page}", exc)
            break

        content = data.get("content", [])
        if not content:
            break

        for score in content:
            diff_id = score.get("mapDifficultyId")
            cat = _uuid_to_cat.get(score.get("categoryId", ""))
            if diff_id and cat and cat in result:
                result[cat].add(diff_id)

        if data.get("last", True):
            break
        if page >= _MAX_PAGES_GUARD:
            # 応答が終端を示さない場合でも暴走しないよう打ち切る
            break
        page += 1

    return result


# ──────────────────────────────────────────────────────────────────────────────
# AccSaber Reloaded 全マップデータキャッシュ
# ──────────────────────────────────────────────────────────────────────────────

def fetch_and_save_all_maps_cache(
    session: Optional[requests.Session] = None,
    on_progress=None,
) -> None:
    """AccSaber Reloaded の全マップを取得してキャッシュファイルに保存する。

    Snapshot 取得時に呼び出す。プレイリスト作成時は load_all_maps_from_cache() で読む。
    accsaber_reloaded_maps.json に以下の形式で保存する::

        {
            "fetched_at": "2026-04-07T12:00:00Z",
            "maps": [...]
        }

    キャッシュが十分新しい場合は API を叩かず、recent batch での前進だけを行う。
    AccSaber の譜面追加は batch 単位（数日〜週次）なので、毎回の全件取得は不要。
    """
    if _is_all_maps_cache_fresh() or _is_full_fetch_backed_off():
        # 新しいキャッシュがある、または直前の全件取得が未完了・失敗で待つ時間の中なので、全件取得はしない。
        # 直近の batch 差分だけ取り込んで前進させる（数リクエストで済む）。
        try:
            if session is None:
                session = make_session()
            _merge_all_maps_with_recent_batches(session)
        except Exception as exc:  # noqa: BLE001
            log_api_failure(
                "accsaber_reloaded",
                "fetch_and_save_all_maps_cache",
                "recent batch merge failed while cache was fresh",
                exc,
            )
        if on_progress is not None:
            on_progress(1, 1)
        return

    try:
        if session is None:
            session = make_session()
        all_maps = fetch_all_maps_full(session=session, on_progress=on_progress)
        if _is_full_fetch_complete(all_maps):
            _save_all_maps_cache(all_maps)
            _record_full_fetch_result("complete")
            return
        # totalElements に届かなかった：取得の完了として扱わない。読めた分は前回のキャッシュに足して
        # 保存するが、fetched_at・batches_merged_at は前の値のまま（次の回にもう一度全件を取らせる）。
        expected_total = getattr(all_maps, "expected_total", None)
        read_count = getattr(all_maps, "read_count", None)
        reached_last = getattr(all_maps, "reached_last", None)
        log_api_failure(
            "accsaber_reloaded",
            "fetch_and_save_all_maps_cache",
            f"full map fetch incomplete: read {read_count} of totalElements={expected_total} "
            f"reached_last={reached_last}; fetched_at is kept",
        )
        payload = _load_all_maps_cache_payload()
        prev_fetched_at = payload.get("fetched_at") if isinstance(payload, dict) else None
        prev_merged_at = payload.get("batches_merged_at") if isinstance(payload, dict) else None
        merged_maps = _merge_partial_full_fetch(list(all_maps), keep_new_songs=reached_last is not False)
        if merged_maps:
            _save_all_maps_cache(
                merged_maps,
                fetched_at=prev_fetched_at if isinstance(prev_fetched_at, str) and prev_fetched_at else None,
                batches_merged_at=prev_merged_at if isinstance(prev_merged_at, str) and prev_merged_at else None,
                mark_fetched=False,
                counts_never_lower=True,
            )
        # 保存の後に記録する（保存で例外が出たら failed として 1 時間後に取り直す）
        _record_full_fetch_result("incomplete", expected_total, read_count)
        # 読めなかった分は batch 差分で前進させる（失敗時と同じ）
        try:
            _merge_all_maps_with_recent_batches(session)
        except Exception as batch_exc:  # noqa: BLE001
            log_api_failure(
                "accsaber_reloaded",
                "fetch_and_save_all_maps_cache",
                "recent batch fallback failed after incomplete full map fetch",
                batch_exc,
            )
    except Exception as exc:  # noqa: BLE001
        _record_full_fetch_result("failed")
        log_api_failure("accsaber_reloaded", "fetch_and_save_all_maps_cache", f"cache refresh failed path={_ALL_MAPS_CACHE_FILE}", exc)
        try:
            if session is None:
                session = make_session()
            _merge_all_maps_with_recent_batches(session)
        except Exception as batch_exc:  # noqa: BLE001
            log_api_failure(
                "accsaber_reloaded",
                "fetch_and_save_all_maps_cache",
                "recent batch fallback failed while updating full map cache",
                batch_exc,
            )


def load_all_maps_from_cache() -> Optional[List[Dict]]:
    """accsaber_reloaded_maps.json キャッシュを読み込んで全マップリストを返す。

    ファイルが存在しないか形式が不正な場合は None を返す。
    """
    try:
        data = json.loads(_ALL_MAPS_CACHE_FILE.read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get("maps"), list):
            return data["maps"]
    except Exception:  # noqa: BLE001
        pass
    return None


# ──────────────────────────────────────────────────────────────────────────────
# AccSaber Reloaded プレイヤースコアキャッシュ
# ──────────────────────────────────────────────────────────────────────────────

def _rl_player_scores_cache_path(player_id: str) -> Path:
    return BASE_DIR / "cache" / f"accsaber_reloaded_player_scores_{player_id}.json"


def fetch_and_save_player_scores_cache(
    player_id: str,
    session: Optional[requests.Session] = None,
) -> None:
    """AccSaber Reloaded プレイヤースコアを全ページ取得してキャッシュファイルに保存する。

    Snapshot 取得時に呼び出す。プレイリスト作成時は load_player_scores_from_cache() で読む。
    """
    if not player_id:
        return
    if session is None:
        session = make_session()
    all_scores: List[Dict] = []
    try:
        page = 0
        while True:
            resp = session.get(
                f"{BASE_URL}/users/{player_id}/scores",
                params={"page": page, "size": _PAGE_SIZE},
                timeout=30,
            )
            resp.raise_for_status()
            data = resp.json()
            all_scores.extend(data.get("content", []))
            if data.get("last", True):
                break
            if page >= _MAX_PAGES_GUARD:
                # 応答が終端を示さない場合でも暴走しないよう打ち切る
                break
            page += 1
        now_z = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        cache_data = {"fetched_at": now_z, "scores": all_scores}
        path = _rl_player_scores_cache_path(player_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_text(path, json.dumps(cache_data, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:  # noqa: BLE001
        return
    try:
        sync_map_complexity_from_scores(all_scores)
    except Exception as exc:  # noqa: BLE001
        print(f"AccSaber complexity 同期: 失敗しました（{exc}）")


def sync_map_complexity_from_scores(scores: List[Dict]) -> int:
    """取ったばかりのスコアの complexity で、全マップキャッシュの complexity を書き換える（API は使わない）。

    全マップキャッシュの全件取得は 24 時間に 1 回（_ALL_MAPS_CACHE_TTL_HOURS）なので、その間のリウェイトは
    一覧に入らない。スコアは Snapshot のたびに全部取り直していて、complexity は取った時点の値になっている
    （2026-11-25 に確認：11/24 に取ったスコア 611 件は全マップキャッシュと全部一致、7 月に取った他のプレイヤーの
    スコアは 9 割以上が今の値と違う）。そこで、自分がプレイした譜面だけ先に直す。fetched_at などは変えない。
    戻り値は書き換えた難易度の数。
    """
    by_diff: Dict[str, float] = {}
    for score in scores or []:
        if not isinstance(score, dict):
            continue
        diff_id = score.get("mapDifficultyId")
        value = score.get("complexity")
        if diff_id and isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0:
            by_diff[str(diff_id)] = float(value)
    if not by_diff:
        return 0
    payload = _load_all_maps_cache_payload()
    maps = payload.get("maps") if isinstance(payload, dict) else None
    if not isinstance(maps, list):
        return 0
    changed = 0
    for song in maps:
        for diff in (song.get("difficulties") or []) if isinstance(song, dict) else []:
            if not isinstance(diff, dict):
                continue
            new_value = by_diff.get(str(diff.get("id")))
            if new_value is None:
                continue
            try:
                old_value = float(diff.get("complexity"))
            except (TypeError, ValueError):
                old_value = None
            if old_value is None or abs(old_value - new_value) > 1e-9:
                print(
                    f"AccSaber complexity 同期: {song.get('songName')} {diff.get('difficulty')} "
                    f"{diff.get('complexity')} -> {new_value}"
                )
                diff["complexity"] = new_value
                changed += 1
    if changed:
        atomic_write_text(_ALL_MAPS_CACHE_FILE, json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"AccSaber complexity 同期: 全マップキャッシュの complexity を {changed} 難易度書き換えました")
    return changed


def load_player_scores_from_cache(player_id: str) -> Optional[List[Dict]]:
    """キャッシュから AccSaber Reloaded プレイヤースコアリストを返す。なければ None。"""
    try:
        path = _rl_player_scores_cache_path(player_id)
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get("scores"), list):
            return data["scores"]
    except Exception:  # noqa: BLE001
        pass
    return None


def compute_effective_played_counts_from_cache(player_id: str) -> Dict[str, int]:
    """現在の AccSaber Reloaded 対象譜面に対する既プレイ数を cache から再計算する。

    Playlist 画面と同様に、以下のいずれかにスコアがあれば既プレイとみなす。
    - AccSaber Reloaded player scores (mapDifficultyId)
    - BeatLeader player scores (blLeaderboardId)
    - ScoreSaber player scores (ssLeaderboardId)

    戻り値は {"overall": N, "true": N, "standard": N, "tech": N}。
    全マップ cache が無い場合は空 dict を返す。
    """

    if not player_id:
        return {}

    all_maps = load_all_maps_from_cache()
    if not isinstance(all_maps, list) or not all_maps:
        return {}

    rl_scores = load_player_scores_from_cache(player_id) or []
    rl_played_diff_ids: set[str] = set()
    for score in rl_scores:
        if not isinstance(score, dict):
            continue
        diff_id = score.get("mapDifficultyId")
        try:
            ap = float(score.get("ap") or 0)
        except (TypeError, ValueError):
            ap = 0.0
        if diff_id and ap > 0:
            rl_played_diff_ids.add(str(diff_id))

    def _load_score_dict(path: Path) -> Dict[str, dict]:
        if not path.exists():
            return {}
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            scores = data.get("scores")
            return scores if isinstance(scores, dict) else {}
        except Exception:
            return {}

    bl_scores = _load_score_dict(BASE_DIR / "cache" / f"beatleader_player_scores_{player_id}.json")
    ss_scores = _load_score_dict(BASE_DIR / "cache" / f"scoresaber_player_scores_{player_id}.json")

    def _has_bl_score(leaderboard_id: str) -> bool:
        if not leaderboard_id:
            return False
        entry = bl_scores.get(str(leaderboard_id)) or {}
        try:
            return float(entry.get("pp") or 0) > 0 or int(entry.get("baseScore") or 0) > 0
        except (TypeError, ValueError):
            return False

    def _has_ss_score(leaderboard_id: str) -> bool:
        if not leaderboard_id:
            return False
        entry = ss_scores.get(str(leaderboard_id)) or {}
        score = entry.get("score") if isinstance(entry, dict) else None
        if not isinstance(score, dict):
            score = entry if isinstance(entry, dict) else {}
        try:
            return float(score.get("pp") or 0) > 0 or int(score.get("baseScore") or score.get("modifiedScore") or score.get("score") or 0) > 0
        except (TypeError, ValueError):
            return False

    uuid_to_cat = {v: k for k, v in CATEGORY_IDS.items() if k != "overall"}
    counts: Dict[str, int] = {"true": 0, "standard": 0, "tech": 0}
    seen_diff_ids: set[str] = set()

    for song in all_maps:
        if not isinstance(song, dict):
            continue
        for diff in song.get("difficulties") or []:
            if not isinstance(diff, dict):
                continue
            if not is_active_difficulty(diff):
                continue
            if is_pending_difficulty(diff):
                continue
            cat = uuid_to_cat.get(str(diff.get("categoryId") or ""))
            if not cat:
                continue

            diff_id = str(diff.get("id") or "")
            if not diff_id or diff_id in seen_diff_ids:
                continue
            seen_diff_ids.add(diff_id)

            played = (
                diff_id in rl_played_diff_ids
                or _has_bl_score(str(diff.get("blLeaderboardId") or ""))
                or _has_ss_score(str(diff.get("ssLeaderboardId") or ""))
            )
            if played:
                counts[cat] += 1

    counts["overall"] = counts.get("true", 0) + counts.get("standard", 0) + counts.get("tech", 0)
    return counts


def build_unplayed_bplist(
    all_maps: List[Dict],
    played_set: set,
    category: str,
    played_bl_ids: Optional[set] = None,
    played_ss_ids: Optional[set] = None,
    played_rl_diff_ids: Optional[set] = None,
) -> Dict:
    """プレイ済み譜面を除いた AccSaber Reloaded カテゴリのプレイリスト (bplist) を構築する。

    played_rl_diff_ids: RL スコア API から取得した difficulty UUID の集合（最高精度）。
      指定時はこれのみでプレイ済み判定し、BL/SS 照合は行わない。
    played_set: {(hash_lower, characteristic, difficulty_bs_name)} の集合。
    played_bl_ids: BeatLeader leaderboard.id の集合（blLeaderboardId と照合）。
    played_ss_ids: ScoreSaber leaderboard.id の集合（ssLeaderboardId と照合）。
    category: "true" / "standard" / "tech"

    リパブリッシュ対応の方針:
      マップが再アップロードされると BeatSaver 上のハッシュが変わり、
      BeatLeader / ScoreSaber に新しいリーダーボードが作成される。
      AccSaber Reloaded は新リーダーボードに切り替える場合があるため、
      上記 3 沿いで検出できないケースが生じる場合がある。
    """
    cat_uuid = _MAP_COUNT_CATEGORY_IDS.get(category)
    if not cat_uuid:
        return {}

    songs_dict: Dict[str, Dict] = {}  # hash → {hash, songName, difficulties:[]}

    for song in all_maps:
        song_hash = song.get("songHash", "").lower()
        if not song_hash:
            continue

        for diff in song.get("difficulties", []):
            if not is_active_difficulty(diff):
                continue
            if diff.get("categoryId") != cat_uuid:
                continue

            characteristic = diff.get("characteristic", "Standard")
            bs_diff = _RL_DIFF_TO_BS.get(diff.get("difficulty", ""))
            if not bs_diff:
                continue

            pending = is_pending_difficulty(diff)

            if played_rl_diff_ids is not None:
                # RL スコア API によるプレイ済み判定（最高精度: BL/SS 照合より優先）
                rl_diff_id = diff.get("id", "")
                if rl_diff_id and rl_diff_id in played_rl_diff_ids:
                    continue
            else:
                # フォールバック: BL/SS キャッシュによるプレイ済み推定
                # 照合優先度: blLeaderboardId > ssLeaderboardId > (hash, char, diff)
                # blLeaderboardId / ssLeaderboardId であればリパブリッシュ後のハッシュ変更にも対応できる
                bl_lb_id = diff.get("blLeaderboardId", "")
                if bl_lb_id and played_bl_ids and bl_lb_id in played_bl_ids:
                    continue
                ss_lb_id = str(diff.get("ssLeaderboardId", "") or "")
                if ss_lb_id and played_ss_ids and ss_lb_id in played_ss_ids:
                    continue
                if (song_hash, characteristic, bs_diff) in played_set:
                    continue

            if song_hash not in songs_dict:
                songs_dict[song_hash] = {
                    "hash": song_hash,
                    "songName": song.get("songName", ""),
                    "difficulties": [],
                }
            songs_dict[song_hash]["difficulties"].append(
                {"characteristic": characteristic, "name": bs_diff}
            )

    cat_label = {"true": "True", "standard": "Standard", "tech": "Tech"}.get(
        category, category.capitalize()
    )
    return {
        "playlistTitle": f"AccSaber Reloaded Unplayed - {cat_label}",
        "playlistAuthor": "MyBeatSaberStats",
        "image": "",
        "songs": list(songs_dict.values()),
    }
