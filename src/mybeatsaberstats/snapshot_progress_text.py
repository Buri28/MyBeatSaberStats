"""「Take Snapshot」の進捗ダイアログに出す文を、表示言語に合わせて訳す。

文を作る側（collector・プレイリストの書き出し）は CLI（collect.py）やログと共通なので英語のまま作り、
画面に出す直前にここで訳す（ui_text と同じく、表示側で言語を決める既存の設計に合わせる）。
件数・ページ・名前などの値はそのまま差し込む。表に無い文は英語のまま出す。
サービス名・ゲームの用語（ScoreSaber、BeatLeader、AccSaber Reloaded、BeatSaver、PP、AP など）は訳さない。
"""
from __future__ import annotations

import re

from .tooltips import ui_text

# (英語の文の正規表現, 日本語の文)。日本語の {名前} に、正規表現の同じ名前の値を入れる。
_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(p), ja)
    for p, ja in (
        # ── 取得の各段階（collector/collector.py の _step） ──
        (r"Taking snapshot\.\.\.", "スナップショットを取得中..."),
        (r"Updating ScoreSaber Ranked Maps \((?P<pct>\d+)%, page (?P<page>[^)]+)\)\.\.\.",
         "ScoreSaber のランクマップを更新中...（{pct}%、ページ {page}）"),
        (r"Updating ScoreSaber Ranked Maps \(last fetch: full\)\.\.\.",
         "ScoreSaber のランクマップを更新中...（全件）"),
        (r"Updating ScoreSaber Ranked Maps \(last fetch: (?P<at>[^)]+)\)\.\.\.",
         "ScoreSaber のランクマップを更新中...（前回の取得: {at}）"),
        (r"Updating ScoreSaber reweight history \((?P<page>[^)]+)\)\.\.\.",
         "ScoreSaber のリウェイトの履歴を更新中...（{page}）"),
        (r"ScoreSaber reweight history could not be updated to the end\.",
         "ScoreSaber のリウェイトの履歴を最後まで更新できませんでした。"),
        (r"Skipping ScoreSaber Ranked Maps\.\.\.", "ScoreSaber のランクマップの取得を省略..."),
        (r"Updating BeatLeader Ranked Maps \((?P<pct>\d+)%, page (?P<page>[^)]+)\)\.\.\.",
         "BeatLeader のランクマップを更新中...（{pct}%、ページ {page}）"),
        (r"Updating BeatLeader Ranked Maps\.\.\.", "BeatLeader のランクマップを更新中..."),
        (r"Skipping BeatLeader Ranked Maps\.\.\.", "BeatLeader のランクマップの取得を省略..."),
        (r"Loading player index\.\.\.", "プレイヤーの一覧を読み込み中..."),
        (r"Fetching player from ScoreSaber / BeatLeader\.\.\.",
         "ScoreSaber / BeatLeader からプレイヤーを取得中..."),
        (r"Fetching (?P<svc>ScoreSaber(?: PPv(?:3|2\.9))?|BeatLeader) player scores \(last fetch: (?P<at>[^,]+), page (?P<page>[^)]+)\)\.\.\.",
         "{svc} のプレイヤースコアを取得中...（前回の取得: {at}、ページ {page}）"),
        (r"Fetching (?P<svc>ScoreSaber(?: PPv(?:3|2\.9))?|BeatLeader) player scores \(page (?P<page>[^)]+)\)\.\.\.",
         "{svc} のプレイヤースコアを取得中...（ページ {page}）"),
        (r"Fetching (?P<svc>ScoreSaber(?: PPv(?:3|2\.9))?|BeatLeader) player stats\.\.\.",
         "{svc} のプレイヤー統計を取得中..."),
        (r"Skipping (?P<svc>ScoreSaber(?: PPv(?:3|2\.9))?|BeatLeader) player data\.\.\.",
         "{svc} のプレイヤーデータの取得を省略..."),
        (r"Fetching AccSaber Reloaded ranks\.\.\.", "AccSaber Reloaded のランクを取得中..."),
        (r"Fetching AccSaber Reloaded map data for playlist cache\.\.\.",
         "プレイリスト用に AccSaber Reloaded のマップデータを取得中..."),
        (r"Fetching AccSaber Reloaded player scores for cache\.\.\.",
         "AccSaber Reloaded のプレイヤースコアを取得中..."),
        (r"Collecting (?P<svc>ScoreSaber(?: PPv(?:3|2\.9))?|BeatLeader) star stats\.\.\.", "{svc} の★別統計を集計中..."),
        (r"Skipping (?P<svc>ScoreSaber(?: PPv(?:3|2\.9))?|BeatLeader) star stats\.\.\.", "{svc} の★別統計の集計を省略..."),
        (r"Recollecting (?P<svc>ScoreSaber(?: PPv(?:3|2\.9))?|BeatLeader) star stats\.\.\.", "{svc} の★別統計を再集計中..."),
        (r"Reconciling (?P<svc>ScoreSaber(?: PPv(?:3|2\.9))?|BeatLeader) ranked maps \(page (?P<page>[^)]+)\)\.\.\.",
         "PP を一致させるため、{svc} のランクマップを再取得中...（ページ {page}）"),
        (r"Reconciling (?P<svc>ScoreSaber(?: PPv(?:3|2\.9))?|BeatLeader) player scores \(page (?P<page>[^)]+)\)\.\.\.",
         "PP を一致させるため、{svc} のプレイヤースコアを再取得中...（ページ {page}）"),
        # ScoreSaber PPv3（collector/scoresaber_v3.py）
        (r"Updating ScoreSaber PPv3 ranked maps \(page (?P<page>[^)]+)\)\.\.\.",
         "ScoreSaber PPv3 のランクマップを更新中...（ページ {page}）"),
        (r"ScoreSaber PPv3 player stats could not be fetched \((?P<cause>.*)\)\.",
         "ScoreSaber PPv3 のプレイヤー統計を取得できませんでした（{cause}）。"),
        (r"ScoreSaber PPv3 ranked maps could not be fetched to the end\.",
         "ScoreSaber PPv3 のランクマップを最後まで取得できませんでした。"),
        (r"ScoreSaber PPv3 player scores could not be fetched to the end\.",
         "ScoreSaber PPv3 のプレイヤースコアを最後まで取得できませんでした。"),
        (r"ScoreSaber PPv3 player scores could not be verified \(missing play count\)\.",
         "ScoreSaber PPv3 のプレイ数を取得できなかったため、スコアの件数を確認できませんでした。"),
        (r"ScoreSaber PPv3 player scores do not match the profile \(scores: (?P<cached>\d+), profile: (?P<total>\d+)\)\.",
         "ScoreSaber PPv3 のスコアの件数（{cached}）が、プロフィールのプレイ数（{total}）と一致しません。"),
        (r"ScoreSaber PPv3 player scores do not match the profile \(scores: (?P<cached>\d+), profile: (?P<total>\d+)\)\. "
         r"The PP totals match, so the fetched scores are used\.",
         "ScoreSaber PPv3 のスコアの件数（{cached}）が、プロフィールのプレイ数（{total}）と一致しません。"
         "PP の合計は一致しているため、取得したスコアを使用します。"),
        (r"(?P<svc>ScoreSaber PPv(?:3|2\.9)) player scores could not be updated \((?P<cause>.*)\)\.",
         "{svc} のプレイヤースコアを更新できませんでした（{cause}）。"),
        (r"ScoreSaber PPv2\.9 ranked maps could not be fetched to the end; star stats could not be created\.",
         "ScoreSaber PPv2.9 のランクマップを最後まで取得できなかったため、★別統計を作成できませんでした。"),
        (r"ScoreSaber PPv2\.9 player scores could not be fetched to the end; star stats could not be created\.",
         "ScoreSaber PPv2.9 のプレイヤースコアを最後まで取得できなかったため、★別統計を作成できませんでした。"),
        (r"ScoreSaber PPv3 star stats could not be collected \((?P<cause>.*)\)\.",
         "ScoreSaber PPv3 の★別統計を集計できませんでした（{cause}）。"),
        (r"Saving snapshot\.\.\.", "スナップショットを保存中..."),
        (r"Done: (?P<name>.+)", "完了: {name}"),
        # ── BeatLeader の★別統計（collector/beatleader.py の _step） ──
        (r"Collecting BeatLeader star stats: maps (?P<page>\S+)",
         "BeatLeader の★別統計を集計中: ランクマップ {page}"),
        (r"Collecting BeatLeader star stats: maps\.\.\.", "BeatLeader の★別統計を集計中: ランクマップ..."),
        (r"Collecting BeatLeader star stats: scores (?P<page>\S+)",
         "BeatLeader の★別統計を集計中: スコア {page}"),
        (r"Collecting BeatLeader star stats: scores\.\.\.", "BeatLeader の★別統計を集計中: スコア..."),
        (r"Collecting BeatLeader star stats: aggregating (?P<count>\S+)",
         "BeatLeader の★別統計を集計中: {count}"),
        (r"Collecting BeatLeader star stats: done", "BeatLeader の★別統計を集計しました"),
        # ── スナップショットの後の「すべて出力」（player_app.py・playlist_view.py） ──
        (r"Exporting playlists\.\.\.", "プレイリストを出力中..."),
        (r"Loading SS ranked maps\.\.\.", "ScoreSaber のランクマップを読み込み中..."),
        (r"Loading BL ranked maps\.\.\.", "BeatLeader のランクマップを読み込み中..."),
        (r"Fetching AccSaber maps\.\.\. (?P<page>\S+)", "AccSaber のマップを取得中... {page}"),
        (r"Fetching AccSaber maps\.\.\.", "AccSaber のマップを取得中..."),
        (r"Loaded AccSaber maps from cache", "保存済みの AccSaber のマップを読み込みました"),
        (r"Fetching RL player scores \(AP\)\.\.\.", "AccSaber Reloaded のプレイヤースコア（AP）を取得中..."),
        (r"Updating BeatSaver metadata\.\.\. (?P<count>\S+)", "BeatSaver のマップ情報を更新中... {count}"),
        (r"Loading BeatSaver: (?P<label>.+)\.\.\.", "BeatSaver から読み込み中: {label}..."),
        (r"Exporting: (?P<label>.+)\.\.\.", "出力中: {label}..."),
        (r"Done", "完了"),
        # ── 進捗ダイアログに並べる警告のうち、決まった文のもの ──
        (r"(?P<svc>ScoreSaber(?: PPv(?:3|2\.9))?|BeatLeader) PP reconcile: failed to refetch all scores\.",
         "{svc} の PP 照合: スコアの再取得を完了できませんでした。"),
        (r"BeatLeader star stats: failed to collect during snapshot\.",
         "BeatLeader の★別統計: スナップショットの取得中に集計できませんでした。"),
        (r"Playlist Export All is checked, but no enabled batch items were found\.",
         "スナップショットの後の「すべて出力」がオンですが、有効な Batch の項目がありません。"),
        # ── プレイヤースコアの取得の警告（collector/beatleader.py・collector/scoresaber.py の _warn） ──
        (r"BeatLeader player scores: page (?P<page>\d+) could not be recovered during snapshot; "
         r"next snapshot will refetch only that range\.",
         "BeatLeader のプレイヤースコア: ページ {page} をスナップショットの取得中に再取得できませんでした。"
         "次のスナップショットで、その範囲のみを再取得します。"),
        (r"(?P<svc>ScoreSaber(?: PPv(?:3|2\.9))?|BeatLeader) player scores: page (?P<page>\d+) could not be fetched "
         r"\((?P<cause>.*)\); using existing cache for this snapshot; (?P<next>.+)",
         "{svc} のプレイヤースコア: ページ {page} を取得できませんでした（{cause}）。"
         "今回は保存済みのスコアを使用します。{next}"),
        (r"BeatLeader player scores: page (?P<page>\d+) fetch failed; "
         r"will retry failed pages during BeatLeader star stats\.",
         "BeatLeader のプレイヤースコア: ページ {page} の取得に失敗しました。BeatLeader の★別統計の集計時に再取得します。"),
        (r"BeatLeader player scores: rate limited \(HTTP 429\); "
         r"stopped fetching and will retry the remaining pages later\.",
         "BeatLeader のプレイヤースコア: 取得の回数制限（HTTP 429）に達したため、取得を中止しました。"
         "残りのページは後で再取得します。"),
        (r"BeatLeader player scores: (?P<n>\d+) pages failed in a row; Fetch ALL stopped\. "
         r"Failed pages will be retried later; select Fetch ALL again to refetch all pages\.",
         "BeatLeader のプレイヤースコア: {n} ページ続けて失敗したため、「すべて取得（全履歴）」を中止しました。"
         "失敗したページは後で再取得します。すべてのページを再取得するには、再度「すべて取得（全履歴）」をオンにして取得してください。"),
        (r"BeatLeader player scores: (?P<n>\d+) pages failed in a row; "
         r"stopped fetching and will retry the remaining pages later\.",
         "BeatLeader のプレイヤースコア: {n} ページ続けて失敗したため、取得を中止しました。残りのページは後で再取得します。"),
        (r"(?P<svc>ScoreSaber(?: PPv(?:3|2\.9))?) player scores: the unfetched range from the previous snapshot could not be fetched "
         r"\((?P<cause>.*)\); the next snapshot will refetch only that range\.",
         "{svc} のプレイヤースコア: 前回のスナップショットで取得できなかった範囲を、今回も取得できませんでした（{cause}）。"
         "次のスナップショットで、その範囲のみを再取得します。"),
    )
]

# 上の {next} に入る、次の回の動き
_NEXT_STEPS: dict[str, str] = {
    "Fetch ALL did not run; select it again to refetch all pages.":
        "「すべて取得（全履歴）」は実行されませんでした。すべてのページを再取得するには、再度オンにして取得してください。",
    "Fetch ALL stopped; select it again to refetch the remaining pages.":
        "「すべて取得（全履歴）」は途中で中断されました。残りのページを再取得するには、再度オンにして取得してください。",
    "the next snapshot will refetch only the unfetched range.":
        "次のスナップショットで、取得できなかった範囲のみを再取得します。",
    "the next snapshot will refetch all pages.":
        "次のスナップショットで、すべてのページを再取得します。",
    "the next snapshot will fetch new scores as usual.":
        "次のスナップショットでは、いつもどおり新しいスコアを取得します。",
}

WARNINGS_HEADER = ("Warnings:", "警告:")


def translate_progress(message: str, language: str = "en") -> str:
    """進捗・警告の文を language（"en" / "ja"）の文にする。英語、または表に無い文はそのまま返す。"""
    if language != "ja" or not message:
        return message
    for pattern, japanese in _PATTERNS:
        match = pattern.fullmatch(message)
        if match is not None:
            values = match.groupdict()
            if "next" in values:
                values["next"] = _NEXT_STEPS.get(values["next"], values["next"])
            return japanese.format(**values)
    return message


def progress_text(message: str) -> str:
    """今の表示言語で進捗・警告の文を返す。"""
    return translate_progress(message, ui_text("en", "ja"))


def warnings_header() -> str:
    return ui_text(*WARNINGS_HEADER)
