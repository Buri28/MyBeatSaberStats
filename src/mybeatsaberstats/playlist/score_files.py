"""プレイヤースコア・BeatLeader 譜面一覧のファイルを、一覧に使用する項目だけに絞って読み込む。

元の JSON は 1 ファイルで数十 MB あり、解析だけで 1 秒以上かかる（解析中は画面の処理も止まる）。
初回に使用する項目だけを抜き出し、``cache/playlist_index/`` に保存する。元のファイルの更新日時とサイズが
変わるまで、アプリの再起動後もこの小さいファイルを使用する。実行中は読み込んだ内容をメモリで使い回す。

SQLite は使用しない。一覧は毎回すべての譜面とスコアを突き合わせるため、索引による検索の利点が無い。
約 23,000 件の BeatLeader スコアで、元の JSON 1,094 ms に対し、SQLite 104 ms、この形式 75 ms だった（2026-12-26 に計測）。
配布済みの exe にも sqlite3 は入っていない。

保存したファイルは元の JSON からいつでも作り直せるため、壊れていた場合・書き込めない場合は元の JSON を使用する。
返す辞書は使い回すため、呼び出し側で書き換えないこと。
"""
from __future__ import annotations

import json
import threading
import zlib
from collections import OrderedDict
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from ..fileio import atomic_write_bytes

INDEX_DIR_NAME = "playlist_index"
#: 抜き出す項目を変更したら増やす（古い形式のファイルは作り直される）
FORMAT_VERSION = 4
#: メモリに残すファイルの数。SS（PPv2 / PPv3）・BL のスコアと BL 譜面一覧で 4 件。プレイヤーを切り替えた分は古い順に捨てる
_MAX_MEMORY = 5

Signature = Tuple[int, int]


class SharedScores(dict):
    """読み込んだスコア（id → スコア）。スコアから作った索引も一緒に使い回す。"""

    def __init__(self, *args: Any) -> None:
        super().__init__(*args)
        self.indexes: Dict[str, dict] = {}


def score_index(scores: Dict[str, dict], build: Callable[[Dict[str, dict]], dict]) -> dict:
    """build(scores) の結果を返す。使い回しているスコアなら、作った索引も使い回す。"""
    if not isinstance(scores, SharedScores):
        return build(scores)
    index = scores.indexes.get(build.__name__)
    if index is None:
        index = scores.indexes[build.__name__] = build(scores)
    return index


# ── 抜き出す項目 ──────────────────────────────────────────────────────

_SS_SCORE = ("id", "pp", "baseScore", "modifiers", "rank", "timeSet", "fullCombo", "hasReplay", "missedNotes", "badCuts")
_SS_BOARD = ("songHash", "maxScore")
_SS_DIFF = ("difficulty", "difficultyRaw", "gameMode")

_BL_SCORE = (
    "id", "originalId", "pp", "baseScore", "modifiers", "accuracy", "rank", "timeset",
    "fullCombo", "replaysWatched", "leaderboardId", "missedNotes", "badCuts",
)

_MAP = ("id", "attempts")
_MAP_SONG = ("hash", "name", "author", "mapper", "duration", "bpm")
_CHART = ("difficultyName", "modeName", "njs", "nps")
_MAP_DIFF = ("stars", "rankedTime", "qualifiedTime", "nominatedTime", *_CHART)


def _pick(source: dict, names: Tuple[str, ...]) -> list:
    get = source.get
    return [get(name) for name in names]


def _ss_row(key: str, entry: dict) -> list:
    board = entry.get("leaderboard") or {}
    return [key, *_pick(entry.get("score") or {}, _SS_SCORE), *_pick(board, _SS_BOARD),
            *_pick(board.get("difficulty") or {}, _SS_DIFF)]


def _ss_entry(row: list) -> dict:
    end = 1 + len(_SS_SCORE)
    board = dict(zip(_SS_BOARD, row[end:end + len(_SS_BOARD)]))
    board["difficulty"] = dict(zip(_SS_DIFF, row[end + len(_SS_BOARD):]))
    return {"score": dict(zip(_SS_SCORE, row[1:end])), "leaderboard": board}


def _bl_row(key: str, entry: dict) -> list:
    board = entry.get("leaderboard") or {}
    diff = board.get("difficulty") or {}
    return [key, *_pick(entry, _BL_SCORE), board.get("id"), (board.get("song") or {}).get("hash"),
            (board.get("song") or {}).get("bpm"), *_pick(diff, _CHART)]


def _bl_entry(row: list) -> dict:
    entry = dict(zip(_BL_SCORE, row[1:1 + len(_BL_SCORE)]))
    entry["leaderboard"] = {
        "id": row[-7],
        "song": {"hash": row[-6], "bpm": row[-5]},
        "difficulty": dict(zip(_CHART, row[-4:])),
    }
    return entry


def _map_row(item: dict) -> list:
    return [*_pick(item, _MAP), *_pick(item.get("song") or {}, _MAP_SONG),
            *_pick(item.get("difficulty") or {}, _MAP_DIFF)]


def _map_entry(row: list) -> dict:
    return {
        **dict(zip(_MAP, row[0:2])),
        "song": dict(zip(_MAP_SONG, row[2:2 + len(_MAP_SONG)])),
        "difficulty": dict(zip(_MAP_DIFF, row[2 + len(_MAP_SONG):])),
    }


def _bl_ranked_items(raw: dict) -> List[dict]:
    items: List[dict] = []
    for page in raw.get("pages", []):
        page_data = page.get("data", {})
        inner = page_data.get("data", []) if isinstance(page_data, dict) else None
        if isinstance(inner, list):
            items.extend(inner)
    return items


#: 種類 → (項目数, 元の JSON から行を作る, 行から値を作る)
_KINDS: Dict[str, Tuple[int, Callable[[dict], list], Callable[[list], Any]]] = {
    "ss_scores": (
        1 + len(_SS_SCORE) + len(_SS_BOARD) + len(_SS_DIFF),
        lambda raw: [_ss_row(key, entry) for key, entry in (raw.get("scores") or {}).items()],
        lambda rows: SharedScores((row[0], _ss_entry(row)) for row in rows),
    ),
    "bl_scores": (
        1 + len(_BL_SCORE) + 7,
        lambda raw: [_bl_row(key, entry) for key, entry in (raw.get("scores") or {}).items()],
        lambda rows: SharedScores((row[0], _bl_entry(row)) for row in rows),
    ),
    "bl_ranked": (
        len(_MAP) + len(_MAP_SONG) + len(_MAP_DIFF),
        lambda raw: [_map_row(item) for item in _bl_ranked_items(raw)],
        lambda rows: [_map_entry(row) for row in rows],
    ),
}


# ── 読み込み ──────────────────────────────────────────────────────────

_memory: "OrderedDict[Tuple[str, str], Tuple[Signature, Any]]" = OrderedDict()
_memory_lock = threading.Lock()
#: ファイルごとのロック。同じファイルを複数のスレッドで同時に解析しない
_file_locks: Dict[str, threading.Lock] = {}


def signature(path: Path) -> Optional[Signature]:
    """ファイルが更新されたかを判定するための値（更新日時とサイズ）。無ければ None。"""
    try:
        stat = path.stat()
    except OSError:
        return None
    return stat.st_mtime_ns, stat.st_size


def index_path(path: Path) -> Path:
    """path を絞り込んだファイルの保存先（PPv3 の scoresaber_r2 フォルダは、その中に作成する）。"""
    return path.parent / INDEX_DIR_NAME / path.name


# 再シリアライズを避けるため、末尾の CRC フィールドより前のバイト列を検査する。
_CRC_FIELD = b',"crc32":'


def _crc_suffix(body: bytes | memoryview) -> bytes:
    return _CRC_FIELD + str(zlib.crc32(body)).encode("ascii") + b"}"


def _load_index(path: Path, kind: str, sig: Signature) -> Optional[list]:
    try:
        raw = index_path(path).read_bytes()
        end = raw.rfind(_CRC_FIELD)
        if end < 0 or raw[end:] != _crc_suffix(memoryview(raw)[:end]):
            return None
        data = json.loads(raw)
        if data["version"] != FORMAT_VERSION or data["kind"] != kind or data["source"] != list(sig):
            return None
        rows = data["rows"]
        if not isinstance(rows, list) or type(data["count"]) is not int or data["count"] != len(rows):
            return None
        width = _KINDS[kind][0]
        # 元データにない項目は None のまま保持する。スコア辞書のキーは重複不可。
        keys = set()
        for row in rows:
            if not isinstance(row, list) or len(row) != width:
                return None
            if kind != "bl_ranked":
                if not isinstance(row[0], str) or row[0] in keys:
                    return None
                keys.add(row[0])
        return rows
    except Exception:  # noqa: BLE001
        pass
    return None


def _save_index(path: Path, kind: str, sig: Signature, rows: list) -> None:
    payload = {"version": FORMAT_VERSION, "kind": kind, "source": list(sig), "count": len(rows), "rows": rows}
    try:
        body = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))[:-1].encode("utf-8")
        atomic_write_bytes(index_path(path), body + _crc_suffix(body))
    except Exception:  # noqa: BLE001
        pass  # 保存できなくても表示はできる（次回も元の JSON を読む）


def _read(path: Path, kind: str, sig: Signature) -> Tuple[Any, bool]:
    """(値, sig の時点の内容だと確かめられたか) を返す。"""
    _, to_rows, from_rows = _KINDS[kind]
    rows = _load_index(path, kind, sig)
    if rows is not None:
        try:
            return from_rows(rows), True
        except Exception:  # noqa: BLE001
            pass  # 行の形が壊れている。元の JSON から作り直す
    rows = to_rows(json.loads(path.read_text(encoding="utf-8")))
    # 読んでいる間に更新された場合は、どちらの内容か分からないため保存しない
    stable = signature(path) == sig
    if stable:
        _save_index(path, kind, sig, rows)
    return from_rows(rows), stable


def load(path: Path, kind: str) -> Any:
    """path を読み込む。更新されていなければ、前に読み込んだ同じ値を返す。読めなければ例外。"""
    key = (kind, str(path))
    with _memory_lock:
        lock = _file_locks.setdefault(str(path), threading.Lock())
    with lock:
        sig = signature(path)
        if sig is None:
            raise FileNotFoundError(path)
        with _memory_lock:
            found = _memory.get(key)
            if found is not None and found[0] == sig:
                _memory.move_to_end(key)
                return found[1]
        value, stable = _read(path, kind, sig)
        if stable:
            with _memory_lock:
                _memory[key] = (sig, value)
                _memory.move_to_end(key)
                while len(_memory) > _MAX_MEMORY:
                    _memory.popitem(last=False)
        return value


def load_scores(path: Path, kind: str) -> Dict[str, dict]:
    """プレイヤースコア（id → スコア）を読み込む。無い・読めない場合は空。"""
    try:
        return load(path, kind)
    except Exception:  # noqa: BLE001
        return {}
