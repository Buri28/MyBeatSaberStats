"""Read Beat Saber's cumulative playtime from the local Steam client."""

from __future__ import annotations

import os
import re
from pathlib import Path


_BEAT_SABER_APP_ID = "620980"
_STEAM_ID64_BASE = 76561197960265728
_VDF_TOKEN = re.compile(r'\s+|//[^\r\n]*|"((?:[^"\\]|\\.)*)"|[{}]|[^\s{}"]+|.', re.DOTALL)


def _steam_root() -> Path | None:
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam") as key:
            steam_path, _ = winreg.QueryValueEx(key, "SteamPath")
            if isinstance(steam_path, str) and steam_path:
                path = Path(steam_path)
                if path.is_absolute() and path.is_dir():
                    return path
    except (ImportError, OSError, ValueError):
        pass

    for path in (
        Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / "Steam",
        Path(r"C:\Program Files\Steam"),
    ):
        try:
            if path.is_dir():
                return path
        except OSError:
            continue
    return None


def _parse_vdf(text: str) -> dict:
    root: dict = {}
    stack = [root]
    key = None
    for token in _VDF_TOKEN.finditer(text):
        raw = token[0]
        if raw.isspace() or raw.startswith("//"):
            continue
        if raw == "{":
            if key is None:
                raise ValueError("VDF object without a key")
            child: dict = {}
            stack[-1][key] = child
            stack.append(child)
            key = None
        elif raw == "}":
            if key is not None or len(stack) == 1:
                raise ValueError("Unexpected VDF closing brace")
            stack.pop()
        elif raw == '"':
            raise ValueError("Unterminated VDF string")
        else:
            value = token[1] if token[1] is not None else raw
            if key is None:
                key = value.casefold()
            else:
                stack[-1][key] = value
                key = None
    if len(stack) != 1 or key is not None:
        raise ValueError("Incomplete VDF")
    return root


def read_steam_playtime(steam_id: str) -> int | None:
    """Return minutes from the requested Steam account's localconfig.vdf, if available."""
    if not re.fullmatch(r"[0-9]{17}", steam_id):
        return None
    account_id = int(steam_id) - _STEAM_ID64_BASE
    if not 0 < account_id <= 0xFFFFFFFF:
        return None

    try:
        root = _steam_root()
        if root is None:
            return None
        path = root / "userdata" / str(account_id) / "config" / "localconfig.vdf"
        node = _parse_vdf(path.read_text(encoding="utf-8-sig"))
        for key in ("userlocalconfigstore", "software", "valve", "steam", "apps", _BEAT_SABER_APP_ID):
            node = node.get(key)
            if not isinstance(node, dict):
                return None
        value = node.get("playtime")
        if isinstance(value, str) and re.fullmatch(r"[0-9]+", value):
            return int(value)
    except (OSError, ValueError):
        return None
    return None
