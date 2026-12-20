"""テスト共通の設定：API の失敗ログ・リクエストログを本物の logs/ ではなく一時フォルダに書く。"""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))


@pytest.fixture(autouse=True, scope="session")
def _isolate_logs(tmp_path_factory):
    from mybeatsaberstats import api_error_log, beatleader, http_client
    from mybeatsaberstats.collector import beatleader as collector_bl

    log_root = tmp_path_factory.mktemp("logs_root")
    log_dir = log_root / "logs"
    mp = pytest.MonkeyPatch()
    # api_error_log は呼ぶたびに BASE_DIR / "logs" を組み立てる
    mp.setattr(api_error_log, "BASE_DIR", log_root)
    mp.setattr(beatleader, "LOG_DIR", log_dir)
    mp.setattr(beatleader, "LOG_PATH", log_dir / "beatleader_api.log")
    mp.setattr(collector_bl, "LOG_DIR", log_dir)
    mp.setattr(collector_bl, "LOG_PATH", log_dir / "beatleader_api.log")
    mp.setattr(http_client, "REQUEST_LOG_PATH", log_dir / "api_requests.log")
    yield log_dir
    mp.undo()


@pytest.fixture(autouse=True)
def _isolate_settings(tmp_path_factory, monkeypatch):
    """settings.json を一時フォルダの複製にする（表示設定の保存で本物の設定を書き換えない）。

    表示設定（display_visibility）は複製から外し、全部表示から始める。以前の比較画面の状態の引き継ぎ元も
    一時フォルダ（無いファイル）にする。比較画面は自分の設定ファイル（各テストで差し替え済み）から引き継ぐ。
    """
    import json

    from mybeatsaberstats import display_settings, settings_store

    folder = tmp_path_factory.mktemp("settings")
    path = folder / "settings.json"
    data = settings_store._read_json(settings_store._SETTINGS_PATH)
    data.pop(display_settings.SETTINGS_KEY, None)
    data.pop("ss_pp_mode", None)
    data.pop("ss_include_ppv2", None)
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(settings_store, "_SETTINGS_PATH", path)
    monkeypatch.setattr(display_settings, "_legacy_compare_path", lambda: folder / "snapshot_compare.json")
    yield path


@pytest.fixture(scope="module")
def release_qt_dialogs():
    """Python の終了処理に入る前に Qt の遅延削除を済ませる。"""
    import gc
    from PySide6.QtCore import QEvent
    from PySide6.QtWidgets import QApplication

    yield
    if QApplication.instance() is not None:
        QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        gc.collect()
