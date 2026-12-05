import json
from dataclasses import fields

import pytest

from mybeatsaberstats import steam_playtime
from mybeatsaberstats.collector import collector
from mybeatsaberstats.snapshot import Snapshot


STEAM_ID = "76561197960265729"


def _write_vdf(root, account_id, app_contents):
    path = root / "userdata" / str(account_id) / "config" / "localconfig.vdf"
    path.parent.mkdir(parents=True)
    path.write_text(
        '"UserLocalConfigStore" { "Software" { "Valve" { "Steam" { "Apps" {\n'
        '  // "620980" { "Playtime" "999" }\n'
        '  "620981" { "Playtime" "999" }\n'
        f'  "620980" {{ {app_contents} }}\n'
        '} } } } }',
        encoding="utf-8-sig",
    )
    return path


def test_selects_requested_account(tmp_path, monkeypatch):
    monkeypatch.setattr(steam_playtime, "_steam_root", lambda: tmp_path)
    _write_vdf(tmp_path, 1, '"Playtime" "0"')
    _write_vdf(tmp_path, 2, '"playtime" "125" "LastPlayed" "invalid"')

    assert steam_playtime.read_steam_playtime(STEAM_ID) == 0
    assert steam_playtime.read_steam_playtime("76561197960265730") == 125
    assert steam_playtime.read_steam_playtime("76561197960265731") is None
    assert steam_playtime.read_steam_playtime("not-an-id") is None


@pytest.mark.parametrize("contents", [
    '"LastPlayed" "123"', '"Playtime" ""', '"Playtime" "-1"',
    '"Playtime" "1.5"', '"Playtime" "invalid"', '"Playtime" { "value" "5" }',
    '"Playtime" "8" }',
])
def test_missing_or_invalid_playtime(tmp_path, monkeypatch, contents):
    monkeypatch.setattr(steam_playtime, "_steam_root", lambda: tmp_path)
    _write_vdf(tmp_path, 1, contents)
    assert steam_playtime.read_steam_playtime(STEAM_ID) is None


def test_unavailable_steam_or_unreadable_vdf(tmp_path, monkeypatch):
    monkeypatch.setattr(steam_playtime, "_steam_root", lambda: None)
    assert steam_playtime.read_steam_playtime(STEAM_ID) is None

    monkeypatch.setattr(steam_playtime, "_steam_root", lambda: tmp_path)
    path = _write_vdf(tmp_path, 1, '"Playtime" "8"')
    path.unlink()
    path.mkdir()
    assert steam_playtime.read_steam_playtime(STEAM_ID) is None


@pytest.mark.parametrize("contents, expected", [('"Playtime" "0"', 0), ('"Playtime" "-1"', None)])
def test_collect_save_and_load_playtime(tmp_path, monkeypatch, contents, expected):
    def block_network(*args, **kwargs):
        pytest.fail("Snapshot collection attempted a network request")

    monkeypatch.setattr("requests.sessions.Session.request", block_network)
    monkeypatch.setattr(steam_playtime, "_steam_root", lambda: tmp_path)
    monkeypatch.setattr(collector, "CACHE_DIR", tmp_path / "cache")
    _write_vdf(tmp_path, 1, contents)
    collector._save_player_index({STEAM_ID: {"beatleader": collector.BeatLeaderPlayer(STEAM_ID, "Fixture", "JP", 1, 1, 1)}})
    options = collector.SnapshotOptions(**{
        field.name: False for field in fields(collector.SnapshotOptions) if field.name.startswith("fetch_")
    })
    snapshot_dir = tmp_path / "snapshots"

    result = collector.create_snapshot_for_steam_id(STEAM_ID, snapshot_dir=snapshot_dir, options=options)
    path, = snapshot_dir.glob("*.json")
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert result.steam_playtime_minutes == saved["steam_playtime_minutes"] == expected
    assert Snapshot.load(path).steam_playtime_minutes == expected

    del saved["steam_playtime_minutes"]
    legacy = tmp_path / "legacy.json"
    legacy.write_text(json.dumps(saved), encoding="utf-8")
    assert Snapshot.load(legacy).steam_playtime_minutes is None
