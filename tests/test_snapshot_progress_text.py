"""「Take Snapshot」の進捗ダイアログの表示言語（タイトル・進捗の文・ボタン）。"""
import re
import time
from dataclasses import replace
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

import pytest
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication, QDialog, QProgressDialog, QPushButton

from mybeatsaberstats import player_app, settings_store
from mybeatsaberstats.collector.collector import SnapshotOptions
from mybeatsaberstats.snapshot_progress_text import translate_progress
from mybeatsaberstats.tooltips import apply_tooltip_language
from test_player_pp import snapshot
from test_top_compare_pp import app, isolate_ui

SRC = Path(__file__).resolve().parents[1] / "src" / "mybeatsaberstats"
JAPANESE = re.compile(r"[ぁ-んァ-ヶ一-龯★]")

CASES = [
    ("Taking snapshot...", "スナップショットを取得中..."),
    ("Updating ScoreSaber Ranked Maps (last fetch: 2026-10-05 12:34)...",
     "ScoreSaber のランクマップを更新中...（前回の取得: 2026-10-05 12:34）"),
    ("Updating ScoreSaber Ranked Maps (last fetch: full)...", "ScoreSaber のランクマップを更新中...（全件）"),
    ("Updating ScoreSaber Ranked Maps (42%, page 21/50)...", "ScoreSaber のランクマップを更新中...（42%、ページ 21/50）"),
    ("Updating BeatLeader Ranked Maps (0%, page 1/?)...", "BeatLeader のランクマップを更新中...（0%、ページ 1/?）"),
    ("Skipping BeatLeader Ranked Maps...", "BeatLeader のランクマップの取得を省略..."),
    ("Fetching ScoreSaber player scores (last fetch: 2026-12-01 09:00, page 1/?)...",
     "ScoreSaber のプレイヤースコアを取得中...（前回の取得: 2026-12-01 09:00、ページ 1/?）"),
    ("Fetching BeatLeader player scores (page 12/34)...", "BeatLeader のプレイヤースコアを取得中...（ページ 12/34）"),
    ("Fetching AccSaber Reloaded ranks...", "AccSaber Reloaded のランクを取得中..."),
    ("Collecting BeatLeader star stats: aggregating 1,200/3,456", "BeatLeader の★別統計を集計中: 1,200/3,456"),
    ("Reconciling ScoreSaber player scores (page 3/?)...",
     "PP を一致させるため、ScoreSaber のプレイヤースコアを再取得中...（ページ 3/?）"),
    ("Done: 76561198000000000_2026-12-04T07-23-08Z.json", "完了: 76561198000000000_2026-12-04T07-23-08Z.json"),
    ("Exporting: AccSaber True ★10-12...", "出力中: AccSaber True ★10-12..."),
    ("Loading BeatSaver: Curated (7 days)...", "BeatSaver から読み込み中: Curated (7 days)..."),
    ("Updating BeatSaver metadata... 5/120", "BeatSaver のマップ情報を更新中... 5/120"),
    ("Done", "完了"),
    ("BeatLeader PP reconcile: failed to refetch all scores.", "BeatLeader の PP 照合: スコアの再取得を完了できませんでした。"),
    # 値の入る警告（collector/beatleader.py・collector/scoresaber.py の _warn）
    ("BeatLeader player scores: page 12 fetch failed; will retry failed pages during BeatLeader star stats.",
     "BeatLeader のプレイヤースコア: ページ 12 の取得に失敗しました。BeatLeader の★別統計の集計時に再取得します。"),
    ("BeatLeader player scores: page 3 could not be recovered during snapshot; next snapshot will refetch only that range.",
     "BeatLeader のプレイヤースコア: ページ 3 をスナップショットの取得中に再取得できませんでした。次のスナップショットで、その範囲のみを再取得します。"),
    ("ScoreSaber player scores: page 1 could not be fetched (HTTP 503 (Service Unavailable)); "
     "using existing cache for this snapshot; the next snapshot will refetch only the unfetched range.",
     "ScoreSaber のプレイヤースコア: ページ 1 を取得できませんでした（HTTP 503 (Service Unavailable)）。"
     "今回は保存済みのスコアを使用します。次のスナップショットで、取得できなかった範囲のみを再取得します。"),
    ("BeatLeader player scores: page 1 could not be fetched (timeout); using existing cache for this snapshot; "
     "Fetch ALL did not run; select it again to refetch all pages.",
     "BeatLeader のプレイヤースコア: ページ 1 を取得できませんでした（timeout）。今回は保存済みのスコアを使用します。"
     "「すべて取得（全履歴）」は実行されませんでした。すべてのページを再取得するには、再度オンにして取得してください。"),
    ("BeatLeader player scores: rate limited (HTTP 429); stopped fetching and will retry the remaining pages later.",
     "BeatLeader のプレイヤースコア: 取得の回数制限（HTTP 429）に達したため、取得を中止しました。残りのページは後で再取得します。"),
    ("BeatLeader player scores: 3 pages failed in a row; Fetch ALL stopped. Failed pages will be retried later; "
     "select Fetch ALL again to refetch all pages.",
     "BeatLeader のプレイヤースコア: 3 ページ続けて失敗したため、「すべて取得（全履歴）」を中止しました。"
     "失敗したページは後で再取得します。すべてのページを再取得するには、再度「すべて取得（全履歴）」をオンにして取得してください。"),
    ("BeatLeader player scores: 3 pages failed in a row; stopped fetching and will retry the remaining pages later.",
     "BeatLeader のプレイヤースコア: 3 ページ続けて失敗したため、取得を中止しました。残りのページは後で再取得します。"),
    ("ScoreSaber player scores: the unfetched range from the previous snapshot could not be fetched (unknown error); "
     "the next snapshot will refetch only that range.",
     "ScoreSaber のプレイヤースコア: 前回のスナップショットで取得できなかった範囲を、今回も取得できませんでした（unknown error）。"
     "次のスナップショットで、その範囲のみを再取得します。"),
]


@pytest.mark.parametrize(("english", "japanese"), CASES)
def test_translate_keeps_values_and_english(english, japanese):
    assert translate_progress(english, "ja") == japanese
    # 英語表示のときは今の文のまま
    assert translate_progress(english, "en") == english


def test_unknown_text_stays_as_is():
    message = "AccSaber: HTTP 503 Service Unavailable"
    assert translate_progress(message, "ja") == message


def _source_messages() -> list[str]:
    """進捗ダイアログに流れる文の元（_step / msg / _emit / on_progress の文字列）をソースから集め、値を仮の値にする。"""
    files = {
        SRC / "collector" / "collector.py": r"(?:_step\([^\"\n]*|msg = f?)(f?\"[^\"]+\")",
        SRC / "collector" / "beatleader.py": r"_step\(\s*(f?\"Collecting[^\"]+\")",
        SRC / "playlist_view.py": r"(?:_emit\(|on_progress\([^\"\n]*)(f?\"[^\"]+\")",
        SRC / "player_app.py": r"_on_playlist_export_progress\(0, 0, (\"[^\"]+\")|_on_warning\((\"[^\"]+\")",
    }
    messages = []
    for path, pattern in files.items():
        text = path.read_text(encoding="utf-8")
        for match in re.finditer(pattern, text):
            literal = next(g for g in match.groups() if g)
            body = literal.lstrip("f").strip('"').replace("{_ss_scores_label}", "ScoreSaber PPv2.9")
            messages.append(re.sub(r"\{[^}]*\}", "7", body))
    return messages


def test_every_progress_text_in_source_is_translated():
    messages = _source_messages()
    # 収集が空振りしていないこと（主な段階が拾えている）
    assert "Fetching AccSaber Reloaded ranks..." in messages
    assert "Saving snapshot..." in messages
    assert "Exporting playlists..." in messages
    assert len(messages) >= 40
    missing = [m for m in messages if not JAPANESE.search(translate_progress(m, "ja"))]
    assert missing == []


def _run_snapshot(app, tmp_path, monkeypatch, language, messages, cancel=False):
    """偽の取得処理で進捗の文を流し、進捗ダイアログのタイトル・文・ボタンを集める（外部 API・本物のフォルダは使わない）。"""
    settings_path = tmp_path / "settings.json"
    monkeypatch.setattr(settings_store, "_SETTINGS_PATH", settings_path)
    apply_tooltip_language(language)
    seen = {"titles": set(), "labels": [], "buttons": set(), "clipped": []}
    infos = []
    warnings = []

    class FakeTakeSnapshotDialog:
        def __init__(self, *args, **kwargs):
            pass

        def exec(self):
            return QDialog.DialogCode.Accepted

        def steam_id(self):
            return "76561198000000000"

        def snapshot_options(self):
            return SnapshotOptions()

        def should_export_playlists(self):
            return False

        def playlist_export_dir(self):
            return ""

    def fake_create(steam_id, progress=None, options=None, on_warning=None):
        for message in messages:
            progress(message, 0.5)
            time.sleep(0.25)
        if cancel:
            # Cancel が押されるまで進捗を流し続ける（押されると次の通知で止まる）。10 秒で押されなければ失敗にする
            for _ in range(100):
                time.sleep(0.1)
                progress(messages[-1], 0.5)
            raise AssertionError("Cancel was not pressed")
        on_warning("BeatLeader star stats: failed to collect during snapshot.")
        time.sleep(0.25)
        return replace(
            snapshot(steam_id=steam_id, taken_at="2026-12-04T00:00:00Z"),
            warnings=["BeatLeader star stats: failed to collect during snapshot."],
        )

    def capture():
        for widget in QApplication.topLevelWidgets():
            if isinstance(widget, QProgressDialog) and widget.isVisible():
                seen["titles"].add(widget.windowTitle())
                label = widget.findChild(player_app.QLabel)
                if label is not None and (not seen["labels"] or seen["labels"][-1] != label.text()):
                    seen["labels"].append(label.text())
                if label is not None and label.width() > 0:
                    # 折り返した文が全部入る高さがあるか（足りないと下の行がバーに隠れる）
                    if label.height() < label.heightForWidth(label.width()):
                        seen["clipped"].append(label.text())
                button = widget.findChild(QPushButton)
                if button is not None:
                    seen["buttons"].add(button.text())
                    if cancel and len(seen["labels"]) >= 2 and button.isEnabled():
                        button.click()

    timer = QTimer()
    timer.timeout.connect(capture)
    timer.start(30)
    with ExitStack() as stack:
        # PlayerWindow() の作成などで失敗しても、言語を後のテストへ残さない
        stack.callback(apply_tooltip_language, "en")
        stack.callback(timer.stop)
        isolate_ui(stack, tmp_path)
        stack.enter_context(patch.object(player_app, "TakeSnapshotDialog", FakeTakeSnapshotDialog))
        stack.enter_context(patch.object(player_app, "create_snapshot_for_steam_id", fake_create))
        stack.enter_context(patch.object(player_app.QMessageBox, "information", lambda *a: infos.append(a)))
        stack.enter_context(patch.object(player_app.QMessageBox, "warning", lambda *a: warnings.append(a)))
        stack.enter_context(patch.object(player_app.PlayerWindow, "reload_snapshots", lambda self: None))
        window = player_app.PlayerWindow()
        try:
            result = window._take_snapshot_for_current_player()
        finally:
            timer.stop()
            window.close()
            app.processEvents()
            apply_tooltip_language("en")
    return result, seen, infos, warnings


STEPS = [
    "Fetching AccSaber Reloaded ranks...",
    "Reconciling BeatLeader player scores (page 123/456)...",
    "Fetching BeatLeader player scores (page 12/34)...",
    "Done: 76561198000000000_2026-12-04.json",
]


def test_progress_dialog_in_japanese(app, tmp_path, monkeypatch):
    result, seen, infos, warnings = _run_snapshot(app, tmp_path, monkeypatch, "ja", STEPS)
    assert result is True and warnings == []
    assert seen["titles"] == {"スナップショットの取得"}
    assert seen["buttons"] == {"キャンセル"}
    joined = "\n".join(seen["labels"])
    assert "AccSaber Reloaded のランクを取得中..." in joined
    assert "BeatLeader のプレイヤースコアを取得中...（ページ 12/34）" in joined
    assert "完了: 76561198000000000_2026-12-04.json" in joined
    assert "警告:<br>BeatLeader の★別統計: スナップショットの取得中に集計できませんでした。" in joined
    assert "Fetching" not in joined and "Warnings" not in joined
    assert infos and infos[0][1] == "スナップショットの取得"
    # 最後のお知らせの警告も日本語
    assert "⚠ BeatLeader の★別統計: スナップショットの取得中に集計できませんでした。" in infos[0][2]
    assert seen["clipped"] == []


def test_progress_dialog_in_english(app, tmp_path, monkeypatch):
    result, seen, infos, warnings = _run_snapshot(app, tmp_path, monkeypatch, "en", STEPS)
    assert result is True and warnings == []
    assert seen["titles"] == {"Take Snapshot"}
    assert seen["buttons"] == {"Cancel"}
    joined = "\n".join(seen["labels"])
    for message in STEPS:
        assert message in joined
    assert "Warnings:<br>BeatLeader star stats: failed to collect during snapshot." in joined
    assert infos and infos[0][1] == "Take Snapshot"
    assert "⚠ BeatLeader star stats: failed to collect during snapshot." in infos[0][2]
    assert seen["clipped"] == []


@pytest.mark.parametrize(("language", "cancelling"), [
    ("ja", "キャンセル中...（現在の通信の完了を待機しています）"),
    ("en", "Cancelling... (waiting for the current request to finish)"),
])
def test_progress_dialog_cancel(app, tmp_path, monkeypatch, language, cancelling):
    result, seen, infos, warnings = _run_snapshot(app, tmp_path, monkeypatch, language, STEPS[:1], cancel=True)
    assert result is False
    assert cancelling in seen["labels"]
    assert seen["clipped"] == []
    # キャンセルではエラーのダイアログを出さない
    assert warnings == [] and infos == []
