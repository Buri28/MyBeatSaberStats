"""Beat Saber の CustomLevels に入っている譜面のハッシュを調べる。

BeatSaver で譜面が更新されるとハッシュが変わる（key は同じ）。key だけで
「ダウンロード済み」と判定すると、古い版が入ったままでも新しい版を入れられない。
入っているフォルダのハッシュを BeatSaver の最新のハッシュと比べて、更新を見分ける。

ハッシュの出し方は SongCore と同じ（SongHashData.dat の値と照合して確かめた。
v2/v3 の Info.dat 381 件、v4 の Info.dat 60 件ですべて一致）。
- v2/v3：Info.dat の中身 → 各難易度の _beatmapFilename の中身（Info.dat に書かれた順）
- v4：Info.dat の中身 → audio.audioDataFilename の中身 → 各難易度の
  beatmapDataFilename・lightshowDataFilename の中身（同じファイルが続いても毎回足す）
無いファイルは飛ばす。

速さのため、SongCore が書いた UserData/SongCore/SongHashData.dat をまず使う。自分で計算した値は
cache/installed_level_hashes.json に残し、次の起動でも使う。
フォルダがそのファイルより新しい（ゲームの起動後に入れ替えた）ときだけ自分で計算する。
"""

from __future__ import annotations

import hashlib
import json
import threading
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Tuple

_INFO_NAMES = ("Info.dat", "info.dat")


def _read_info(level_dir: Path) -> Optional[Tuple[bytes, dict]]:
    for name in _INFO_NAMES:
        path = level_dir / name
        if path.is_file():
            raw = path.read_bytes()
            try:
                data = json.loads(raw.decode("utf-8-sig"))
            except Exception:
                return None
            if not isinstance(data, dict):
                return None
            return raw, data
    return None


def _hashed_file_names(info: dict) -> List[str]:
    names: List[str] = []
    if "_difficultyBeatmapSets" in info:
        for beatmap_set in info.get("_difficultyBeatmapSets") or []:
            for beatmap in (beatmap_set or {}).get("_difficultyBeatmaps") or []:
                names.append(str((beatmap or {}).get("_beatmapFilename") or ""))
        return names
    audio = info.get("audio") or {}
    names.append(str(audio.get("audioDataFilename") or ""))
    for beatmap in info.get("difficultyBeatmaps") or []:
        beatmap = beatmap or {}
        names.append(str(beatmap.get("beatmapDataFilename") or ""))
        names.append(str(beatmap.get("lightshowDataFilename") or ""))
    return names


def compute_level_hash(level_dir: Path) -> Optional[str]:
    """SongCore と同じ方法で譜面フォルダのハッシュ（大文字）を出す。読めなければ None。"""
    try:
        info = _read_info(level_dir)
        if info is None:
            return None
        raw, data = info
        digest = hashlib.sha1()
        digest.update(raw)
        for name in _hashed_file_names(data):
            if not name:
                continue
            path = level_dir / name
            if path.is_file():
                digest.update(path.read_bytes())
        return digest.hexdigest().upper()
    except Exception:
        return None


def _normalize_rel(rel: str) -> str:
    rel = rel.replace("/", "\\").strip()
    if rel.startswith(".\\"):
        rel = rel[2:]
    return rel.lower()


def load_songcore_hashes(beatsaber_dir: Path) -> Tuple[Dict[str, str], float]:
    """SongHashData.dat を読み、{CustomLevels 内のフォルダ名(小文字): ハッシュ} と更新時刻を返す。

    CustomLevels 直下以外（WIP など）は含めない。読めなければ空にする。
    """
    path = beatsaber_dir / "UserData" / "SongCore" / "SongHashData.dat"
    try:
        mtime = path.stat().st_mtime
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except Exception:
        return {}, 0.0
    if not isinstance(data, dict):
        return {}, 0.0
    prefix = "beat saber_data\\customlevels\\"
    result: Dict[str, str] = {}
    for rel, value in data.items():
        if not isinstance(value, dict):
            continue
        song_hash = str(value.get("songHash") or "").strip().upper()
        if not song_hash:
            continue
        norm = _normalize_rel(str(rel))
        if not norm.startswith(prefix):
            continue
        name = norm[len(prefix):]
        if not name or "\\" in name:
            continue
        result[name] = song_hash
    return result, mtime


class InstalledHashCache:
    """フォルダごとのハッシュを覚えておく。

    同じフォルダ（パスと更新時刻が同じ）は計算し直さない。計算した値は store_path に残し、
    次の起動でも使う（SongHashData.dat はゲームを起動するまで更新されないため）。
    計算は別スレッドからも呼ばれるので、中の記録は lock で守る。
    """

    def __init__(self, store_path: Optional[Path] = None) -> None:
        self._lock = threading.Lock()
        self._songcore_key: Tuple[str, float] = ("", 0.0)
        self._songcore: Dict[str, str] = {}
        self._songcore_mtime = 0.0
        self._computed: Dict[str, Tuple[float, Optional[str]]] = {}
        self._store_path = store_path
        self._store_loaded = False
        self._dirty = False
        # 計算が要るのに、まだ計算していないフォルダ（hash_of(compute=False) で見つかったもの）
        self._pending: Dict[str, Path] = {}

    def load_songcore(self, beatsaber_dir: Path) -> None:
        """SongHashData.dat を読む。前と同じファイル（パスと更新時刻）なら読み直さない。"""
        path = beatsaber_dir / "UserData" / "SongCore" / "SongHashData.dat"
        try:
            mtime = path.stat().st_mtime
        except OSError:
            mtime = 0.0
        key = (str(path).lower(), mtime)
        if key == self._songcore_key:
            return
        hashes, songcore_mtime = load_songcore_hashes(beatsaber_dir)
        with self._lock:
            self._songcore, self._songcore_mtime = hashes, songcore_mtime
            self._songcore_key = key

    def _load_store(self) -> None:
        if self._store_loaded:
            return
        self._store_loaded = True
        if self._store_path is None:
            return
        try:
            raw = json.loads(self._store_path.read_text(encoding="utf-8"))
        except Exception:
            return
        if not isinstance(raw, dict):
            return
        for key, value in raw.items():
            if isinstance(value, list) and len(value) == 2 and isinstance(value[0], (int, float)):
                song_hash = str(value[1]).upper() if value[1] else None
                self._computed.setdefault(str(key), (float(value[0]), song_hash))

    def save(self) -> None:
        """計算した値をファイルに残す（変わったときだけ）。"""
        if self._store_path is None:
            return
        with self._lock:
            if not self._dirty:
                return
            data = {k: [v[0], v[1]] for k, v in self._computed.items() if v[1]}
            self._dirty = False
        try:
            from ..fileio import atomic_write_text
            self._store_path.parent.mkdir(parents=True, exist_ok=True)
            atomic_write_text(self._store_path, json.dumps(data, separators=(",", ":")))
        except Exception:
            pass

    def remember(self, level_dir: Path, song_hash: Optional[str]) -> None:
        """自分で入れ替えたフォルダのハッシュを覚える。"""
        try:
            mtime = level_dir.stat().st_mtime
        except OSError:
            return
        with self._lock:
            self._load_store()
            self._computed[str(level_dir).lower()] = (mtime, (song_hash or "").upper() or None)
            self._pending.pop(str(level_dir).lower(), None)
            self._dirty = True

    def hash_of(self, level_dir: Path, compute: bool = True) -> Optional[str]:
        """フォルダのハッシュ。分からなければ None。

        compute=False のときは、計算が要っても計算せずに None を返し、pending に入れる
        （画面のスレッドで多くのフォルダを読んで固まらないように、別スレッドで計算する）。
        """
        try:
            mtime = level_dir.stat().st_mtime
        except OSError:
            return None
        key = str(level_dir).lower()
        with self._lock:
            self._load_store()
            cached = self._computed.get(key)
            if cached is not None and cached[0] == mtime:
                return cached[1]
            songcore_hash = self._songcore.get(level_dir.name.lower())
            if songcore_hash and self._songcore_mtime and mtime <= self._songcore_mtime:
                return songcore_hash
            if not compute:
                self._pending[key] = level_dir
                return None
        song_hash = compute_level_hash(level_dir)
        with self._lock:
            self._computed[key] = (mtime, song_hash)
            self._pending.pop(key, None)
            self._dirty = True
        return song_hash

    def take_pending(self) -> List[Path]:
        """計算待ちのフォルダを取り出す（取り出した分は待ちから消える）。"""
        with self._lock:
            dirs = list(self._pending.values())
            self._pending.clear()
        return dirs


def old_version_belongs_to_key(session, song_hash: str, beatsaver_key: str, api_base: str) -> bool:
    """古い版のハッシュが、その key の譜面のものか BeatSaver に問い合わせる。

    フォルダ名の先頭が key に見えるだけの別の譜面（例：「Bad (Michael Jackson)」）を
    上書きで消さないために使う。問い合わせに失敗したときは False（消さない）。
    """
    if not song_hash or not beatsaver_key:
        return False
    try:
        response = session.get(f"{api_base}/maps/hash/{song_hash}", timeout=20, headers={"Accept": "application/json"})
        if response.status_code != 200:
            return False
        data = response.json()
    except Exception:
        return False
    return str((data or {}).get("id") or "").strip().lower() == beatsaver_key.strip().lower()


def is_outdated(installed_hashes: Iterable[Optional[str]], latest_hash: str) -> bool:
    """入っている版が最新と違うと分かるときだけ True。

    同じ key のフォルダが複数あり、どれかが最新なら最新とみなす。
    ハッシュが読めないフォルダがあるときは、更新ありと決めつけない。
    """
    latest = (latest_hash or "").strip().upper()
    if not latest:
        return False
    hashes = list(installed_hashes)
    if not hashes:
        return False
    if any(h is None for h in hashes):
        return False
    return latest not in {str(h).upper() for h in hashes}
