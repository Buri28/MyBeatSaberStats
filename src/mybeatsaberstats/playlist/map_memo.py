"""MapMemo（Beat Saber の MOD）のメモファイルの読み書き。GUI には依存しない。

形式は MapMemo の MemoRepository / MemoEntry に合わせる。
- 置き場所は <Beat Saber>/UserData/MapMemo、ファイル名は {HASH}({songName} - {levelAuthor} [{bsrCode}]).json。
- MapMemo は `{HASH}(*.json` の前方一致で最初の1件を読むので、括弧の中は短縮してもよい。
- 更新するときは JSON の該当する値の文字だけを差し替え、ほかの項目・書式・BOM はそのまま残す。
"""

from __future__ import annotations

import json
import os
import re
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

# MapMemo の入力欄の行数の上限（MemoEditModalController.MAX_LINES）
MAX_LINES = 5

STATUS_NONE = "none"            # メモのファイルが無い
STATUS_OK = "ok"                # 1件だけあり、読めた
STATUS_DUPLICATE = "duplicate"  # 同じハッシュのファイルが複数ある
STATUS_BROKEN = "broken"        # 読めない・形式が違う

RESULT_UNCHANGED = "unchanged"
RESULT_CREATED = "created"
RESULT_UPDATED = "updated"
RESULT_DELETED = "deleted"

CONFLICT_UPDATED = "updated"
CONFLICT_CREATED = "created"
CONFLICT_DELETED = "deleted"

_BOM = b"\xef\xbb\xbf"
_HASH_RE = re.compile(r"[0-9A-Fa-f]{40}")
_FILE_RE = re.compile(r"([0-9A-Fa-f]{40})\(.*\.json", re.IGNORECASE | re.DOTALL)
_TOKEN_RE = re.compile(r"<[^<>\n]+>|.", re.DOTALL)
_WS_RE = re.compile(r"[ \t\r\n]*")
# パス全体は MAX_PATH（終端を除いて 259）、ファイル名は 255 文字（UTF-16）に収める
_MAX_PATH_CHARS = 259
_MAX_NAME_CHARS = 255


class MemoBlocked(Exception):
    """重複・破損などで、上書きも削除もしてはいけない。"""


class MemoConflict(Exception):
    """開いたときと保存直前でディスクの内容が違う。current を確認済みとして渡すと続けられる。"""

    def __init__(self, kind: str, current: "MemoState") -> None:
        super().__init__(kind)
        self.kind = kind
        self.current = current


@dataclass(frozen=True)
class MemoFile:
    path: Path
    mtime_ns: int
    size: int


@dataclass(frozen=True)
class SongInfo:
    song_hash: str
    song_name: str = ""
    song_author: str = ""
    level_author: str = ""
    bsr_code: str = ""


@dataclass(frozen=True)
class MemoState:
    """ある時点のディスク上のメモ。"""

    status: str
    text: str = ""
    path: Optional[Path] = None
    raw: bytes = b""
    reason: str = ""
    # JSON の updatedAt（UNIX 時刻の ns）。無い・読めないときは None
    updated_ns: Optional[int] = field(default=None, compare=False)
    reason_ja: str = ""

    @property
    def editable(self) -> bool:
        return self.status in (STATUS_NONE, STATUS_OK)


def is_blank(text: str) -> bool:
    return not text.strip()


def normalize_hash(value: Any) -> Optional[str]:
    """40 桁の16進なら大文字にして返す。それ以外はパスに使わせないよう None。"""
    text = str(value or "")
    return text.upper() if _HASH_RE.fullmatch(text) else None


def memo_dir_for(beatsaber_dir: str) -> Path:
    return Path(beatsaber_dir) / "UserData" / "MapMemo"


# ── 一覧・読み込み ─────────────────────────────────────────────────────────


def scan_memo_dir(memo_dir: Path) -> Dict[str, List[MemoFile]]:
    """フォルダを1回だけ列挙し、ハッシュ（大文字）→ メモファイルの索引を作る。

    フォルダが無ければ空。列挙できなければ OSError（「無い」とは区別する）。
    """
    index: Dict[str, List[MemoFile]] = {}
    try:
        with os.scandir(memo_dir) as entries:
            for entry in entries:
                match = _FILE_RE.fullmatch(entry.name)
                if match is None or entry.is_dir():
                    continue
                try:
                    stat = entry.stat()
                except FileNotFoundError:
                    continue
                index.setdefault(match.group(1).upper(), []).append(
                    MemoFile(Path(entry.path), stat.st_mtime_ns, stat.st_size)
                )
    except FileNotFoundError:
        return {}
    return index


def _top_level_members(text: str) -> Tuple[Dict[str, Tuple[Any, int, int]], int, int]:
    """JSON オブジェクト直下の {小文字の名前: (値, 開始, 終了)} と、最後の値の終わり・閉じ括弧の位置を返す。

    Newtonsoft.Json と同じく、名前は大文字小文字を区別せず、同じ名前は後のものを使う。
    """
    decoder = json.JSONDecoder(strict=False)
    members: Dict[str, Tuple[Any, int, int]] = {}

    def skip(pos: int) -> int:
        match = _WS_RE.match(text, pos)
        return match.end() if match else pos

    pos = skip(0)
    if text[pos:pos + 1] != "{":
        raise ValueError("the JSON root is not an object")
    pos = skip(pos + 1)
    last_end = pos
    while text[pos:pos + 1] != "}":
        if text[pos:pos + 1] != '"':
            raise ValueError("invalid JSON")
        name, pos = decoder.raw_decode(text, pos)
        pos = skip(pos)
        if text[pos:pos + 1] != ":":
            raise ValueError("invalid JSON")
        start = skip(pos + 1)
        value, last_end = decoder.raw_decode(text, start)
        members[name.lower()] = (value, start, last_end)
        pos = skip(last_end)
        if text[pos:pos + 1] == ",":
            pos = skip(pos + 1)
            if text[pos:pos + 1] != '"':
                raise ValueError("invalid JSON")
        elif text[pos:pos + 1] != "}":
            raise ValueError("invalid JSON")
    if skip(pos + 1) != len(text):
        raise ValueError("invalid JSON")
    return members, last_end, pos


def _decode(raw: bytes) -> str:
    return (raw[len(_BOM):] if raw.startswith(_BOM) else raw).decode("utf-8")


def load_files(files: List[MemoFile]) -> MemoState:
    """索引の1曲分（同じハッシュのファイル）を読む。"""
    if not files:
        return MemoState(STATUS_NONE)
    if len(files) > 1:
        names = "\n".join(sorted(f.path.name for f in files))
        return MemoState(
            STATUS_DUPLICATE,
            reason=f"{len(files)} memo files exist for this map, so it cannot be edited here.\n{names}",
            reason_ja=f"このマップのメモファイルが {len(files)} 件あるため、ここでは編集できません。\n{names}",
        )
    path = files[0].path
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        return MemoState(STATUS_NONE)
    except OSError as exc:
        return MemoState(
            STATUS_BROKEN, path=path,
            reason=f"The memo file cannot be read: {exc}",
            reason_ja=f"メモファイルを読み込めません。\n{exc}",
        )
    try:
        members, _, _ = _top_level_members(_decode(raw))
    except (ValueError, RecursionError) as exc:
        detail = str(exc)
        detail_ja = {
            "the JSON root is not an object": "JSON のルートがオブジェクトではありません",
            "invalid JSON": "無効な JSON",
        }.get(detail, detail)
        return MemoState(
            STATUS_BROKEN, path=path, raw=raw,
            reason=f"The memo file is not a valid memo ({detail}).\n{path.name}",
            reason_ja=f"メモファイルの形式が正しくありません（{detail_ja}）。\n{path.name}",
        )
    memo = members.get("memo", (None,))[0]
    if memo is not None and not isinstance(memo, str):
        return MemoState(
            STATUS_BROKEN, path=path, raw=raw,
            reason=f"The memo file is not a valid memo (\"memo\" is not text).\n{path.name}",
            reason_ja=f"メモファイルの形式が正しくありません（memo が文字列ではありません）。\n{path.name}",
        )
    updated_ns = parse_updated_at(members.get("updatedat", (None,))[0])
    return MemoState(STATUS_OK, text=memo or "", path=path, raw=raw, updated_ns=updated_ns)


def load_memo(memo_dir: Path, song_hash: str) -> MemoState:
    """ディスクを列挙し直して1曲分のメモを読む（編集の開始時・保存直前に使う）。"""
    normalized = normalize_hash(song_hash)
    if normalized is None:
        return MemoState(STATUS_BROKEN, reason="This map has no valid hash.")
    try:
        files = scan_memo_dir(memo_dir).get(normalized, [])
    except OSError as exc:
        return MemoState(STATUS_BROKEN, reason=f"The MapMemo folder cannot be read: {exc}")
    return load_files(files)


# ── 並べ替え・検索 ─────────────────────────────────────────────────────────

# 並びの区分（昇順・降順のどちらでもこの順）
SORT_MEMO = 0      # 本文のあるメモ
SORT_PROBLEM = 1   # 重複・破損
SORT_NONE = 2      # メモ無し・空白だけのメモ

_DATE_RE = re.compile(
    r"([0-9]{4})-([0-9]{2})-([0-9]{2})(?:[T ]([0-9]{2}):([0-9]{2})(?::([0-9]{2})(?:\.([0-9]+))?)?)?"
    r"\s*(?:[Zz]|([+-])([0-9]{2}):?([0-9]{2}))?"
)
_EPOCH = datetime(1970, 1, 1)
# ゲーム内の表示（TextMeshPro）がタグとして扱う名前。<3 や <名前> のような文字は本文として残す
_TAG_RE = re.compile(
    r"<(?:#[0-9A-Fa-f]{3,8}|/?(?P<name>align|allcaps|alpha|a|br|b|color|cr|cspace|duospace|font-weight|font|gradient|"
    r"indent|i|line-height|line-indent|link|lowercase|margin-left|margin-right|margin|mark|material|mspace|nbsp|nobr|noparse|"
    r"page|pos|rotate|scale|shy|size|smallcaps|space|sprite|strikethrough|style|sub|sup|s|uppercase|u|voffset|width|"
    r"zwsp)(?:[ \t]*=[^<>\n]*|[ \t]+[a-z]+=[^<>\n]*)?[ \t]*/?)>",
    re.IGNORECASE,
)


def parse_updated_at(value: Any) -> Optional[int]:
    """updatedAt を UNIX 時刻の ns にする。オフセットが無ければ UTC とみなす。読めなければ None。"""
    match = _DATE_RE.fullmatch(value.strip()) if isinstance(value, str) else None
    if match is None:
        return None
    year, month, day, hour, minute, second, fraction, sign, off_hour, off_minute = match.groups()
    if year == "0001":  # .NET の DateTime の初期値（日時が入っていない）
        return None
    try:
        moment = datetime(int(year), int(month), int(day), int(hour or 0), int(minute or 0), int(second or 0))
    except ValueError:
        return None
    seconds = (moment - _EPOCH) // timedelta(seconds=1)
    if sign:
        if int(off_hour) > 23 or int(off_minute) > 59:
            return None
        offset = int(off_hour) * 3600 + int(off_minute) * 60
        seconds += -offset if sign == "+" else offset
    return seconds * 1_000_000_000 + int((fraction or "")[:9].ljust(9, "0"))


def sort_key(files: List[MemoFile], state: MemoState) -> Tuple[int, int]:
    """(区分, 更新日時の ns)。日時で並べるのは本文のあるメモだけ。"""
    if not state.editable:
        return (SORT_PROBLEM, 0)
    if state.status == STATUS_NONE or is_blank(state.text):
        return (SORT_NONE, 0)
    return (SORT_MEMO, files[0].mtime_ns if state.updated_ns is None else state.updated_ns)


def searchable_text(text: str) -> str:
    """タグを除き、大文字・小文字の違いを無くした検索用の本文。"""
    def repl(match: "re.Match[str]") -> str:
        name = (match.group("name") or "").lower()
        return "\n" if name in ("br", "cr") else " " if name in ("space", "nbsp") else ""
    return _TAG_RE.sub(repl, text).casefold()


def search_keywords(query: str) -> List[str]:
    return query.casefold().split()


def matches_keywords(texts: Tuple[str, ...], keywords: List[str]) -> bool:
    """どれか1件の本文に、全部の語があるか。"""
    return any(all(keyword in text for keyword in keywords) for text in texts)


# ── 本文の整形 ─────────────────────────────────────────────────────────────


def normalize_newlines(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "\n")


def merge_edited_text(original: str, shown: str, edited: str) -> str:
    """入力欄の内容から保存する本文を作る。

    original は読み込んだ本文、shown は入力欄に入れた直後の内容、edited は保存時の内容。
    変わっていない部分は original の文字を残し、新しく入力した部分だけ半角の山括弧を U+27E8 / U+27E9 にする。
    （入力欄は NBSP などを普通の空白にして返すので、変わっていない部分は original から取る）
    """
    if edited == shown:
        return original
    base = normalize_newlines(original)
    if len(base) != len(shown):
        base = shown
    # タグは1つのまとまりとして比べ、既存のタグと隣に入力した山括弧を取り違えないようにする
    old, new = _TOKEN_RE.findall(shown), _TOKEN_RE.findall(edited)
    limit = min(len(old), len(new))
    head = 0
    while head < limit and old[head] == new[head]:
        head += 1
    tail = 0
    while tail < limit - head and old[-1 - tail] == new[-1 - tail]:
        tail += 1
    old_mid, new_mid = old[head:len(old) - tail], new[head:len(new) - tail]
    starts = [len("".join(old[:head]))]
    for token in old_mid:
        starts.append(starts[-1] + len(token))
    parts: List[str] = [base[:starts[0]]]
    # 繰り返しの多い長文で時間がかからないよう、長いときは autojunk に任せる
    matcher = SequenceMatcher(None, old_mid, new_mid, autojunk=max(len(old_mid), len(new_mid)) > 1000)
    for op, i1, i2, j1, j2 in matcher.get_opcodes():
        if op == "equal":
            parts.append(base[starts[i1]:starts[i2]])
            continue
        tags = [token for token in old_mid[i1:i2] if len(token) > 1]
        for token in new_mid[j1:j2]:
            # 既存のタグの中を書き換えただけ（<color=red> → <color=blue>）なら山括弧は残す
            same = next((old_tag for old_tag in tags if _tag_name(old_tag) == _tag_name(token)), None)
            if len(token) > 1 and same is not None:
                tags.remove(same)
                parts.append(token)
            else:
                parts.append(token.replace("<", "⟨").replace(">", "⟩"))
    parts.append(base[starts[-1]:])
    return "".join(parts)


def _tag_name(token: str) -> str:
    return re.split(r"[=\s>]", token, maxsplit=1)[0]


def count_lines(text: str) -> int:
    from .memo_markup import display_text
    return display_text(normalize_newlines(text)).count("\n") + 1


# ── 書き込み ───────────────────────────────────────────────────────────────


def _normalize_unknown(value: str) -> str:
    trimmed = (value or "").strip()
    if not trimmed or trimmed.lower() in ("unknown", "!not defined!"):
        return "unknown"
    return trimmed


def _sanitize(value: str) -> str:
    return "".join(
        "_" if ch in '\\/:*?"<>|' or ord(ch) < 0x20 or ord(ch) == 0x7F or 0xD800 <= ord(ch) <= 0xDFFF else ch
        for ch in value
    )


def _utf16_len(text: str) -> int:
    return len(text) + sum(1 for ch in text if ord(ch) > 0xFFFF)


def _shorten(text: str, limit: int) -> str:
    used = 0
    for i, ch in enumerate(text):
        used += 2 if ord(ch) > 0xFFFF else 1
        if used > limit:
            return text[:i]
    return text


def build_file_name(info: SongInfo, memo_dir: Path) -> str:
    """MapMemo と同じファイル名を作る。長すぎるときは曲名・マッパーを短くする。"""
    song_hash = normalize_hash(info.song_hash)
    if song_hash is None:
        raise ValueError("invalid song hash")
    song = _sanitize(_normalize_unknown(info.song_name))
    author = _sanitize(_normalize_unknown(info.level_author))
    bsr = _sanitize((info.bsr_code or "").strip())
    suffix = f" [{bsr}]" if bsr else ""
    limit = min(_MAX_NAME_CHARS, _MAX_PATH_CHARS - _utf16_len(os.path.abspath(memo_dir)) - 1)
    room = limit - _utf16_len(f"{song_hash}( - ).json")
    if _utf16_len(suffix) > room:
        suffix = ""
    room = max(0, room - _utf16_len(suffix))
    if _utf16_len(song) + _utf16_len(author) > room:
        author = _shorten(author, max(room // 3, room - _utf16_len(song)))
        song = _shorten(song, room - _utf16_len(author))
    return f"{song_hash}({song} - {author}{suffix}).json"


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _dump(value: Any, **kwargs: Any) -> str:
    text = json.dumps(value, ensure_ascii=False, **kwargs)
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:  # 組になっていないサロゲート
        text = json.dumps(value, ensure_ascii=True, **kwargs)
    return text


def _new_memo_bytes(info: SongInfo, text: str) -> bytes:
    bsr = (info.bsr_code or "").strip()
    payload = {
        "key": f"custom_level_{normalize_hash(info.song_hash)}",
        "songName": _normalize_unknown(info.song_name),
        "songAuthor": _normalize_unknown(info.song_author),
        "levelAuthor": _normalize_unknown(info.level_author),
        "memo": text,
        "updatedAt": _utc_now(),
        "bsrCode": bsr,
        "beatSaverUrl": f"https://beatsaver.com/maps/{bsr}" if bsr else "",
        "autoCreateEmptyMemo": False,
    }
    return _BOM + _dump(payload, indent=2).replace("\n", "\r\n").encode("utf-8")


def _updated_memo_bytes(raw: bytes, text: str) -> bytes:
    """memo と updatedAt（と、自動作成の空メモの印）の値だけを差し替える。"""
    source = _decode(raw)
    members, last_end, close_pos = _top_level_members(source)
    changes: Dict[str, Any] = {"memo": text, "updatedAt": _utc_now()}
    if members.get("autocreateemptymemo", (None,))[0] is True:
        changes["autoCreateEmptyMemo"] = False
    edits: List[Tuple[int, int, str]] = []
    added: List[str] = []
    for name, value in changes.items():
        span = members.get(name.lower())
        if span is None:
            added.append(f"{_dump(name)}: {_dump(value)}")
        else:
            edits.append((span[1], span[2], _dump(value)))
    if added:
        newline = "\r\n" if "\r\n" in source else "\n"
        glue = f",{newline}  "
        head = (glue if members else f"{newline}  ") + glue.join(added)
        tail = "" if "\n" in source[last_end:close_pos] else newline
        edits.append((last_end, last_end, head + tail))
    for start, end, replacement in sorted(edits, reverse=True):
        source = source[:start] + replacement + source[end:]
    # 書く前に、意図した本文として読み戻せることを確かめる
    if _top_level_members(source)[0]["memo"][0] != text:
        raise ValueError("the memo could not be updated safely")
    return (_BOM if raw.startswith(_BOM) else b"") + source.encode("utf-8")


def _publish_file(source: Path, path: Path) -> None:
    """公開先を上書きせずに同じフォルダ内で公開する。"""
    if os.name == "nt":
        os.rename(source, path)
    else:
        os.link(source, path)


def _restore_claim(backup: Path, path: Path, matches: bool) -> None:
    try:
        try:
            _publish_file(backup, path)
        except FileExistsError:
            if not matches:
                raise
        if backup.exists():
            backup.unlink()
    except OSError as exc:
        raise MemoBlocked(f"The memo could not be restored. A copy is at:\n{backup}\n{exc}") from exc


def _mutate_file(
    path: Path, data: Optional[bytes], expected: MemoState, song_hash: str,
) -> None:
    """退避した実物を照合し、確認済みの内容だけを置換・削除する。"""
    tmp = path.with_name(f"~mbss-{uuid.uuid4().hex}.tmp") if data is not None else None
    backup = path.with_name(f"~mbss-{uuid.uuid4().hex}.bak")

    def verify() -> None:
        _check_unchanged(load_memo(path.parent, song_hash), expected)

    try:
        if tmp is not None and data is not None:
            with open(tmp, "xb") as f:
                f.write(data)
                f.flush()
                os.fsync(f.fileno())
        for attempt in range(5):
            verify()
            try:
                if expected.status == STATUS_NONE:
                    assert tmp is not None
                    _publish_file(tmp, path)
                    return
                # MapMemo は既存ファイルを削除して StreamWriter で書き直す。
                # Windows では書き込み中のファイルを移動できない。移動できた実物を下で読む。
                os.rename(path, backup)
                break
            except (FileExistsError, FileNotFoundError):
                verify()
                raise
            except PermissionError:
                if attempt == 4:
                    raise
                time.sleep(0.05 * (attempt + 1))

        matches = False
        competing = None
        try:
            matches = backup.read_bytes() == expected.raw
            if matches:
                if tmp is None:
                    backup.unlink()
                else:
                    current = load_memo(path.parent, song_hash)
                    if current.status == STATUS_NONE:
                        _publish_file(tmp, path)
                    elif current.status == STATUS_OK:
                        # 同じハッシュをゲームが別の名前で保存することもある。
                        competing = current
                        backup.unlink()
                    else:
                        raise FileExistsError(current.reason)
        except OSError as exc:
            _restore_claim(backup, path, matches)
            if isinstance(exc, FileExistsError):
                verify()
            raise
        if not matches:
            _restore_claim(backup, path, matches)
            verify()
            raise OSError("The memo changed during the save. Please try again.")

        if tmp is None or competing is not None:
            current = competing or load_memo(path.parent, song_hash)
            if current.status != STATUS_NONE:
                _check_unchanged(current, expected)
                raise OSError("The memo reappeared during the save. Please try again.")
        else:
            try:
                backup.unlink()
            except OSError:
                # 置換は済んでいる。退避した旧版だけが残る。
                pass
    finally:
        if tmp is not None:
            try:
                tmp.unlink()
            except OSError:
                pass


def _check_unchanged(current: MemoState, expected: MemoState) -> None:
    if not current.editable:
        raise MemoBlocked(current.reason)
    if current == expected:
        return
    if current.status == STATUS_NONE:
        raise MemoConflict(CONFLICT_DELETED, current)
    raise MemoConflict(CONFLICT_CREATED if expected.status == STATUS_NONE else CONFLICT_UPDATED, current)


def _check_published_memo(path: Path, data: bytes, expected: MemoState, song_hash: str) -> None:
    """公開の直前に同じハッシュが別名で保存されたら、自分の書き込みだけを取り消す。"""
    if load_memo(path.parent, song_hash).status != STATUS_DUPLICATE:
        return
    backup = path.with_name(f"~mbss-{uuid.uuid4().hex}.bak")
    try:
        os.rename(path, backup)
    except FileNotFoundError:
        pass
    else:
        try:
            if backup.read_bytes() == data:
                backup.unlink()
        except OSError:
            _restore_claim(backup, path, matches=False)
            raise
        if backup.exists():
            _restore_claim(backup, path, matches=False)
    _check_unchanged(load_memo(path.parent, song_hash), expected)
    raise OSError("The memo changed during the save. Please try again.")


def save_memo(
    memo_dir: Path,
    info: SongInfo,
    opened: MemoState,
    text: str,
    accepted: Optional[MemoState] = None,
) -> str:
    """メモを保存し、何をしたか（RESULT_*）を返す。

    opened は編集を始めたときの状態。保存直前に読み直して opened（確認済みなら accepted）と違えば
    MemoConflict を、重複・破損なら MemoBlocked を、書けなければ OSError を出す。
    """
    if normalize_hash(info.song_hash) is None:
        raise MemoBlocked("This map has no valid hash.")
    if not opened.editable:
        raise MemoBlocked(opened.reason)
    if text == opened.text:
        return RESULT_UNCHANGED
    blank = is_blank(text)
    if blank and opened.status == STATUS_NONE:
        return RESULT_UNCHANGED

    current = load_memo(memo_dir, info.song_hash)
    if not current.editable:
        raise MemoBlocked(current.reason)
    if blank and current.status == STATUS_NONE:
        return RESULT_UNCHANGED
    expected = accepted or opened
    _check_unchanged(current, expected)

    if blank:
        assert current.path is not None
        _mutate_file(current.path, None, expected, info.song_hash)
        return RESULT_DELETED
    if current.status == STATUS_OK:
        assert current.path is not None
        try:
            data = _updated_memo_bytes(current.raw, text)
        except ValueError as exc:
            raise MemoBlocked(str(exc)) from exc
        _mutate_file(current.path, data, expected, info.song_hash)
        _check_published_memo(current.path, data, expected, info.song_hash)
        return RESULT_UPDATED

    # フォルダの設定が古く、Beat Saber のフォルダ自体が無いときは作らない
    if not memo_dir.parent.parent.is_dir():
        raise FileNotFoundError(f"Beat Saber folder not found: {memo_dir.parent.parent}")
    memo_dir.mkdir(parents=True, exist_ok=True)
    path = memo_dir / build_file_name(info, memo_dir)
    data = _new_memo_bytes(info, text)
    _mutate_file(path, data, expected, info.song_hash)
    _check_published_memo(path, data, expected, info.song_hash)
    return RESULT_CREATED
