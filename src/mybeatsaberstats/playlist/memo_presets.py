"""MapMemo quick inserts. Only exact map versions and characteristics share difficulties."""
import json
import math

from ..ss_reweight_history import SHORT_NAMES
from ..ss_realm import mode_cache_dir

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


def ranked_lines(cache, digest, mode, pp_mode):
    """Read only the requested realm's current ranked leaderboards."""
    if not digest or not mode:
        return ""
    path = mode_cache_dir(cache, pp_mode) / "scoresaber_ranked_maps.json"
    try:
        data = json.loads(path.read_bytes())
        boards = data.get("leaderboards", data).values()
    except (OSError, ValueError, AttributeError):
        return ""
    digest = digest.upper()
    ratings = {}
    names = dict(zip((1, 3, 5, 7, 9), COLORS))
    for board in boards:
        if not isinstance(board, dict) or str(board.get("songHash") or "").upper() != digest:
            continue
        diff = board.get("difficulty")
        if not isinstance(diff, dict) or str(diff.get("gameMode")).removeprefix("Solo") != mode:
            continue
        code = diff.get("difficulty")
        name = names.get(code) if type(code) is int else None
        stars = board.get("stars")
        if not name or board.get("ranked") is not True or type(stars) not in (float, int):
            continue
        if stars > 0 and math.isfinite(stars):
            ratings[name] = stars
    return "\n".join(f"{colored(name)} ⭐{ratings[name]:.2f}" for name in COLORS if name in ratings)


def reweight_lines(history):
    """リウェイト履歴（ss_reweight_history.lookup_history の値）を、メモに入れる形にする。"""
    return "\n".join(f"<color={COLORS[name]}>{SHORT_NAMES[name]}</color>" + "→".join(parts)
                     for name, parts in history.items())


def in_memo(body, name, parts):
    """メモの本文に同じ推移があるか。以前の形式（N・H の後の空白なし、難易度名の省略・(v2.9) なし）で挿入した行も対象にする。"""
    line = reweight_lines({name: parts})
    if line in body or line.replace(" </color>", "</color>") in body:
        return True
    old = colored(name) + "→".join(part.removesuffix("(v2.9)") for part in parts)
    return not parts[-1].endswith("(v3)") and old in body
