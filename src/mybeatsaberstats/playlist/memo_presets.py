"""MapMemo quick inserts. Only exact map versions and characteristics share difficulties."""
import json

from ..ss_reweight_history import star_chain
from . import installed_maps

COLORS = {"Easy": "#35C878", "Normal": "#429AFF", "Hard": "#FF962E",
          "Expert": "#FF525D", "Expert+": "#BC78FF"}
SYMBOLS = "★☆⭐♥◆●◎○△×✓↑↓→←⚠"


def colored(name):
    return f"<color={COLORS[name]}>{name}</color>"


def _code_point(value):
    """MapMemo InputKeyManager.ParseHexOrDecimal: "0x..." or decimal, else 0."""
    s = str(value or "").strip()
    if s[:2].upper() == "U+":
        s = s[2:]  # MapMemo strips it, then parses the rest as decimal.
    try:
        v = int(s[2:], 16) if s[:2].lower() == "0x" else int(s, 10)
    except ValueError:
        return 0
    return v if 0 < v <= 0x10FFFF else 0


def mapmemo_emojis(memo_dir):
    """Emoji keys of UserData/MapMemo/#key_bindings.json, as MapMemo builds them.

    Mirrors InputKeyManager.GetSupportedEmojiMap: Emoji-type keys with ranges,
    excluded code points removed, ranges over 2000 skipped. {} if not installed.
    """
    if not memo_dir:
        return {}
    try:
        data = json.loads((memo_dir / "#key_bindings.json").read_text(encoding="utf-8-sig"))
        keys = data.get("keys") or []
        excluded = {_code_point(v) for v in data.get("excluded") or []}
    except (OSError, ValueError, AttributeError, TypeError):
        return {}
    result = {}
    for key in keys:
        if not isinstance(key, dict) or str(key.get("type", "")).lower() != "emoji":
            continue
        emojis = []
        for r in key.get("ranges") or []:
            if not isinstance(r, dict):
                continue
            start, end = _code_point(r.get("start")), _code_point(r.get("end"))
            if start <= 0 or end < start or end - start > 2000:
                continue
            emojis.extend(chr(cp) for cp in range(start, end + 1)
                          if cp not in excluded and not 0xD800 <= cp <= 0xDFFF)
        if emojis:
            result[str(key.get("label") or emojis[0])] = emojis
    return result


def _local_names(dirs, digest, mode):
    for folder in dirs:
        if installed_maps.compute_level_hash(folder) != digest:
            continue
        try:
            _, data = installed_maps._read_info(folder)
            charts = [(d.get("characteristic"), d.get("difficulty"))
                      for d in data.get("difficultyBeatmaps", [])]
            for group in data.get("_difficultyBeatmapSets", []):
                charts.extend((group.get("_beatmapCharacteristicName"), d.get("_difficulty"))
                              for d in group.get("_difficultyBeatmaps", []))
            modes = {kind for kind, name in charts if kind and name}
            if not mode and len(modes) == 1:
                mode = next(iter(modes))
            names = {str(n).replace("ExpertPlus", "Expert+") for kind, n in charts if kind == mode}
            return mode, names & COLORS.keys()
        except (OSError, AttributeError, TypeError, ValueError):
            continue
    return mode, set()


def _ranked_names(cache, digest, mode):
    # Read only when the map isn't installed. Playlist loaders can supply default modes
    # or difficulties for incomplete records, which aren't evidence for a difficulty.
    for source in ("scoresaber", "beatleader"):
        try:
            data = json.loads((cache / f"{source}_ranked_maps.json").read_bytes())
            if source == "scoresaber":
                for item in data.get("leaderboards", data).values():
                    if not isinstance(item, dict) or str(item.get("songHash")).upper() != digest:
                        continue
                    d = item.get("difficulty") or {}
                    if str(d.get("gameMode")).removeprefix("Solo") != mode:
                        continue
                    name = {1: "Easy", 3: "Normal", 5: "Hard", 7: "Expert", 9: "ExpertPlus"}.get(d.get("difficulty"))
                    if name and (not d.get("difficultyRaw") or f"_{name}_" in d["difficultyRaw"]):
                        yield name
            else:
                for page in data.get("pages", []):
                    for item in page["data"]["data"]:
                        if str((item.get("song") or {}).get("hash")).upper() != digest:
                            continue
                        d = item.get("difficulty") or {}
                        if d.get("modeName") == mode:
                            yield d.get("difficultyName")
        except (OSError, ValueError, AttributeError, TypeError, KeyError):
            continue


def difficulty_lines(entry, datasets, dirs, cache):
    """その譜面にある難易度名を 1 行ずつ。導入済みなら Info.dat、無ければ一覧とランク譜面のキャッシュから調べる。"""
    digest, mode = entry.song_hash.upper(), entry.mode
    mode, names = _local_names(dirs, digest, mode if entry.memo_chart_known else "")
    if not mode:
        return ""
    if not names:
        names = {item.difficulty for group in ([entry], *datasets) for item in group
                 if (item.song_hash or "").upper() == digest and item.mode == mode and item.memo_chart_known}
        names.update(_ranked_names(cache, digest, mode))
        names = {"Expert+" if name == "ExpertPlus" else name for name in names}
    return "\n".join(colored(name) for name in COLORS if name in names)


def reweight_lines(events):
    """リウェイトの推移（ss_reweight_history.chart_history の値）を、メモに入れる形にする。"""
    return "\n".join(colored(name) + "→".join(f"⭐{star}" for star in star_chain(changes))
                     for name, changes in events.items())
