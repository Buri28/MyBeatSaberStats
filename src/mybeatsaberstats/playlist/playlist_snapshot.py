from __future__ import annotations

import json
import threading
from dataclasses import replace
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from .. import ss_realm
from ..modifiers import classify_play, format_modifiers
from ..playlist_view import (
    MapEntry,
    _metric,
    _CACHE_DIR,
    _enrich_entries_with_beatsaver_cache,
    load_accsaber_reloaded_maps,
)
from . import score_files
from .score_files import score_index


_MAP_ENTRIES_CACHE: Dict[Tuple[str, str, bool, Tuple[Tuple[str, bool, int, int], ...]], List[MapEntry]] = {}
_MAP_ENTRIES_LOCK = threading.Lock()


def _remember_entries(cache_key: tuple, entries: List[MapEntry]) -> None:
    """一覧を複製して残す。同じ種類の、元ファイルが更新される前・別のプレイヤーの一覧は捨てる。"""
    copied = _clone_entries(entries)
    with _MAP_ENTRIES_LOCK:
        for key in list(_MAP_ENTRIES_CACHE):
            # プレイヤーを指定しない一覧（譜面の情報だけ）は、指定した一覧と両方使用する
            if key[0] == cache_key[0] and key[2] == cache_key[2] and bool(key[1]) == bool(cache_key[1]):
                # ScoreSaber は PPv2 / PPv3 でファイルの場所が違う。もう一方の方式の一覧は残す
                if key[1] != cache_key[1] or key[3][0][0] == cache_key[3][0][0]:
                    del _MAP_ENTRIES_CACHE[key]
        _MAP_ENTRIES_CACHE[cache_key] = copied


def _diff_from_raw(raw_str: str, diff_num: int = 0) -> str:
    """SS の difficultyRaw / difficulty 番号から表示名へ変換。"""
    if raw_str:
        for pat, name in [
            ("_ExpertPlus_", "ExpertPlus"),
            ("_Expert_", "Expert"),
            ("_Hard_", "Hard"),
            ("_Normal_", "Normal"),
            ("_Easy_", "Easy"),
        ]:
            if pat in raw_str:
                return name
    _num_map = {1: "Easy", 3: "Normal", 5: "Hard", 7: "Expert", 9: "ExpertPlus"}
    return _num_map.get(diff_num, str(diff_num))


def _mode_from_gamemode(game_mode: str) -> str:
    """SoloStandard → Standard"""
    return game_mode.replace("Solo", "") if game_mode else "Standard"


def _parse_iso_datetime_to_ts(value: object) -> int:
    """ISO8601 文字列を Unix 秒へ変換する。"""
    from datetime import datetime, timezone

    if not isinstance(value, str) or not value:
        return 0
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return 0
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return int(dt.timestamp())


def _parse_unix_datetime_to_ts(value: object) -> int:
    """Unix 秒表現を int に正規化する。"""
    if value is None:
        return 0
    try:
        if isinstance(value, (int, float, str)):
            raw_value = value
        else:
            raw_value = str(value)
        return int(float(raw_value))
    except (TypeError, ValueError):
        return 0


def _normalize_duration_seconds(value: object) -> int:
    """曲長表現を正の整数秒へ正規化する。"""
    if value is None:
        return 0
    try:
        if isinstance(value, (int, float, str)):
            raw_value = value
        else:
            raw_value = str(value)
        seconds = int(round(float(raw_value)))
    except (TypeError, ValueError):
        return 0
    return seconds if seconds > 0 else 0


def _ss_player_score_info(scores: Dict, lb_id: str, max_score_from_map: int = 0) -> Tuple[float, bool, bool, float, int, str]:
    """SS player scores から (player_pp, cleared, nf_clear, acc, rank, mods) を返す。"""
    entry = scores.get(str(lb_id))
    if not entry:
        return 0.0, False, False, 0.0, 0, ""
    sc = entry.get("score", {})
    player_pp = float(sc.get("pp") or 0)
    base_score = int(sc.get("baseScore") or 0)
    modifiers = sc.get("modifiers") or ""
    # ScoreSaber の modifiers は元からカンマ区切り（"SF,PM"）。2 文字ずつ区切ると "SF,,P,M" になって壊れていた。
    mods_str = format_modifiers(modifiers)
    rank = int(sc.get("rank") or 0)
    acc = (base_score / max_score_from_map * 100.0) if max_score_from_map > 0 and base_score > 0 else 0.0
    # ✔ は★統計の Clears と同じ基準（NF / SS / NA が付いていたらクリアにしない）
    cleared = base_score > 0 and classify_play(modifiers) == "clear"
    nf_clear = base_score > 0 and not cleared
    return player_pp, cleared, nf_clear, acc, rank, mods_str


def _bl_player_score_info(scores: Dict, map_id: str) -> Tuple[float, bool, bool, float, int, str]:
    """BL player scores から (player_pp, cleared, nf_clear, acc, rank, mods) を返す。"""
    entry = scores.get(str(map_id))
    if not entry:
        return 0.0, False, False, 0.0, 0, ""
    player_pp = float(entry.get("pp") or 0)
    base_score = int(entry.get("baseScore") or 0)
    modifiers = entry.get("modifiers") or ""
    mods_str = format_modifiers(modifiers)
    accuracy = float(entry.get("accuracy") or 0)
    rank = int(entry.get("rank") or 0)
    acc = accuracy * 100.0 if accuracy else 0.0
    # ✔ は★統計の Clears と同じ基準（NF / SS / NA が付いていたらクリアにしない）
    cleared = base_score > 0 and classify_play(modifiers) == "clear"
    nf_clear = base_score > 0 and not cleared
    return player_pp, cleared, nf_clear, acc, rank, mods_str


def _ss_player_score_timeset(scores: Dict, lb_id: str) -> int:
    """ScoreSaber score エントリから play 時刻を Unix 秒で返す。"""
    entry = scores.get(str(lb_id)) or {}
    sc = entry.get("score", {})
    return _parse_iso_datetime_to_ts(sc.get("timeSet"))


def _bl_player_score_timeset(scores: Dict, map_id: str) -> int:
    """BeatLeader score エントリから play 時刻を Unix 秒で返す。"""
    entry = scores.get(str(map_id)) or {}
    return _parse_unix_datetime_to_ts(entry.get("timeset"))


def _file_signature(*paths: Path) -> Tuple[Tuple[str, bool, int, int], ...]:
    """キャッシュ無効化判定用のファイル署名配列を返す。"""
    signature: List[Tuple[str, bool, int, int]] = []
    for path in paths:
        try:
            stat = path.stat()
            signature.append((str(path), True, stat.st_mtime_ns, stat.st_size))
        except OSError:
            signature.append((str(path), False, 0, 0))
    return tuple(signature)


def snapshot_data_signature(steam_id: Optional[str]) -> Tuple[Tuple[str, bool, int, int], ...]:
    """スナップショット取得で更新され、Snapshot の一覧の内容を決めるファイルの署名を返す。

    どの取得元の一覧にも全サービスの列があるため、取得元によらず全サービスのファイルを含める。
    ScoreSaber は PPv2 / PPv3 の両方を含める（PP の方式を切り替えても署名は変わらない）。
    """
    ss_dirs = [ss_realm.mode_cache_dir(_CACHE_DIR, mode) for mode in ss_realm.MODES]
    paths = [folder / "scoresaber_ranked_maps.json" for folder in ss_dirs]
    paths += [
        ss_realm.mode_cache_dir(_CACHE_DIR, ss_realm.PPV3) / "fetch_state.json",
        _CACHE_DIR / "beatleader_ranked_maps.json",
        _CACHE_DIR / "accsaber_reloaded_maps.json",
    ]
    if steam_id:
        paths += [folder / f"scoresaber_player_scores_{steam_id}.json" for folder in ss_dirs]
        paths += [
            _CACHE_DIR / f"beatleader_player_scores_{steam_id}.json",
            _CACHE_DIR / f"accsaber_reloaded_player_scores_{steam_id}.json",
        ]
    return _file_signature(*paths)


def _clone_entries(entries: List[MapEntry]) -> List[MapEntry]:
    """MapEntry 配列を複製する（値はすべて書き換えのできない型なので、項目の写しだけでよい）。"""
    clones: List[MapEntry] = []
    for entry in entries:
        clone = object.__new__(type(entry))
        clone.__dict__.update(entry.__dict__)
        clones.append(clone)
    return clones


def load_ss_maps(
    steam_id: Optional[str] = None,
    filter_stars: bool = True,
    mode: Optional[str] = None,
) -> List[MapEntry]:
    """ScoreSaber ranked map cache を読み込み、必要なら player score を反映する。

    mode は PP の方式（ss_realm.PPV2 / PPV3）。省略時は Stats 画面の選択に従う。
    """
    mode = mode or ss_realm.load_mode()
    if mode == ss_realm.PPV3 and ss_realm.ppv3_cache_missing(_CACHE_DIR, steam_id):
        return []
    ss_cache_dir = ss_realm.mode_cache_dir(_CACHE_DIR, mode)
    path = ss_cache_dir / "scoresaber_ranked_maps.json"
    if not path.exists():
        return []
    ss_player_path = ss_cache_dir / f"scoresaber_player_scores_{steam_id}.json" if steam_id else Path()
    bl_ranked_path = _CACHE_DIR / "beatleader_ranked_maps.json"
    bl_player_path = _CACHE_DIR / f"beatleader_player_scores_{steam_id}.json" if steam_id else Path()
    cache_key = (
        "ss",
        steam_id or "",
        bool(filter_stars),
        _file_signature(path, ss_player_path, bl_ranked_path, bl_player_path),
    )
    cached_entries = _MAP_ENTRIES_CACHE.get(cache_key)
    if cached_entries is not None:
        return _enrich_entries_with_beatsaver_cache(_clone_entries(cached_entries))

    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return []

    if "leaderboards" in raw:
        maps_dict: Dict[str, dict] = raw["leaderboards"]
    else:
        maps_dict = {
            k: v for k, v in raw.items()
            if k not in ("fetched_at", "max_pages", "total_maps") and isinstance(v, dict)
        }

    ss_scores = score_files.load_scores(ss_player_path, "ss_scores") if steam_id else {}

    bl_maps = load_bl_maps(steam_id)
    bl_duration_index = {
        (e.song_hash.upper(), e.mode, e.difficulty): e.duration_seconds
        for e in bl_maps
        if e.duration_seconds > 0
    }
    bl_link_index = {
        (e.song_hash.upper(), e.mode, e.difficulty): e
        for e in bl_maps
        if e.leaderboard_id or e.beatleader_page_url or e.beatleader_replay_url
    }

    entries: List[MapEntry] = []
    for lb_id_str, m in maps_dict.items():
        stars = float(m.get("stars") or 0)
        if filter_stars and stars <= 0:
            continue

        diff_info = m.get("difficulty", {})
        diff_num = int(diff_info.get("difficulty") or 0)
        diff_raw = diff_info.get("difficultyRaw") or ""
        game_mode = diff_info.get("gameMode") or "SoloStandard"
        max_score = int(m.get("maxScore") or 0)
        song_hash = (m.get("songHash") or "").upper()
        difficulty = _diff_from_raw(diff_raw, diff_num)
        mode = _mode_from_gamemode(game_mode)
        ranked_date_ts = _parse_iso_datetime_to_ts(m.get("rankedDate") or m.get("qualifiedDate"))
        bl_link_entry = bl_link_index.get((song_hash, mode, difficulty))

        player_pp, cleared, nf_clear, acc, rank, mods = _ss_player_score_info(ss_scores, lb_id_str, max_score)
        played_at_ts = _ss_player_score_timeset(ss_scores, lb_id_str)
        _fc = bool((ss_scores.get(str(lb_id_str)) or {}).get("score", {}).get("fullCombo"))

        entries.append(MapEntry(
            song_name=m.get("songName") or "",
            song_author=m.get("songAuthorName") or "",
            mapper=m.get("levelAuthorName") or "",
            song_hash=song_hash,
            difficulty=difficulty,
            mode=mode,
            stars=stars,
            max_pp=float(m.get("maxPP") or 0),
            player_pp=player_pp,
            cleared=cleared,
            nf_clear=nf_clear,
            player_acc=acc,
            player_rank=rank,
            leaderboard_id=lb_id_str,
            source="scoresaber",
            memo_chart_known=bool(diff_info.get("gameMode")),
            player_mods=mods,
            full_combo=_fc,
            score_source="SS",
            duration_seconds=bl_duration_index.get((song_hash, mode, difficulty), 0),
            played_at_ts=played_at_ts,
            source_date_ts=ranked_date_ts,
            beatleader_page_url=bl_link_entry.beatleader_page_url if bl_link_entry else "",
            beatleader_replay_url=bl_link_entry.beatleader_replay_url if bl_link_entry else "",
        ))

    _remember_entries(cache_key, entries)
    return _enrich_entries_with_beatsaver_cache(entries)


def load_bl_maps(steam_id: Optional[str] = None) -> List[MapEntry]:
    """BeatLeader ranked map cache を読み込み、必要なら player score を反映する。"""
    path = _CACHE_DIR / "beatleader_ranked_maps.json"
    if not path.exists():
        return []
    bl_player_path = _CACHE_DIR / f"beatleader_player_scores_{steam_id}.json" if steam_id else Path()
    cache_key = (
        "bl",
        steam_id or "",
        True,
        _file_signature(path, bl_player_path),
    )
    cached_entries = _MAP_ENTRIES_CACHE.get(cache_key)
    if cached_entries is not None:
        return _enrich_entries_with_beatsaver_cache(_clone_entries(cached_entries))

    try:
        all_maps: List[dict] = score_files.load(path, "bl_ranked")
    except Exception:
        return []

    bl_scores = score_files.load_scores(bl_player_path, "bl_scores") if steam_id else {}

    entries: List[MapEntry] = []
    bl_replay_idx = score_index(bl_scores, _build_bl_replay_hash_index) if bl_scores else {}
    for m in all_maps:
        diff = m.get("difficulty", {})
        song = m.get("song", {})
        map_id = str(m.get("id") or "")
        stars = float(diff.get("stars") or 0)
        ranked_date_ts = int(diff.get("rankedTime") or diff.get("qualifiedTime") or diff.get("nominatedTime") or 0)
        diff_name = diff.get("difficultyName") or "ExpertPlus"
        mode_name = diff.get("modeName") or "Standard"
        song_hash = (song.get("hash") or "").upper()
        replay_url = bl_replay_idx.get((song_hash, mode_name, diff_name), "")

        player_pp, cleared, nf_clear, acc, rank, mods = _bl_player_score_info(bl_scores, map_id)
        played_at_ts = _bl_player_score_timeset(bl_scores, map_id)
        _fc = bool((bl_scores.get(str(map_id)) or {}).get("fullCombo"))

        entries.append(MapEntry(
            song_name=song.get("name") or "",
            song_author=song.get("author") or "",
            mapper=song.get("mapper") or "",
            song_hash=song_hash,
            difficulty=diff_name,
            mode=mode_name,
            stars=stars,
            max_pp=0.0,
            player_pp=player_pp,
            cleared=cleared,
            nf_clear=nf_clear,
            player_acc=acc,
            player_rank=rank,
            leaderboard_id=map_id,
            source="beatleader",
            memo_chart_known=bool(diff.get("modeName") and diff.get("difficultyName")),
            player_mods=mods,
            full_combo=_fc,
            score_source="BL",
            duration_seconds=_normalize_duration_seconds(song.get("duration")),
            bpm=_metric(song.get("bpm")),
            njs=_metric(diff.get("njs")),
            nps=_metric(diff.get("nps")),
            played_at_ts=played_at_ts,
            source_date_ts=ranked_date_ts,
            beatleader_page_url=f"https://beatleader.com/leaderboard/global/{map_id}" if map_id else "",
            beatleader_replay_url=replay_url,
            beatleader_attempts=int(m.get("attempts") or 0),
            beatleader_replays_watched=int((bl_scores.get(str(map_id)) or {}).get("replaysWatched") or 0),
        ))

    _remember_entries(cache_key, entries)
    return _enrich_entries_with_beatsaver_cache(entries)


def _chart_stats(scores: dict, ss: bool) -> dict:
    """各サービスの保存済み記録を集計する。通常は leaderboard ごとに自己ベスト1件。"""
    stats = {}
    for record in scores.values():
        board = record.get("leaderboard") or {}
        diff = board.get("difficulty") or {}
        if ss:
            score = record.get("score") or {}
            song = board.get("songHash")
            mode = diff.get("gameMode")
            difficulty = _diff_from_raw(diff.get("difficultyRaw") or "", int(diff.get("difficulty") or 0))
        else:
            score = record
            song = (board.get("song") or {}).get("hash")
            mode = diff.get("modeName")
            difficulty = diff.get("difficultyName")
        base = score.get("baseScore")
        if not song or not mode or not difficulty or difficulty == "0":
            continue
        key = (song.upper(), _mode_from_gamemode(mode) if ss else mode, difficulty)
        row = stats.setdefault(key, {})
        if "best" not in row or (base is not None and base > (row["best"] or 0)):
            if not ss:
                row.update(njs=_metric(diff.get("njs")), nps=_metric(diff.get("nps")),
                           bpm=_metric((board.get("song") or {}).get("bpm")))
            miss, bad = score.get("missedNotes"), score.get("badCuts")
            row.update(best=base, mods=format_modifiers(score.get("modifiers") or ""), fc=score.get("fullCombo"), pp=score.get("pp"),
                       misses=miss + bad if miss is not None and bad is not None else None)
    return stats


def _ss_stats(scores):
    return _chart_stats(scores, True)


def _bl_stats(scores):
    return _chart_stats(scores, False)


def _build_ss_score_hash_index(ss_scores: Dict[str, dict]) -> Dict[Tuple[str, str, str], Tuple[float, bool, bool, float, int, str, int]]:
    """ScoreSaber score 辞書を song hash + mode + difficulty の索引へ変換する。"""
    idx: Dict[Tuple[str, str, str], Tuple[float, bool, bool, float, int, str, int]] = {}
    for lb_id_str, entry in ss_scores.items():
        lb = entry.get("leaderboard", {})
        song_hash = (lb.get("songHash") or "").upper()
        if not song_hash:
            continue
        diff_info = lb.get("difficulty", {})
        diff_raw = diff_info.get("difficultyRaw") or ""
        diff_num = int(diff_info.get("difficulty") or 0)
        game_mode = diff_info.get("gameMode")
        if not game_mode:
            continue
        diff_name = _diff_from_raw(diff_raw, diff_num)
        mode = _mode_from_gamemode(game_mode)
        max_score = int(lb.get("maxScore") or 0)
        pp, cleared, nf_clear, acc, rank, mods = _ss_player_score_info(ss_scores, lb_id_str, max_score)
        played_at_ts = _ss_player_score_timeset(ss_scores, lb_id_str)
        key = (song_hash, mode, diff_name)
        if key not in idx or (cleared and not idx[key][1]) or pp > idx[key][0]:
            idx[key] = (pp, cleared, nf_clear, acc, rank, mods, played_at_ts)
    return idx


def _build_ss_hash_index(entries: List[MapEntry]) -> Dict[Tuple[str, str, str], MapEntry]:
    """MapEntry 配列を song hash + mode + difficulty の索引へ変換する。"""
    idx: Dict[Tuple[str, str, str], MapEntry] = {}
    for e in entries:
        idx[(e.song_hash.upper(), e.mode, e.difficulty)] = e
    return idx


def _build_bl_hash_index(entries: List[MapEntry]) -> Dict[Tuple[str, str, str], MapEntry]:
    """BeatLeader 用の MapEntry 索引を生成する。"""
    return _build_ss_hash_index(entries)


def _build_bl_score_hash_index(bl_scores: Dict[str, dict]) -> Dict[Tuple[str, str, str], Tuple[float, bool, bool, float, int, str, int]]:
    """BeatLeader score 辞書を song hash + mode + difficulty の索引へ変換する。"""
    idx: Dict[Tuple[str, str, str], Tuple[float, bool, bool, float, int, str, int]] = {}
    for map_id, entry in bl_scores.items():
        lb = entry.get("leaderboard") or {}
        song = lb.get("song") or {}
        diff = lb.get("difficulty") or {}
        song_hash = (song.get("hash") or "").upper()
        if not song_hash:
            continue
        diff_name = diff.get("difficultyName")
        mode = diff.get("modeName")
        if not diff_name or not mode:
            continue
        pp, cleared, nf_clear, acc, rank, mods = _bl_player_score_info(bl_scores, str(map_id))
        played_at_ts = _bl_player_score_timeset(bl_scores, str(map_id))
        key = (song_hash, mode, diff_name)
        if key not in idx or (cleared and not idx[key][1]) or pp > idx[key][0]:
            idx[key] = (pp, cleared, nf_clear, acc, rank, mods, played_at_ts)
    return idx


def _build_bl_replay_hash_index(bl_scores: Dict[str, dict]) -> Dict[Tuple[str, str, str], str]:
    """BeatLeader score 辞書から replay URL 索引を構築する。"""
    idx: Dict[Tuple[str, str, str], str] = {}
    best_meta: Dict[Tuple[str, str, str], Tuple[bool, float, int]] = {}
    for map_id, entry in bl_scores.items():
        lb = entry.get("leaderboard") or {}
        song = lb.get("song") or {}
        diff = lb.get("difficulty") or {}
        song_hash = (song.get("hash") or "").upper()
        if not song_hash:
            continue
        diff_name = diff.get("difficultyName") or "ExpertPlus"
        mode = diff.get("modeName") or "Standard"
        key = (song_hash, mode, diff_name)
        score_id = str(entry.get("id") or entry.get("originalId") or "").strip()
        if not score_id:
            continue
        pp = float(entry.get("pp") or 0.0)
        played_at_ts = _bl_player_score_timeset(bl_scores, str(map_id))
        cleared = bool(entry.get("baseScore") or 0)
        candidate = (cleared, pp, played_at_ts)
        current = best_meta.get(key)
        if current is None or candidate > current:
            best_meta[key] = candidate
            idx[key] = f"https://replay.beatleader.com/?scoreId={score_id}"
    return idx


def _build_bl_leaderboard_hash_index(bl_scores: Dict[str, dict]) -> Dict[Tuple[str, str, str], str]:
    """BeatLeader score 辞書から leaderboard id 索引を構築する。"""
    idx: Dict[Tuple[str, str, str], str] = {}
    best_meta: Dict[Tuple[str, str, str], Tuple[bool, float, int]] = {}
    for map_id, entry in bl_scores.items():
        lb = entry.get("leaderboard") or {}
        song = lb.get("song") or {}
        diff = lb.get("difficulty") or {}
        song_hash = (song.get("hash") or "").upper()
        if not song_hash:
            continue
        diff_name = diff.get("difficultyName") or "ExpertPlus"
        mode = diff.get("modeName") or "Standard"
        leaderboard_id = str(entry.get("leaderboardId") or lb.get("id") or map_id or "")
        if not leaderboard_id:
            continue
        key = (song_hash, mode, diff_name)
        pp = float(entry.get("pp") or 0.0)
        played_at_ts = _bl_player_score_timeset(bl_scores, str(map_id))
        cleared = bool(entry.get("baseScore") or 0)
        candidate = (cleared, pp, played_at_ts)
        current = best_meta.get(key)
        if current is None or candidate > current:
            best_meta[key] = candidate
            idx[key] = leaderboard_id
    return idx


def _load_cached_player_score_dicts(
    steam_id: Optional[str],
    mode: str = ss_realm.PPV2,
) -> Tuple[Dict[str, dict], Dict[str, dict]]:
    """指定 steam_id の ScoreSaber / BeatLeader player score cache を読み込む。

    PPv3 のスコアはランク譜面の分しか無いため、プレイ状況の判定（マップ検索・プレイリストを開く）には PPv2 を使用する。
    """
    ss_scores_raw: Dict[str, dict] = {}
    bl_scores_raw: Dict[str, dict] = {}
    if not steam_id:
        return ss_scores_raw, bl_scores_raw

    ss_path = ss_realm.mode_cache_dir(_CACHE_DIR, mode) / f"scoresaber_player_scores_{steam_id}.json"
    if mode != ss_realm.PPV3 or not ss_realm.ppv3_cache_missing(_CACHE_DIR, steam_id):
        ss_scores_raw = score_files.load_scores(ss_path, "ss_scores")
    bl_scores_raw = score_files.load_scores(_CACHE_DIR / f"beatleader_player_scores_{steam_id}.json", "bl_scores")
    return ss_scores_raw, bl_scores_raw


def _refresh_entries_from_cached_player_scores(entries: List[MapEntry], steam_id: Optional[str]) -> set[str]:
    """保存済み player score cache を現在の entries へ再適用し、変更 hash を返す。"""
    if not entries:
        return set()

    changed_hashes: set[str] = set()
    maps = [e for e in entries if e.source == "beatsaver"]
    bl_ranked_idx = _build_bl_hash_index(load_bl_maps()) if maps or steam_id else {}
    if maps:
        ss_ranked_idx = _build_ss_hash_index(load_ss_maps(mode=ss_realm.PPV2))
        for entry in maps:
            chart = ((entry.song_hash or "").upper(), entry.mode, entry.difficulty)
            for field, index in (("ss_stars", ss_ranked_idx), ("bl_stars", bl_ranked_idx)):
                ranked = index.get(chart) if entry.memo_chart_known else None
                stars = ranked.stars if ranked else 0.0
                if getattr(entry, field) != stars:
                    setattr(entry, field, stars)
                    changed_hashes.add(chart[0])
    if not steam_id:
        return changed_hashes

    ss_scores_raw, bl_scores_raw = _load_cached_player_score_dicts(steam_id)

    ss_stats = score_index(ss_scores_raw, _ss_stats)
    bl_stats = score_index(bl_scores_raw, _bl_stats)
    ss_score_idx = score_index(ss_scores_raw, _build_ss_score_hash_index) if ss_scores_raw else {}
    bl_score_idx = score_index(bl_scores_raw, _build_bl_score_hash_index) if bl_scores_raw else {}
    bl_replay_idx = score_index(bl_scores_raw, _build_bl_replay_hash_index) if bl_scores_raw else {}
    bl_leaderboard_idx = score_index(bl_scores_raw, _build_bl_leaderboard_hash_index) if bl_scores_raw else {}
    rl_index = {}
    if maps:
        rl_index = {(e.song_hash.upper(), e.mode, e.difficulty): e for e in _cached_rl_maps(steam_id)}
    bl_watched_idx: Dict[Tuple[str, str, str], int] = {}
    for _mid, sc_entry in bl_scores_raw.items():
        _lb = sc_entry.get("leaderboard") or {}
        _song = _lb.get("song") or {}
        _diff = _lb.get("difficulty") or {}
        _h = (_song.get("hash") or "").upper()
        if _h:
            _dn = _diff.get("difficultyName") or "ExpertPlus"
            _mo = _diff.get("modeName") or "Standard"
            bl_watched_idx[(_h, _mo, _dn)] = int(sc_entry.get("replaysWatched") or 0)
    for entry in entries:
        song_hash = (entry.song_hash or "").upper()
        if entry.source == "beatsaver":
            chart = (song_hash, entry.mode, entry.difficulty)
            rl = rl_index.get(chart) if entry.memo_chart_known else None
            fields = {"rl_stats": "rl_stats", "rl_player_acc": "rl_player_acc",
                      "rl_player_rank_value": "rl_player_rank_value", "rl_played_at_ts": "rl_played_at_ts",
                      "rl_category_value": "acc_category", "rl_complexity_value": "acc_complexity",
                      "rl_ap_value": "acc_rl_ap"}
            for field, source in fields.items():
                value = getattr(rl, source) if rl else MapEntry.__dataclass_fields__[field].default
                if getattr(entry, field) != value:
                    setattr(entry, field, value)
                    changed_hashes.add(song_hash)
        if not song_hash or not entry.difficulty:
            if entry.source == "beatsaver":
                entry.ss_stats = entry.bl_stats = None
                entry.ss_player_rank = entry.bl_player_rank = 0
                entry.ss_player_pp = entry.bl_player_pp = 0.0
                entry.ss_player_acc = entry.bl_player_acc = 0.0
                entry.ss_played_at_ts = entry.bl_played_at_ts = 0
            continue

        key = (song_hash, entry.mode or "Standard", entry.difficulty)
        ss_match = ss_score_idx.get(key)
        bl_match = bl_score_idx.get(key)
        if entry.source == "beatsaver":
            known = entry.memo_chart_known and entry.mode
            for prefix, match, stats in (("ss", ss_match, ss_stats), ("bl", bl_match, bl_stats)):
                detail = stats.get(key) if known else None
                values = match if detail and match else (0, False, False, 0, 0, "", 0)
                for field, value in (("_stats", detail), ("_player_pp", values[0]), ("_player_acc", values[3]),
                                     ("_player_rank", values[4]), ("_played_at_ts", values[6])):
                    if getattr(entry, prefix + field) != value:
                        setattr(entry, prefix + field, value)
                        changed_hashes.add(song_hash)
        bl_ranked_entry = bl_ranked_idx.get(key)

        best_match: Optional[Tuple[float, bool, bool, float, int, str, int]] = None
        new_score_source = entry.score_source
        if entry.source == "scoresaber":
            best_match = ss_match
            new_score_source = "SS" if ss_match else ""
        elif entry.source == "beatleader":
            best_match = bl_match
            new_score_source = "BL" if bl_match else ""
        else:
            if ss_match and bl_match:
                ss_priority = (2 if ss_match[1] else 1 if ss_match[2] else 0, ss_match[3])
                bl_priority = (2 if bl_match[1] else 1 if bl_match[2] else 0, bl_match[3])
                best_match = ss_match if ss_priority >= bl_priority else bl_match
                new_score_source = "SS" if best_match is ss_match else "BL"
            elif ss_match:
                best_match = ss_match
                new_score_source = "SS"
            elif bl_match:
                best_match = bl_match
                new_score_source = "BL"
            else:
                new_score_source = ""

        new_played_at_ts = best_match[6] if best_match is not None else 0
        new_bl_played_at_ts = bl_match[6] if bl_match is not None else 0
        # キャッシュで見つからないときは、読み込み時に API で取った id を空で上書きしない
        # （上書きすると BL Watched が "-" になり、プレビューのたびに API を取り直していた）
        existing_bl_id = entry.leaderboard_id if entry.source != "scoresaber" else ""
        new_bl_leaderboard_id = (
            bl_leaderboard_idx.get(key)
            or (bl_ranked_entry.leaderboard_id if bl_ranked_entry else "")
            or existing_bl_id
        )
        new_bl_page_url = (
            f"https://beatleader.com/leaderboard/global/{new_bl_leaderboard_id}"
            if new_bl_leaderboard_id else entry.beatleader_page_url
        )
        new_bl_replay_url = bl_replay_idx.get(key, "") or entry.beatleader_replay_url
        new_bl_attempts = bl_ranked_entry.beatleader_attempts if bl_ranked_entry else entry.beatleader_attempts
        new_bl_replays_watched = bl_watched_idx.get(key, entry.beatleader_replays_watched)

        old_state = (
            entry.played_at_ts,
            entry.bl_played_at_ts,
            entry.score_source,
            entry.leaderboard_id,
            entry.beatleader_page_url,
            entry.beatleader_replay_url,
            entry.beatleader_attempts,
            entry.beatleader_replays_watched,
            entry.cleared,
            entry.nf_clear,
            entry.player_pp,
            entry.player_acc,
            entry.player_rank,
            entry.player_mods,
        )

        # ステータス（✔ / NF / ✖）・pp・精度・順位・修飾子も書き戻す。
        # 以前は日時だけを書き戻していたので、再起動後にクリアした譜面が ✖ のまま残っていた。
        # best_match = (pp, cleared, nf_clear, acc, rank, mods, played_at_ts)
        # source ごとに、プレイヤーのスコアを入れている項目だけを書き戻す:
        # - beatsaver: player_pp / player_acc / player_rank は Rating / NPS / Votes に使っているので触らない
        # - accsaber_reloaded: player_rank は AccSaber の順位なので触らない
        if best_match is not None:
            entry.cleared = best_match[1]
            entry.nf_clear = best_match[2]
            entry.player_mods = best_match[5]
            if entry.source != "beatsaver":
                entry.player_pp = best_match[0]
                entry.player_acc = best_match[3]
                if entry.source != "accsaber_reloaded":
                    entry.player_rank = best_match[4]

        entry.played_at_ts = new_played_at_ts
        if entry.source != "beatsaver":
            entry.bl_played_at_ts = new_bl_played_at_ts
        entry.score_source = new_score_source
        if entry.source != "scoresaber":
            entry.leaderboard_id = new_bl_leaderboard_id
        entry.beatleader_page_url = new_bl_page_url
        entry.beatleader_replay_url = new_bl_replay_url
        entry.beatleader_attempts = new_bl_attempts
        entry.beatleader_replays_watched = new_bl_replays_watched

        new_state = (
            entry.played_at_ts,
            entry.bl_played_at_ts,
            entry.score_source,
            entry.leaderboard_id,
            entry.beatleader_page_url,
            entry.beatleader_replay_url,
            entry.beatleader_attempts,
            entry.beatleader_replays_watched,
            entry.cleared,
            entry.nf_clear,
            entry.player_pp,
            entry.player_acc,
            entry.player_rank,
            entry.player_mods,
        )
        if new_state != old_state:
            changed_hashes.add(song_hash)

    return changed_hashes


def _apply_entry_snapshot_service_field(entry: MapEntry, service_entry: MapEntry) -> None:
    """別サービス由来 entry から Snapshot 表示用フィールドだけを転写する。"""
    if service_entry.source == "scoresaber":
        entry.ss_stars = service_entry.stars
        entry.ss_player_pp = service_entry.player_pp
        entry.ss_player_acc = service_entry.player_acc
        entry.ss_player_rank = service_entry.player_rank
        entry.ss_played_at_ts = service_entry.played_at_ts
        entry.ss_leaderboard_id = service_entry.leaderboard_id
        return
    if service_entry.source == "beatleader":
        entry.bl_stars = service_entry.stars
        entry.bl_player_pp = service_entry.player_pp
        entry.bl_player_acc = service_entry.player_acc
        entry.bl_player_rank = service_entry.player_rank
        entry.bl_played_at_ts = service_entry.played_at_ts
        entry.bl_leaderboard_id = service_entry.leaderboard_id
        entry.beatleader_attempts = service_entry.beatleader_attempts
        entry.beatleader_replays_watched = service_entry.beatleader_replays_watched
        if service_entry.beatleader_page_url:
            entry.beatleader_page_url = service_entry.beatleader_page_url
        if service_entry.beatleader_replay_url:
            entry.beatleader_replay_url = service_entry.beatleader_replay_url
        return
    if service_entry.source == "accsaber":
        entry.acc_category_value = service_entry.acc_category
        entry.acc_complexity_value = service_entry.acc_complexity
        entry.acc_player_acc = service_entry.player_acc
        entry.acc_player_rank_value = service_entry.player_rank
        entry.acc_ap_value = service_entry.acc_rl_ap
        entry.acc_played_at_ts = service_entry.played_at_ts
        return
    if service_entry.source == "accsaber_reloaded":
        entry.rl_stats = service_entry.rl_stats
        entry.rl_category_value = service_entry.acc_category
        entry.rl_complexity_value = service_entry.acc_complexity
        entry.rl_player_acc = service_entry.rl_player_acc
        entry.rl_player_rank_value = service_entry.rl_player_rank_value
        entry.rl_ap_value = service_entry.acc_rl_ap
        entry.rl_played_at_ts = service_entry.rl_played_at_ts


def _load_snapshot_service_entries_from_cache(
    steam_id: Optional[str],
    mode: Optional[str] = None,
) -> Dict[str, List[MapEntry]]:
    """Snapshot 比較用に各サービスの cached entries 一覧を読み込む。"""
    service_entries: Dict[str, List[MapEntry]] = {
        "scoresaber": [],
        "beatleader": [],
        "accsaber": [],
        "accsaber_reloaded": [],
    }
    try:
        service_entries["scoresaber"] = load_ss_maps(steam_id, mode=mode)
    except Exception:
        service_entries["scoresaber"] = []
    try:
        service_entries["beatleader"] = load_bl_maps(steam_id)
    except Exception:
        service_entries["beatleader"] = []

    service_entries["accsaber_reloaded"] = _cached_rl_maps(steam_id)
    return service_entries


def _cached_rl_maps(steam_id):
    if not (_CACHE_DIR / "accsaber_reloaded_maps.json").exists():
        return []
    scores = _CACHE_DIR / f"accsaber_reloaded_player_scores_{steam_id}.json"
    try:
        return load_accsaber_reloaded_maps(steam_id if scores.exists() else None, "all", check_new_batches=False)
    except Exception:
        return []


def rebuild_ss_entries(entries: List[MapEntry], steam_id: Optional[str], mode: str) -> List[MapEntry]:
    """ScoreSaber のランク情報で開いたプレイリストを、曲順を保ったまま mode の★・PP に置き換える。

    mode の譜面一覧に無い譜面は、ランク譜面ではない行（source="open"）として残す。
    """
    index = _build_ss_hash_index(load_ss_maps(steam_id, mode=mode))
    rebuilt: List[MapEntry] = []
    for entry in entries:
        key = ((entry.song_hash or "").upper(), entry.mode or "Standard", entry.difficulty or "")
        found = index.get(key)
        if found is not None:
            rebuilt.append(replace(found))
        elif entry.source == "scoresaber":
            rebuilt.append(replace(
                entry, source="open", stars=0.0, max_pp=0.0, player_pp=0.0, player_rank=0, leaderboard_id="",
            ))
        else:
            rebuilt.append(entry)
    return rebuilt


def _refresh_snapshot_entries_service_columns(
    entries: List[MapEntry],
    steam_id: Optional[str],
    mode: Optional[str] = None,
) -> None:
    """Snapshot entries にサービス別列値を再構築して埋め直す（ScoreSaber の列は mode の方式）。"""
    if not entries:
        return

    mode = mode or ss_realm.load_mode()
    service_entries = _load_snapshot_service_entries_from_cache(steam_id, mode)
    ss_scores_raw, bl_scores_raw = _load_cached_player_score_dicts(steam_id, mode)
    service_indices = {
        service: {
            ((item.song_hash or "").upper(), item.mode or "Standard", item.difficulty or ""): item
            for item in items
            if item.song_hash and item.difficulty
        }
        for service, items in service_entries.items()
    }
    ss_stats = score_index(ss_scores_raw, _ss_stats)
    bl_stats = score_index(bl_scores_raw, _bl_stats)
    ss_score_idx = score_index(ss_scores_raw, _build_ss_score_hash_index) if ss_scores_raw else {}
    bl_score_idx = score_index(bl_scores_raw, _build_bl_score_hash_index) if bl_scores_raw else {}
    bl_replay_idx = score_index(bl_scores_raw, _build_bl_replay_hash_index) if bl_scores_raw else {}
    bl_leaderboard_idx = score_index(bl_scores_raw, _build_bl_leaderboard_hash_index) if bl_scores_raw else {}

    # BPM は同じ曲の別の難易度からも補完できる。
    bpms = {key[0]: row["bpm"] for key, row in bl_stats.items() if row.get("bpm")}
    for service in ("accsaber_reloaded", "beatleader"):
        bpms.update({key[0]: item.bpm for key, item in service_indices[service].items() if item.bpm})

    # スコアファイルがない場合、直接取得した自サービスの値を譜面情報だけで上書きしない。
    rl_cached = steam_id and (_CACHE_DIR / f"accsaber_reloaded_player_scores_{steam_id}.json").exists()
    for entry in entries:
        keep_rl = entry.source == "accsaber_reloaded" and not rl_cached
        entry.ss_stats = entry.bl_stats = None
        entry.ss_stars = 0.0
        entry.ss_player_pp = 0.0
        entry.ss_player_acc = 0.0
        entry.ss_player_rank = 0
        entry.ss_played_at_ts = 0
        entry.ss_leaderboard_id = ""
        entry.bl_stars = 0.0
        entry.bl_player_pp = 0.0
        entry.bl_player_acc = 0.0
        entry.bl_player_rank = 0
        entry.bl_played_at_ts = 0
        entry.bl_leaderboard_id = ""
        entry.acc_category_value = ""
        entry.acc_complexity_value = 0.0
        entry.acc_player_acc = 0.0
        entry.acc_player_rank_value = 0
        entry.acc_ap_value = 0.0
        entry.acc_played_at_ts = 0
        entry.rl_category_value = ""
        entry.rl_complexity_value = 0.0
        if keep_rl:
            entry.rl_ap_value = entry.acc_rl_ap
        else:
            entry.rl_stats = None
            entry.rl_player_acc = 0.0
            entry.rl_player_rank_value = 0
            entry.rl_ap_value = 0.0
            entry.rl_played_at_ts = 0

        key = ((entry.song_hash or "").upper(), entry.mode or "Standard", entry.difficulty or "")
        entry.bpm = bpms.get(key[0]) or entry.bpm
        if not key[0] or not entry.mode or not key[2]:
            continue
        own_board = service_indices.get(entry.source, {}).get(key)
        if not entry.memo_chart_known and not (
            own_board and own_board.memo_chart_known and entry.leaderboard_id
            and entry.leaderboard_id == own_board.leaderboard_id
        ):
            continue
        # hash・モード・難易度が一致した譜面だけを使用する。
        ranked = service_indices["beatleader"].get(key)
        acc = service_indices["accsaber_reloaded"].get(key)
        saved = bl_stats.get(key, {})
        for field in ("njs", "nps"):
            value = (ranked and ranked.memo_chart_known and getattr(ranked, field)) or saved.get(field)
            value = value or (acc and acc.memo_chart_known and getattr(acc, field))
            if value:
                setattr(entry, field, value)
        _apply_entry_snapshot_service_field(entry, entry)
        for service in ("scoresaber", "beatleader", "accsaber", "accsaber_reloaded"):
            if keep_rl and service == "accsaber_reloaded":
                continue
            service_entry = service_indices.get(service, {}).get(key)
            if service_entry is not None and service_entry.memo_chart_known:
                _apply_entry_snapshot_service_field(entry, service_entry)

        ss_match = ss_score_idx.get(key)
        if ss_match is not None:
            entry.ss_player_pp = ss_match[0]
            entry.ss_player_acc = ss_match[3]
            entry.ss_player_rank = ss_match[4]
            entry.ss_played_at_ts = ss_match[6]

        bl_match = bl_score_idx.get(key)
        if bl_match is not None:
            entry.bl_player_pp = bl_match[0]
            entry.bl_player_acc = bl_match[3]
            entry.bl_player_rank = bl_match[4]
            entry.bl_played_at_ts = bl_match[6]

        # 行そのものの★・pp（★の範囲フィルタ・★別の書き出し・並べ替えに使う）も、行の取得元のキャッシュの今の値にする。
        # 列（ss_* / bl_*）だけ新しくしていたので、保存した行を復元するとリウェイト前の★で絞り込まれていた。
        own_service_entry = service_indices.get(entry.source, {}).get(key) if entry.source in ("scoresaber", "beatleader") else None
        if own_service_entry is not None and own_service_entry.stars > 0:
            entry.memo_chart_known = own_service_entry.memo_chart_known
            entry.stars = own_service_entry.stars
            if own_service_entry.max_pp > 0:
                entry.max_pp = own_service_entry.max_pp
        entry.ss_stats = ss_stats.get(key)
        entry.bl_stats = bl_stats.get(key)
        own_match = ss_match if entry.source == "scoresaber" else bl_match if entry.source == "beatleader" else None
        if own_match is not None:
            entry.player_pp = own_match[0]

        if not entry.bl_leaderboard_id:
            entry.bl_leaderboard_id = bl_leaderboard_idx.get(key, "")
        if entry.bl_leaderboard_id and not entry.beatleader_page_url:
            entry.beatleader_page_url = f"https://beatleader.com/leaderboard/global/{entry.bl_leaderboard_id}"
        if not entry.beatleader_replay_url:
            entry.beatleader_replay_url = bl_replay_idx.get(key, "")
