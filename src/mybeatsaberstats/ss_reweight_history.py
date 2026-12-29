"""ScoreSaber のリウェイトの履歴（いつ・どの譜面の★が・いくつからいくつになったか）の保存と参照。

★の更新（ss_reweights.apply_scoresaber_reweights）とは独立した記録で、cache/HISTORY_FILE_NAME に保存する。
★の更新が読まなかったページ（全件取得より前の月・全体リウェイト）も含めて、wiki のすべてのページを 1 回ずつ読む。

- index / index_checked_at / index_ok：一覧ページの内容と取得を試みた日時。履歴の初回取得後は★の更新と合わせて 1 日 1 回まで。
- pages：読み取ったページ（日付と、曲名・難易度・譜面作者・旧★・新★の行）。1 ページごとに保存するため、
  途中で失敗・キャンセルしても、次回は未取得のページだけを読む。
- failed：読めなかったページ。次回は後回しにし、続けて失敗したページは 1 日 1 回だけ読み直す。
- charts：pages を SS ランク譜面キャッシュ（PPv2・PPv3）と照合した結果（譜面ハッシュ → モード → 難易度 → [日付, 旧★, 新★] の列）。
  画面はこれだけを読む。一致が 0 件・複数の行は入れない。
"""
from __future__ import annotations

import json
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Optional
from weakref import WeakMethod

from . import settings_store
from . import ss_reweights as sr
from .ss_realm import REALM_PPV2, REALM_PPV3, realm_cache_dir

HISTORY_FILE_NAME = "scoresaber_reweight_history.json"
DIFFICULTY_ORDER = ("Easy", "Normal", "Hard", "Expert", "Expert+")
_DIFFICULTY_NAMES = {1: "Easy", 3: "Normal", 5: "Hard", 7: "Expert", 9: "Expert+"}
_ROW_KEYS = ("name", "difficulty", "mapper", "old", "new")
# 履歴の行の難易度名（MapMemo のツールチップで長くならないように短くする。MapMemo と同じ表記）。
# 1 文字の N と H は、2 文字の難易度と★の位置が揃うように空白を付ける
SHORT_NAMES = {"Easy": "Es", "Normal": "N ", "Hard": "H ", "Expert": "Ex", "Expert+": "E+"}
SHOW_KEY = "show_reweight_history"
EXPANDED_KEY = "reweight_history_expanded"
#: ★の増減の時期で、v3 の適用をまとめた値。ほかの時期は "YYYY-MM"
PPV3_PERIOD = "v3"
# PPv3 の開始日（公式 API https://scoresaber.com/api/v2/realms の PPv3 の startDate）。これ以後のリウェイトは v3 にまとめる
PPV3_START = "2026-12-14"


def _dict(value: object) -> dict:
    return value if isinstance(value, dict) else {}


class ReweightHistory:
    """履歴ファイルの読み書き。書き込みに失敗しても例外は出さず、ログだけ残す。"""

    def __init__(self, cache_dir: Path, now: Optional[datetime] = None) -> None:
        self.cache_dir = Path(cache_dir)
        self.path = self.cache_dir / HISTORY_FILE_NAME
        self.now = now or datetime.now(timezone.utc)
        self.data = sr._read_json(self.path)

    def _write(self, fn: Callable[[dict], None]) -> bool:
        def _fn(data: dict) -> None:
            fn(data)
            self.data = data
        try:
            sr._update_state(self.path, _fn, compact=True)
            return True
        except OSError as exc:
            sr._log(f"履歴を保存できませんでした（{exc}）")
            return False

    def _recent(self, value: object) -> bool:
        when = sr._parse_dt(value)
        return when is not None and timedelta(0) <= self.now - when < timedelta(hours=sr.INDEX_INTERVAL_HOURS)

    # ---- 一覧ページ

    @property
    def index(self) -> list[dict]:
        """最後に読めた一覧（いつ読んだものでも）。"""
        pages = self.data.get("index")
        return [p for p in pages if isinstance(p, dict) and p.get("slug") and p.get("url")] if isinstance(pages, list) else []

    def recent_index(self) -> Optional[list[dict]]:
        """1 日以内に読めた一覧。無ければ None。"""
        return (self.index or None) if self.data.get("index_ok") and self._recent(self.data.get("index_checked_at")) else None

    def index_failed_recently(self) -> bool:
        return not self.data.get("index_ok") and self._recent(self.data.get("index_checked_at"))

    def record_index(self, pages: Optional[list[dict]]) -> None:
        """一覧を読んだ結果を残す。読めなかったとき（None）は、前の一覧を残したまま日時だけ進める。"""
        def _fn(data: dict) -> None:
            data["index_checked_at"] = sr._iso(self.now)
            data["index_ok"] = pages is not None
            if pages is not None:
                data["index"] = pages
        self._write(_fn)

    def may_read_index(self) -> bool:
        """履歴の初回は、旧バージョンや同梱データにある★の更新日時にかかわらず一覧を取得する。"""
        # ★の更新日時だけでは過去のページを特定できない。履歴側の取得失敗も試行に含める。
        if not self.data.get("index_checked_at"):
            return True
        state = sr._read_json(self.cache_dir / sr.STATE_FILE_NAME)
        return not self._recent(self.data.get("index_checked_at")) and not self._recent(state.get("index_checked_at"))

    # ---- 月ごとのページ

    @property
    def pages(self) -> dict:
        return _dict(self.data.get("pages"))

    def page(self, slug: str) -> Optional[dict]:
        """読み取り済みのページを parse_page と同じ形で返す。無い・読み直す必要があるときは None。"""
        page = _dict(self.pages.get(slug))
        if not page or page.get("recheck"):
            return None
        try:
            return {"title": page["title"], "date": date.fromisoformat(page["date"]), "global": bool(page["global"]),
                    "rows": [dict(zip(_ROW_KEYS, row, strict=True)) for row in page["rows"]]}
        except (KeyError, TypeError, ValueError):
            return None

    def add_page(self, slug: str, parsed: dict) -> bool:
        def _fn(data: dict) -> None:
            data["pages"] = {**_dict(data.get("pages")), slug: {
                "at": sr._iso(self.now), "title": parsed["title"], "date": parsed["date"].isoformat(),
                "global": parsed["global"], "rows": [[row[k] for k in _ROW_KEYS] for row in parsed["rows"]],
            }}
            data["failed"] = {k: v for k, v in _dict(data.get("failed")).items() if k != slug}
        return self._write(_fn)

    def mark_recheck(self, slug: str) -> None:
        """★の更新が SS 未反映で持ち越したページ。次回は保存分を使わずに wiki から読み直す。"""
        def _fn(data: dict) -> None:
            page = _dict(data.get("pages")).get(slug)
            if isinstance(page, dict):
                page["recheck"] = True
        self._write(_fn)

    def record_failure(self, slug: str) -> None:
        def _fn(data: dict) -> None:
            failed = _dict(data.get("failed"))
            count = _dict(failed.get(slug)).get("count")
            failed[slug] = {"at": sr._iso(self.now), "count": (count if isinstance(count, int) else 0) + 1}
            data["failed"] = failed
        self._write(_fn)

    def missing_pages(self) -> list[dict]:
        """まだ読んでいないページ。前に失敗したページは最後に回し、2 回以上失敗したページは 1 日空ける。"""
        failed = _dict(self.data.get("failed"))
        todo = []
        for page in self.index:
            slug = page["slug"]
            fail = _dict(failed.get(slug))
            if slug in self.pages or (fail.get("count", 0) >= 2 and self._recent(fail.get("at"))):
                continue
            todo.append(page)
        return sorted(todo, key=lambda p: p["slug"] in failed)

    def set_charts(self, charts: dict) -> None:
        if charts != self.data.get("charts"):
            self._write(lambda data: data.__setitem__("charts", charts))


# ---------------------------------------------------------------- 照合

def match_rows(pages: dict, leaderboards: dict) -> tuple[dict, dict]:
    """全ページの行をランク譜面キャッシュと照合する。(charts, {"rows", "matched", "none", "multiple"})。

    1 行ごとに全譜面を調べないよう、難易度と曲名で候補を絞ってから ss_reweights.find_candidates で判定する。
    """
    by_name: dict[tuple, dict] = {}
    for lb_id, lb in leaderboards.items():
        if not isinstance(lb, dict):
            continue
        name = _DIFFICULTY_NAMES.get(_dict(lb.get("difficulty")).get("difficulty"))
        song, sub = sr._norm(lb.get("songName")), sr._norm(lb.get("songSubName"))
        for title in {song, f"{song} {sub}".strip()}:
            by_name.setdefault((name, title), {})[lb_id] = lb
    charts: dict = {}
    counts = {"rows": 0, "matched": 0, "none": 0, "multiple": 0}
    for page in sorted(pages.values(), key=lambda p: str(_dict(p).get("date"))):
        for values in _dict(page).get("rows") or []:
            row = dict(zip(_ROW_KEYS, values))
            number = sr._DIFFICULTY_NUMBERS.get(sr._norm(row.get("difficulty")).replace(" ", ""))
            name = _DIFFICULTY_NAMES.get(number)
            found = sr.find_candidates(row, by_name.get((name, sr._norm(row.get("name"))), {}))
            counts["rows"] += 1
            if len(found) > 1:
                counts["multiple"] += 1
                continue
            lb = leaderboards[found[0]] if found else {}
            mode = str(_dict(lb.get("difficulty")).get("gameMode") or "").removeprefix("Solo")
            song_hash = str(lb.get("songHash") or "").upper()
            if not (song_hash and mode and row["old"] and row["new"]) or _ranked_after(lb, page["date"]):
                counts["none"] += 1
                continue
            counts["matched"] += 1
            charts.setdefault(song_hash, {}).setdefault(mode, {}).setdefault(name, []).append(
                [page["date"], row["old"], row["new"]])
    return charts, counts


def _ranked_after(lb: dict, page_date: str) -> bool:
    """リウェイトより後にランクになった譜面か（同名の別バージョンの記録を付けないため。時差の分 1 日の余裕を持つ）。"""
    try:
        ranked = date.fromisoformat(str(lb.get("rankedDate"))[:10])
    except ValueError:
        return False
    return ranked > date.fromisoformat(page_date) + timedelta(days=1)


# ---------------------------------------------------------------- 取得（Snapshot から呼ぶ）

def update_reweight_history(
    session,
    history: ReweightHistory,
    progress: Optional[Callable[[int, int], None]] = None,
) -> dict:
    """未取得のページを読み、ランク譜面キャッシュと照合し直す。失敗しても例外は出さない（キャンセルだけは出す）。"""
    summary: dict = {"status": "done", "fetched": 0}
    try:
        if history.may_read_index():
            index = None
            try:
                index = sr.parse_index(sr._fetch_text(session, sr.REWEIGHTS_INDEX_URL))
            except Exception as exc:  # noqa: BLE001
                sr._rethrow_if_cancelled(exc)
                sr._log(f"履歴: 一覧ページを読めませんでした（{exc}）")
                summary["status"] = "index_failed"
            history.record_index(index)
        todo = history.missing_pages()
        for i, page in enumerate(todo, start=1):
            if progress is not None:
                progress(i, len(todo))
            try:
                parsed = sr.parse_page(sr._fetch_text(session, page["url"]))
                if not parsed["rows"]:
                    raise sr.ReweightParseError("reweight page has no rows")
            except Exception as exc:  # noqa: BLE001
                sr._rethrow_if_cancelled(exc)
                history.record_failure(page["slug"])
                sr._log(f"履歴: {page['slug']} を読めませんでした（{exc}）。残り {len(todo) - i + 1} ページは次回に回します")
                summary["status"] = "page_failed"
                break
            if not history.add_page(page["slug"], parsed):
                summary["status"] = "save_failed"
                break
            summary["fetched"] += 1
        # PPv3 だけを取得する人は PPv2 の一覧が無い・古いことがあるため、PPv3 の一覧で補う（id・ハッシュ・ランク日は共通）
        leaderboards: dict = {}
        for realm in (REALM_PPV3, REALM_PPV2):
            path = realm_cache_dir(history.cache_dir, realm) / "scoresaber_ranked_maps.json"
            leaderboards.update(_dict(sr._read_json(path).get("leaderboards")))
        if history.pages and leaderboards:
            charts, counts = match_rows(history.pages, leaderboards)
            history.set_charts(charts)
            summary.update(counts)
            sr._log(f"履歴: {len(history.pages)} ページ・{counts['rows']} 行のうち、一致 {counts['matched']} / "
                    f"対象外 {counts['none'] + counts['multiple']}（一致なし {counts['none']}・複数に一致 {counts['multiple']}）")
        return summary
    except Exception as exc:  # noqa: BLE001
        sr._rethrow_if_cancelled(exc)
        sr._log(f"履歴の更新に失敗しました（{exc}）")
        summary["status"] = "error"
        return summary


# ---------------------------------------------------------------- 参照（画面から呼ぶ。通信しない）

_loaded: tuple = (None, {})
_months: dict = {}


def load_charts(cache_dir: Path) -> dict:
    """一覧では更新時に一度だけファイルを確認し、全行で同じ索引を参照する。"""
    global _loaded, _months
    path = Path(cache_dir) / HISTORY_FILE_NAME
    try:
        stat = path.stat()
        key = (str(path), stat.st_mtime_ns, stat.st_size)
        if _loaded[0] != key:
            data = json.loads(path.read_text(encoding="utf-8"))
            _months = _page_months(_dict(_dict(data).get("pages")))
            _loaded = (key, _dict(_dict(data).get("charts")))
    except (OSError, ValueError):
        return {}
    return _loaded[1]


def _page_months(pages: dict) -> dict[str, bool]:
    """v3 の適用より前のページがある月 {"YYYY-MM": 全体リウェイトを含むか}。"""
    months: dict[str, bool] = {}
    for page in pages.values():
        page = _dict(page)
        day = page.get("date")
        if isinstance(day, str) and day < PPV3_START:
            months[day[:7]] = months.get(day[:7], False) or bool(page.get("global"))
    return months


def load_periods(cache_dir: Path) -> list[tuple[str, bool]]:
    """選べる時期 [(時期, 全体リウェイトを含むか)]。新しい順で、先頭は v3。記録も PPv3 の★も無ければ空。"""
    load_charts(cache_dir)
    months = _months if (Path(cache_dir) / HISTORY_FILE_NAME).exists() else {}
    if not months and not load_stars(cache_dir)[1]:
        return []
    return [(PPV3_PERIOD, False), *sorted(months.items(), reverse=True)]


def star_delta(charts: dict, stars: tuple[dict, dict], period: str,
               song_hash: str, mode: str, difficulty: str) -> Optional[float]:
    """時期の★の増減。その時期にリウェイトが無い・値がそろわないときは None。

    v3 は「現在の PPv3 の★ − v3 適用直前の PPv2.9 の★（保存済みの PPv2.9 の★）」。
    月は、その月の最後の新★ − 最初の旧★。
    """
    name = "Expert+" if difficulty == "ExpertPlus" else difficulty
    if period == PPV3_PERIOD:
        key = ((song_hash or "").upper(), mode)
        old, new = (values.get(key, {}).get(name) for values in stars)
    else:
        rows = [row for row in lookup_chart(charts, song_hash, mode).get(name, [])
                if row[0][:7] == period and row[0] < PPV3_START]
        old, new = (rows[0][1], rows[-1][2]) if rows else (None, None)
    if old is None or new is None:
        return None
    return round(new - old, 2) + 0.0  # -0.0 は 0.0 にする


def lookup_chart(charts: dict, song_hash: str, mode: str) -> dict[str, list]:
    chart = _dict(_dict(charts.get((song_hash or "").upper())).get(mode))
    # 一部の履歴が壊れていても、その行の表示で一覧全体の描画を中断しない。
    result = {}
    for name in DIFFICULTY_ORDER:
        rows = chart.get(name)
        if not isinstance(rows, list):
            continue
        valid = [row for row in rows if isinstance(row, list) and len(row) == 3
                 and isinstance(row[0], str) and isinstance(row[1], (int, float))
                 and isinstance(row[2], (int, float))]
        if valid:
            result[name] = valid
    return result


def chart_history(cache_dir: Path, song_hash: str, mode: str) -> dict[str, list]:
    """譜面ハッシュとモードで引いた {難易度: [[日付, 旧★, 新★], …]}（Easy → Expert+ の順）。記録が無ければ {}。"""
    return lookup_chart(load_charts(cache_dir), song_hash, mode)


def star_chain(events: list) -> list[str]:
    """★の推移（小数 2 桁）。前回の新★と次回の旧★が同じなら 1 つにまとめ、違えば両方を並べる。"""
    chain: list[str] = []
    for _, old, new in events:
        if not chain or chain[-1] != f"{old:.2f}":
            chain.append(f"{old:.2f}")
        chain.append(f"{new:.2f}")
    return chain


# ---------------------------------------------------------------- 現在の★と合わせた「リウェイト履歴」

_stars_loaded: dict = {}


def _load_stars_file(path: Path) -> dict:
    """ランク譜面キャッシュを {(ハッシュ, モード): {難易度: ★}} にする。変わっていないファイルは読み直さない。"""
    try:
        stat = path.stat()
        key = (stat.st_mtime_ns, stat.st_size)
        cached = _stars_loaded.get(str(path))
        if cached is not None and cached[0] == key:
            return cached[1]
        boards = _dict(_dict(json.loads(path.read_bytes())).get("leaderboards"))
    except (OSError, ValueError):
        return {}
    result: dict = {}
    for lb in boards.values():
        lb = _dict(lb)
        diff = _dict(lb.get("difficulty"))
        name = _DIFFICULTY_NAMES.get(diff.get("difficulty"))
        stars = lb.get("stars")
        song_hash = str(lb.get("songHash") or "").upper()
        mode = str(diff.get("gameMode") or "").removeprefix("Solo")
        if (name and song_hash and mode and lb.get("ranked") is True
                and isinstance(stars, (int, float)) and stars > 0):
            result.setdefault((song_hash, mode), {})[name] = stars
    _stars_loaded[str(path)] = (key, result)
    return result


def load_stars(cache_dir: Path) -> tuple[dict, dict]:
    """保存済みの現在の★（PPv2.9, PPv3）。通信しない。取得していない方は空。"""
    return tuple(_load_stars_file(realm_cache_dir(Path(cache_dir), realm) / "scoresaber_ranked_maps.json")
                 for realm in (REALM_PPV2, REALM_PPV3))


def lookup_history(charts: dict, stars: tuple[dict, dict], song_hash: str, mode: str) -> dict[str, list[str]]:
    """難易度ごとの表示項目（例：["⭐4.59(v2.9)", "⭐5.21", "⭐3.46(v3)"]）。Easy → Expert+ の順。

    PPv2.9 のリウェイトが無い難易度は「PPv2.9 の★、PPv3 の★」。両方そろわなければ出さない。
    鉛筆の★マークも、この結果がある譜面に付ける。
    PPv3 の★が無い難易度には (v3) の項を付けない。
    """
    events = lookup_chart(charts, song_hash, mode)
    key = ((song_hash or "").upper(), mode)
    old, new = (values.get(key, {}) for values in stars)
    result: dict[str, list[str]] = {}
    for name in DIFFICULTY_ORDER:
        if name in events:
            chain = star_chain(events[name])
        elif name in old and name in new:
            chain = [f"{old[name]:.2f}"]
        else:
            continue
        parts = [f"⭐{value}" for value in chain]
        parts[0] += "(v2.9)"
        if name in new:
            parts.append(f"⭐{new[name]:.2f}(v3)")
        result[name] = parts
    return result


def star_trend(parts: Optional[list[str]], events: Optional[list] = None) -> int:
    """lookup_history の 1 難易度分で、最後のリウェイトの向き（1：上がり、-1：下がり、0：変化なし・履歴なし）。

    最後の 2 つの値を比べる。(v3) があれば直前の PPv2.9 の★と v3 の★、無ければ最後のリウェイトの旧★と新★。
    ただし v3 の適用後にもリウェイトがあれば（events はその難易度の [[日付, 旧★, 新★], …]）、その旧★と新★を比べる。
    値は表示と同じ小数 2 桁。
    """
    if events and events[-1][0] >= PPV3_START:
        old, new = (float(f"{value:.2f}") for value in events[-1][1:])
    elif not parts or len(parts) < 2:
        return 0
    else:
        old, new = (float(part.lstrip("⭐").split("(")[0]) for part in parts[-2:])
    return (new > old) - (new < old)


def reweight_history(cache_dir: Path, song_hash: str, mode: str) -> dict[str, list[str]]:
    return lookup_history(load_charts(cache_dir), load_stars(cache_dir), song_hash, mode)


# ---------------------------------------------------------------- 表示の ON / OFF

def load_show() -> bool:
    """リウェイト履歴を詳細欄・ツールチップに出すか。既定は ON。"""
    return settings_store.load_settings().get(SHOW_KEY) is not False


def load_expanded() -> bool:
    """詳細欄のリウェイト履歴を開いて出すか。既定は開く。"""
    return settings_store.load_settings().get(EXPANDED_KEY) is not False


def save_expanded(expanded: bool) -> None:
    settings_store.save_settings({EXPANDED_KEY: bool(expanded)})


_listeners: list[WeakMethod] = []


def add_listener(method: Callable[[], None]) -> None:
    _listeners.append(WeakMethod(method))


def save_show(enabled: bool) -> None:
    if bool(enabled) == load_show():
        return
    settings_store.save_settings({SHOW_KEY: bool(enabled)})
    from shiboken6 import isValid
    from PySide6.QtCore import QObject

    for ref in list(_listeners):
        method = ref()
        owner = getattr(method, "__self__", None)
        if method is None or (isinstance(owner, QObject) and not isValid(owner)):
            _listeners.remove(ref)
            continue
        try:
            method()
        except Exception as exc:  # noqa: BLE001
            print(f"[reweight_history] failed to apply the setting: {exc!r}")
