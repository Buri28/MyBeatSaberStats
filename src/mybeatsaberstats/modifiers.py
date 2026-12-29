"""スコアの修飾子（modifiers）の読み方と、クリアかどうかの判定。

★統計の Clears / NF / SS / NA と、プレイリストの ✔ / NF / ✖ は、ここの判定にそろえる。

修飾子ごとの扱い（1 つずつ決めている）:
- NF (No Fail)        … クリアにしない。NF 列に数える（最優先）。
- SS (Slower Song)    … クリアにしない。SS 列に数える。
- NA (No Arrows)      … クリアにしない。NA 列に数える。
- それ以外（FS / SF / GN / DA / BE / NB / NO / PM / SC / IF / OD / OP / ZM など）… クリアとして数える。
  曲を最後まで通常の速さ・通常のノーツで遊んでいるため。
両方付いていたら NF > SS > NA の順で 1 つの列に入れる（ScoreSaber と BeatLeader で同じ）。
"""
from __future__ import annotations

import re
from typing import Literal

PlayKind = Literal["clear", "nf", "ss", "na"]

_SEPARATORS = re.compile(r"[,\s;|]+")


def parse_modifiers(raw: object) -> set[str]:
    """修飾子の文字列を 1 つずつの集合にする。

    ScoreSaber / BeatLeader とも普段は "NF,FS" のようにカンマ区切り。
    区切りが無く 3 文字以上なら（古い形式の "NFFS" など）2 文字ずつに分ける。
    """
    if raw is None:
        return set()
    if isinstance(raw, (list, tuple, set)):
        return {str(m).strip().upper() for m in raw if str(m).strip()}
    text = str(raw).strip().upper()
    if not text:
        return set()
    if _SEPARATORS.search(text):
        return {part for part in _SEPARATORS.split(text) if part}
    if len(text) > 2 and len(text) % 2 == 0:
        return {text[i:i + 2] for i in range(0, len(text), 2)}
    return {text}


def classify_play(modifiers: object) -> PlayKind:
    """修飾子から、クリア / NF / SS / NA のどれに数えるかを返す。"""
    mods = modifiers if isinstance(modifiers, set) else parse_modifiers(modifiers)
    if "NF" in mods:
        return "nf"
    if "SS" in mods:
        return "ss"
    if "NA" in mods:
        return "na"
    return "clear"


def format_modifiers(modifiers: object) -> str:
    """表示用に "NF,FS" の形へ整える（元の並び順を保つ）。"""
    if modifiers is None:
        return ""
    text = str(modifiers).strip().upper() if not isinstance(modifiers, (list, tuple, set)) else ",".join(
        str(m).strip().upper() for m in modifiers
    )
    if not text:
        return ""
    if _SEPARATORS.search(text):
        return ",".join(part for part in _SEPARATORS.split(text) if part)
    if len(text) > 2 and len(text) % 2 == 0:
        return ",".join(text[i:i + 2] for i in range(0, len(text), 2))
    return text


# AccSaber Reloaded のスコアは modifierIds（ID の一覧）で持つ。対応は公開 API の /v1/modifiers（2026-12-29 に取得）。
_ACCSABER_MODIFIER_CODES = {
    "846fabf6-b331-4c26-9964-e0aa648777bc": "NF",
    "61de395c-43a3-4b0a-a2bb-773e91a6e52a": "NO",
    "c87e7432-bfd2-453f-a6cc-fd5c0e58ba7a": "NB",
    "773ad9b1-90fa-4d43-b2f9-2e516f0582a7": "SS",
    "49bfdaec-8fa0-4449-9596-1e25e23ba9c1": "FS",
    "edaef1d2-8d4c-4327-8a89-85f9ba5550d1": "GN",
    "40bd4b07-936e-41ab-a4d5-2edaa193e425": "DA",
    "c156e2d8-6852-4488-8e73-927f44e6ed93": "PM",
    "76f58934-3f00-473d-8a8a-5d8ae4c1ed09": "SF",
    "019dbb49-6a7f-74c0-b442-43c17958d045": "IF",
    "019e25f7-c77b-7e50-babf-27e44ae1edd3": "OP",
    "019fd24c-c7f7-7feb-a21d-9e6031afffb3": "SA",
    "e142c5c7-e438-49a4-97c5-82315f3ecba3": "SC",
}


def accsaber_mods(modifier_ids: object) -> str:
    """AccSaber Reloaded の modifierIds を "NF,FS" の形にする。対応表に無い ID は "??" にする。"""
    if not isinstance(modifier_ids, list):
        return ""
    return ",".join(_ACCSABER_MODIFIER_CODES.get(str(i), "??") for i in modifier_ids)
