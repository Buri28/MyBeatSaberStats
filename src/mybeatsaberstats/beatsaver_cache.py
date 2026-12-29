from __future__ import annotations

import json
import math
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Dict, Iterable, Optional, Tuple

import requests

from .snapshot import BASE_DIR
from .http_client import make_session
from .api_error_log import log_api_failure
from .fileio import atomic_write_text

_CACHE_PATH = BASE_DIR / "cache" / "beatsaver_map_details.json"
_BEATSAVER_REQUEST_TIMEOUT = (3, 10)
#: /maps/hash/ が 1 リクエストで受け付けるハッシュ数の上限
_BEATSAVER_HASH_BATCH_SIZE = 50
# 画面のスレッドと裏のメタ取得スレッドが同時に保存すると、片方の更新が消える。
# 保存は「ディスクの最新を読み直す → 変わった譜面だけ反映 → 書く」をこのロックの中で行う。
_CACHE_LOCK = threading.RLock()
# 同時に開いた一覧でも、取得直前に直前のバッチの保存結果を確認する。
_FETCH_LOCK = threading.Lock()


# BeatSaver の API ベース URL。
# api.beatsaver.com は全エンドポイントが 404 を返すようになったため、
# 本体ドメイン配下の /api を使う（ダウンロード URL は元々こちらを使っている）。
BEATSAVER_API_BASE = "https://beatsaver.com/api"


def _normalize_hash(song_hash: object) -> str:
    return str(song_hash or "").strip().upper()


def _normalize_key(key: object) -> str:
    return str(key or "").strip()


def _page_url_from_key(key: object) -> str:
    normalized = _normalize_key(key)
    return f"https://beatsaver.com/maps/{normalized}" if normalized else ""


def _download_url_from_key(key: object) -> str:
    normalized = _normalize_key(key)
    return f"https://beatsaver.com/api/download/key/{normalized}" if normalized else ""


def _parse_iso_datetime_to_ts(value: object) -> int:
    if not isinstance(value, str) or not value:
        return 0
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return 0
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return int(dt.timestamp())


#: 前に読み込んだ内容: (ファイル, 更新日時, サイズ, hash → 項目)。十数 MB あるため、更新されるまで解析し直さない
_parsed_cache: Optional[Tuple[Path, int, int, Dict[str, dict]]] = None


def load_beatsaver_meta_cache() -> Dict[str, dict]:
    """hash → メタデータを返す（複製なので、呼び出し側で書き換えてよい）。"""
    global _parsed_cache
    path = _CACHE_PATH
    try:
        stat = path.stat()
    except OSError:
        return {}
    parsed = _parsed_cache
    if parsed is None or parsed[:3] != (path, stat.st_mtime_ns, stat.st_size):
        # 更新日時を先に調べているので、読む直前に更新されても、次の呼び出しで読み直す
        parsed = (path, stat.st_mtime_ns, stat.st_size, _read_beatsaver_meta_cache(path))
        _parsed_cache = parsed
    return {song_hash: dict(entry) for song_hash, entry in parsed[3].items()}


def _read_beatsaver_meta_cache(path: Path) -> Dict[str, dict]:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}
    if not isinstance(raw, dict):
        return {}
    entries = raw.get("entries")
    if not isinstance(entries, dict):
        return {}
    normalized: Dict[str, dict] = {}
    for song_hash, entry in entries.items():
        normalized_hash = _normalize_hash(song_hash)
        if normalized_hash and isinstance(entry, dict):
            if entry.get("hash") and _normalize_hash(entry["hash"]) != normalized_hash:
                # 別の曲のメタデータが保存されている項目は使用しない。
                continue
            normalized[normalized_hash] = entry
    return normalized


def _matching_meta(cache: Dict[str, dict], song_hash: str) -> dict:
    """別の曲の値を要求ハッシュで保存し直さない。対象外の古い項目は変更しない。"""
    meta = cache.get(song_hash, {})
    return meta if not meta.get("hash") or _normalize_hash(meta["hash"]) == song_hash else {}


def _save_beatsaver_meta_changes(changes: Dict[str, dict], replaced: Optional[set] = None) -> None:
    """changes の譜面だけを、ディスクの最新のキャッシュに反映して保存する。

    replaced に入っている譜面は API から取り直した完全な値なので、そのまま置き換える
    （マージすると、ランク外になって stars が 0 になった値などが古いまま残る）。それ以外はマージする。
    """
    if not changes:
        return
    replaced = replaced or set()
    with _CACHE_LOCK:
        latest = load_beatsaver_meta_cache()
        for song_hash, entry in changes.items():
            if song_hash in replaced:
                latest[song_hash] = {**entry, **_merge_metrics(_matching_meta(latest, song_hash), entry)}
            else:
                latest[song_hash] = _merge_meta_entry(_matching_meta(latest, song_hash), entry)
        _save_beatsaver_meta_cache(latest)


def _save_beatsaver_meta_cache(entries: Dict[str, dict]) -> None:
    global _parsed_cache
    payload = {
        "fetched_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "entries": dict(sorted(entries.items())),
    }
    try:
        _CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_text(_CACHE_PATH, json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        stat = _CACHE_PATH.stat()
        _parsed_cache = (_CACHE_PATH, stat.st_mtime_ns, stat.st_size,
                         {key: dict(value) for key, value in entries.items()})
    except Exception:
        return


def _metric(value) -> Optional[float]:
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (ValueError, TypeError, OverflowError):
        return None
    return number if math.isfinite(number) and number > 0 else None


def _merge_metrics(existing: dict, incoming: dict) -> dict:
    """同じハッシュの曲と譜面について、取得できた項目だけを更新する。"""
    result = {}
    bpm = _metric(incoming.get("beatsaver_bpm")) or _metric(existing.get("beatsaver_bpm"))
    if bpm:
        result["beatsaver_bpm"] = bpm
    charts = {}
    for source in (existing, incoming):
        data = source.get("beatsaver_charts")
        if not isinstance(data, dict):
            continue
        for chart, values in data.items():
            if isinstance(values, dict):
                for field in ("njs", "nps"):
                    value = _metric(values.get(field))
                    if value:
                        charts.setdefault(chart, {})[field] = value
    if charts:
        result["beatsaver_charts"] = charts
    return result


def _merge_meta_entry(existing: dict, incoming: dict) -> dict:
    merged = dict(existing)
    merged.update(_merge_metrics(existing, incoming))
    for key, value in incoming.items():
        if key == "hash":
            continue
        if key in ("beatsaver_bpm", "beatsaver_charts"):
            continue
        if isinstance(value, bool):
            # Python では False == 0 なので、下の falsy 判定に入れると
            # beatsaver_curated / beatsaver_verified_mapper の False が
            # 「未設定」と誤判定されて書き込まれない。bool は常に採用する。
            merged[key] = value
            continue
        if key == "beatsaver_duration" and value == 0:
            merged.setdefault(key, 0)
            continue
        if value in (None, "", 0, 0.0):
            continue
        merged[key] = value
    if "hash" in incoming:
        merged["hash"] = incoming["hash"]
    return merged


def upsert_beatsaver_meta_cache(meta_entries: Iterable[dict]) -> Dict[str, dict]:
    with _CACHE_LOCK:
        cache = load_beatsaver_meta_cache()
        changes: Dict[str, dict] = {}
        for meta in meta_entries:
            if not isinstance(meta, dict):
                continue
            song_hash = _normalize_hash(meta.get("hash"))
            if not song_hash:
                continue
            incoming = dict(meta)
            incoming["hash"] = song_hash
            existing = _matching_meta(cache, song_hash)
            merged = _merge_meta_entry(existing, incoming)
            if merged != existing:
                cache[song_hash] = merged
                changes[song_hash] = merged
        _save_beatsaver_meta_changes(changes)
        return cache


def _meta_from_map_payload(payload: dict, fallback_hash: str = "", fallback_key: str = "") -> Optional[dict]:
    if not isinstance(payload, dict):
        return None

    versions = payload.get("versions") or []
    # 譜面が再アップロードされていると versions に複数版が並ぶ。
    # 先頭を無条件に採る（旧実装）と、要求した hash とは別バージョンの
    # downloadURL / coverURL がそのハッシュのエントリに書き込まれ、
    # ワンクリックダウンロードが意図しない版を落としてしまう。
    # 要求ハッシュと一致する版があれば必ずそれを使う。
    wanted_hash = _normalize_hash(fallback_hash)
    version = None
    if wanted_hash:
        version = next(
            (
                item
                for item in versions
                if isinstance(item, dict) and _normalize_hash(item.get("hash")) == wanted_hash
            ),
            None,
        )
    if version is None:
        version = next(
            (item for item in versions if isinstance(item, dict) and (item.get("hash") or item.get("key"))),
            versions[0] if versions and isinstance(versions[0], dict) else {},
        )
    metadata = payload.get("metadata") or {}
    stats = payload.get("stats") or {}
    song_hash = _normalize_hash(version.get("hash") or fallback_hash)
    if not song_hash:
        return None
    beatsaver_key = _normalize_key(payload.get("id") or payload.get("key") or version.get("key") or fallback_key)
    upvotes = int(stats.get("upvotes") or 0)
    downvotes = int(stats.get("downvotes") or 0)
    return {
        "hash": song_hash,
        "beatsaver_key": beatsaver_key,
        "beatsaver_page_url": _page_url_from_key(beatsaver_key),
        "beatsaver_download_url": str(version.get("downloadURL") or "") or _download_url_from_key(beatsaver_key),
        "beatsaver_cover_url": str(version.get("coverURL") or ""),
        "beatsaver_preview_url": str(version.get("previewURL") or ""),
        "beatsaver_description": str(payload.get("description") or "").replace("\r\n", "\n").strip(),
        "beatsaver_uploaded_ts": _parse_iso_datetime_to_ts(
            payload.get("lastPublishedAt") or payload.get("uploaded") or payload.get("createdAt")
        ),
        "beatsaver_rating": float(stats.get("score") or 0.0),
        "beatsaver_upvotes": upvotes,
        "beatsaver_downvotes": downvotes,
        "beatsaver_votes": upvotes + downvotes,
        "song_name": str(metadata.get("songName") or payload.get("name") or ""),
        "song_author": str(metadata.get("songAuthorName") or ""),
        "mapper": str(metadata.get("levelAuthorName") or (payload.get("uploader") or {}).get("name") or ""),
        "beatsaver_curated": bool(payload.get("curatedAt")),
        "beatsaver_verified_mapper": bool((payload.get("uploader") or {}).get("verifiedMapper")),
        "beatsaver_duration": int(metadata.get("duration") or 0),
        **({
            "beatsaver_bpm": metadata.get("bpm"),
            "beatsaver_charts": {
                f"{d['characteristic']}:{d['difficulty']}": {"njs": d.get("njs"), "nps": d.get("nps")}
                for d in version.get("diffs") or []
                if isinstance(d, dict) and d.get("characteristic") and d.get("difficulty")
            },
        } if version.get("hash") and (not wanted_hash or song_hash == wanted_hash) else {}),
    }


def _seed_meta_from_hash_and_key(song_hash: object, beatsaver_key: object) -> Optional[dict]:
    normalized_hash = _normalize_hash(song_hash)
    normalized_key = _normalize_key(beatsaver_key)
    if not normalized_hash or not normalized_key:
        return None
    return {
        "hash": normalized_hash,
        "beatsaver_key": normalized_key,
        "beatsaver_page_url": _page_url_from_key(normalized_key),
        "beatsaver_download_url": _download_url_from_key(normalized_key),
        "beatsaver_cover_url": "",
        "beatsaver_preview_url": "",
        "beatsaver_description": "",
        "beatsaver_uploaded_ts": 0,
        "beatsaver_rating": 0.0,
        "beatsaver_upvotes": 0,
        "beatsaver_downvotes": 0,
        "beatsaver_votes": 0,
        "song_name": "",
        "song_author": "",
        "mapper": "",
    }


def _has_full_beatsaver_meta(entry: Optional[dict]) -> bool:
    if not isinstance(entry, dict):
        return False
    # "beatsaver_curated" キーが存在しない場合は旧フォーマットのキャッシュ → 再取得が必要
    if "beatsaver_curated" not in entry:
        return False
    return bool(
        str(entry.get("beatsaver_cover_url") or "").strip()
        or str(entry.get("beatsaver_preview_url") or "").strip()
        or str(entry.get("beatsaver_description") or "").strip()
        or int(entry.get("beatsaver_uploaded_ts") or 0) > 0
        or int(entry.get("beatsaver_votes") or 0) > 0
        or float(entry.get("beatsaver_rating") or 0.0) > 0.0
    )


def _fetch_beatsaver_map_by_hash(session: requests.Session, song_hash: str) -> Optional[dict]:
    return (_fetch_beatsaver_maps_by_hashes(session, [song_hash]) or {}).get(_normalize_hash(song_hash))


def _fetch_beatsaver_maps_by_hashes(
    session: requests.Session, song_hashes: list[str]
) -> Optional[Dict[str, dict]]:
    """BeatSaver の一括ハッシュ取得 API で、複数譜面のメタ情報をまとめて取る。

    /maps/hash/{hash1,hash2,...} は 1 リクエストで最大 50 件を返せる。
    以前は 1 ハッシュ = 1 リクエストだったため、初回同期で数千リクエストが
    連続していた。まとめ取りでリクエスト数を約 1/50 に減らす。
    """
    normalized = [_normalize_hash(h) for h in song_hashes]
    normalized = [h for h in normalized if h]
    if not normalized:
        return {}

    try:
        resp = session.get(
            f"{BEATSAVER_API_BASE}/maps/hash/{','.join(normalized)}",
            timeout=_BEATSAVER_REQUEST_TIMEOUT,
        )
        if resp.status_code == 404:
            return {}
        resp.raise_for_status()
        payload = resp.json()
    except Exception as exc:  # noqa: BLE001
        # まとめ取りなので 1 回の失敗で最大 50 件が欠ける。
        # 黙って捨てると「なぜかカバーが出ない」状態の原因が追えないため記録する。
        log_api_failure(
            "beatsaver",
            "_fetch_beatsaver_maps_by_hashes",
            f"bulk hash lookup failed hashes={len(normalized)}",
            exc,
        )
        return None  # 通信失敗と該当なしを区別する

    results: Dict[str, dict] = {}

    def _absorb(item: object, requested_hash: str = "") -> None:
        """map ペイロードを meta 化して、要求したハッシュをキーに格納する。

        譜面が更新されていると versions に複数版が入り、meta 側の hash が
        こちらの要求した hash と食い違うことがある。呼び出し元は要求した hash で
        引くので、必ず要求 hash をキーにする（meta の hash をキーにすると
        毎回「未取得」と判定され、同じ hash を永久に取りに行ってしまう）。
        """
        if not isinstance(item, dict):
            return
        meta = _meta_from_map_payload(item, fallback_hash=requested_hash)
        if meta is None:
            return
        key = requested_hash or _normalize_hash(meta.get("hash"))
        if not key:
            return
        # キャッシュの引き当ては要求ハッシュで行うため、hash フィールドも揃えておく
        meta["hash"] = key
        results[key] = meta

    single_map_payload = isinstance(payload, dict) and bool(payload.get("versions"))

    if isinstance(payload, dict) and not single_map_payload:
        # 複数指定時は {"<hash小文字>": <map>, ...} 形式で返る
        for raw_hash, item in payload.items():
            _absorb(item, requested_hash=_normalize_hash(raw_hash))
    elif isinstance(payload, list):
        for item in payload:
            _absorb(item)
    else:
        # 単一ハッシュ指定時は map オブジェクトそのものが返る
        _absorb(payload, requested_hash=normalized[0] if len(normalized) == 1 else "")

    return results


def _lookup_done(meta: dict) -> bool:
    return bool(meta.get("beatsaver_charts_checked")) or (_metric(meta.get("beatsaver_retry_after")) or 0) > time.time()


def update_beatsaver_meta_cache(
    song_hashes: Iterable[str],
    session: Optional[requests.Session] = None,
    seed_map: Optional[Dict[str, str]] = None,
    on_progress: Optional[Callable[[int, int], None]] = None,
    *,
    chart_hashes: Iterable[str] = (),
) -> Dict[str, dict]:
    with _FETCH_LOCK:
        return _update_cache(song_hashes, session, seed_map, on_progress, set(map(_normalize_hash, chart_hashes)))


def _update_cache(
    song_hashes: Iterable[str],
    session: Optional[requests.Session],
    seed_map: Optional[Dict[str, str]],
    on_progress: Optional[Callable[[int, int], None]],
    chart_hashes: set[str],
) -> Dict[str, dict]:
    cache = load_beatsaver_meta_cache()
    normalized_seeds = {
        _normalize_hash(song_hash): _normalize_key(key)
        for song_hash, key in (seed_map or {}).items()
        if _normalize_hash(song_hash)
    }

    changes: Dict[str, dict] = {}
    replaced: set = set()
    for song_hash, beatsaver_key in normalized_seeds.items():
        if not beatsaver_key:
            continue
        existing = _matching_meta(cache, song_hash)
        if _has_full_beatsaver_meta(existing):
            continue
        seeded = _seed_meta_from_hash_and_key(song_hash, beatsaver_key)
        if seeded is not None:
            merged = _merge_meta_entry(existing or {}, seeded)
            if merged != existing:
                cache[song_hash] = merged
                changes[song_hash] = merged

    missing_hashes = []
    for song_hash in dict.fromkeys(map(_normalize_hash, song_hashes)):
        if not song_hash:
            continue
        existing = _matching_meta(cache, song_hash)
        if _lookup_done(existing):
            continue
        # 曲長を保存していない旧形式の項目も取り直す
        if song_hash not in chart_hashes and _has_full_beatsaver_meta(existing) and "beatsaver_duration" in existing:
            continue
        missing_hashes.append(song_hash)

    if missing_hashes:
        active_session = session or make_session()
        total = len(missing_hashes)
        done = 0
        for offset in range(0, total, _BEATSAVER_HASH_BATCH_SIZE):
            batch = missing_hashes[offset:offset + _BEATSAVER_HASH_BATCH_SIZE]
            fetched = _fetch_beatsaver_maps_by_hashes(active_session, batch)
            for song_hash in batch:
                meta = (fetched or {}).get(song_hash)
                existing = _matching_meta(cache, song_hash)
                if meta is None:
                    # 失敗後は次の読み込みまで再試行せず、再起動直後の連続要求も抑える。
                    delay = 300 if fetched is None else 86400
                    changes[song_hash] = {**changes.get(song_hash, {}), "hash": song_hash,
                                          "beatsaver_lookup_failed": fetched is None,
                                          "beatsaver_retry_after": time.time() + delay}
                    cache[song_hash] = {**existing, **changes[song_hash]}
                elif song_hash in chart_hashes:
                    # 難易度の補完では既存の曲情報と取得済みの値を優先する。
                    patch = _merge_meta_entry(meta, existing)
                    patch.update(hash=song_hash, beatsaver_charts_checked=True, beatsaver_lookup_failed=False)
                    changes[song_hash] = patch
                    cache[song_hash] = _merge_meta_entry(existing, patch)
                else:
                    meta = {**meta, **_merge_metrics(existing, meta), "beatsaver_charts_checked": True}
                    cache[song_hash] = meta
                    changes[song_hash] = meta
                    replaced.add(song_hash)
                done += 1
                if on_progress is not None:
                    on_progress(done, total)
            # 大量に取得する場合でも、途中で落ちた分を捨てずに済むよう逐次保存する
            _save_beatsaver_meta_changes(changes, replaced)
            changes = {}
            replaced = set()

    _save_beatsaver_meta_changes(changes, replaced)
    return cache