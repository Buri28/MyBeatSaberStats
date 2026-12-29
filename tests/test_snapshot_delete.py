import json
from dataclasses import MISSING, fields

from PySide6.QtWidgets import QApplication, QMessageBox

from mybeatsaberstats import player_app, snapshot_graph, snapshot_view, ss_realm
from mybeatsaberstats.snapshot import Snapshot


def test_delete_selected_snapshot(tmp_path, monkeypatch, release_qt_dialogs):
    app = QApplication.instance() or QApplication([])
    folder = tmp_path / "snapshots"
    for module in (player_app, snapshot_view, snapshot_graph):
        monkeypatch.setattr(module, "BASE_DIR", tmp_path)
    monkeypatch.setattr(player_app.EventsPanel, "_fetch", lambda self: None)
    monkeypatch.setattr(player_app.StartupUpdateChecker, "start", lambda self: None)
    monkeypatch.setattr(player_app.PlayerAvatarWidget, "set_ids", lambda *args, **kwargs: None)
    for module in (player_app, snapshot_view):
        monkeypatch.setattr(module, "SNAPSHOT_DIR", folder)
    monkeypatch.setattr(ss_realm, "load_mode", lambda: ss_realm.PPV3)
    monkeypatch.setattr(ss_realm, "load_include_ppv2", lambda: True)
    cache = tmp_path / "cache" / "scores.json"
    cache.parent.mkdir()
    cache.write_bytes(b"shared")

    def save(name, day, player="123", failed=False):
        values = {f.name: None for f in fields(Snapshot)
                  if f.default is MISSING and f.default_factory is MISSING}
        values.update(steam_id=player, scoresaber_name="Test",
                      taken_at=f"2026-12-{day}T00:00:00Z",
                      scoresaber_v3_fetch_status="failed" if failed else "ok",
                      scoresaber_v3_pp=None if failed else 10)
        return Snapshot(**values).save(folder / (name + ".json"))

    failed = save("a", 26, failed=True)
    latest = save("b", 25)
    old = save("c", 24)
    other = save("d", 26, "456")
    original = {p: p.read_bytes() for p in folder.iterdir()}
    previous = {"snapshot_a_file": failed.name, "snapshot_a_taken_at": Snapshot.load(failed).taken_at}
    (cache.parent / "snapshot_compare.json").write_text(json.dumps({
        "player_a": "123", **previous, "per_player": {"123": previous}
    }))
    messages, errors = [], []
    approve = False

    def respond(box):
        messages.append(box.text())
        assert box.defaultButton() == box.escapeButton()
        assert box.buttonRole(box.defaultButton()) == QMessageBox.ButtonRole.RejectRole
        button = next(b for b in box.buttons() if box.buttonRole(b) ==
                      QMessageBox.ButtonRole.DestructiveRole) if approve else box.defaultButton()
        button.click()

    monkeypatch.setattr(QMessageBox, "exec", respond)
    monkeypatch.setattr(QMessageBox, "warning", lambda *args: errors.append(args))
    window = player_app.PlayerWindow()
    try:
        delete = window._delete_snapshot
        combo = window.snapshot_combo
        delete()
        assert "123" in messages[0] and combo.currentText() in messages[0]
        assert "failed" in messages[0] or "取得失敗" in messages[0]
        assert {p: p.read_bytes() for p in folder.iterdir()} == original
        approve = True
        with monkeypatch.context() as lock:
            def deny(path):
                raise PermissionError("locked")
            lock.setattr(type(failed), "unlink", deny)
            delete()
        assert len(errors) == 1 and failed.exists() and combo.count() == 3
        delete()
        assert not failed.exists() and combo.currentData() == Snapshot.load(latest).taken_at
        combo.setCurrentIndex(1)
        delete()
        assert not old.exists() and combo.count() == 1 and combo.currentIndex() == 0
        assert latest.read_bytes() == original[latest] and other.read_bytes() == original[other]
        compare = snapshot_view.SnapshotCompareDialog(window, initial_steam_id="123")
        assert compare.combo_a.currentData() == Snapshot.load(latest).taken_at
        graph = player_app.SnapshotGraphDialog(window, window._snapshots_by_player["123"])
        for records in (compare._snapshots_by_player["123"], graph._snapshots):
            assert [s.taken_at for s in records] == [Snapshot.load(latest).taken_at]
        compare.deleteLater()
        graph.deleteLater()
        latest.write_bytes(original[latest] + b" ")
        delete()
        assert len(errors) == 2 and latest.exists()
        window.reload_snapshots()
        delete()
        assert window._current_player_id() == "456" and other.read_bytes() == original[other]
        delete()
        assert not list(folder.iterdir()) and not window._snapshots_by_player
        assert not combo.count() and not window.snapshot_delete_button.isEnabled()
        assert not window.star_table.rowCount() and not window._ss_id_label.text()
        assert cache.read_bytes() == b"shared"
    finally:
        window.close()
        # 画面の作成時に予約された処理が残ったまま破棄すると、Python の終了時に異常終了することがある。
        app.processEvents()
        window.deleteLater()
