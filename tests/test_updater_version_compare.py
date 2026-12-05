"""アップデーターの版の比較。v1.0.0 がβ（プレリリース）の版より新しいと判定されることの確認。

変更前は '1.0.0-beta' のような接尾辞付きの版を数値に変換できず、比較が常に False
（更新なし）になっていた。
"""
from __future__ import annotations

import pytest

import mybeatsaberstats.updater as up


@pytest.mark.parametrize(
    "newer, older",
    [
        ("1.0.0", "0.9.1"),
        ("v1.0.0", "0.9.1"),
        ("1.0.0", "0.9.1-beta"),
        ("1.0.0", "1.0.0-beta"),
        ("1.0.0", "1.0.0-beta.2"),
        ("1.0.0", "1.0.0b1"),
        ("1.0.0", "1.0.0 β"),
        ("1.0.0", "1.0.0β"),
        ("1.0.0", "1.0.0-rc1"),
        ("1.0.0-rc1", "1.0.0-beta2"),
        ("1.0.0-beta2", "1.0.0-beta1"),
        ("1.0.0-beta", "1.0.0-alpha"),
        ("1.0.0-beta", "0.9.1"),
        ("1.0.10", "1.0.9"),
        ("1.0.1", "1.0"),
    ],
)
def test_newer_version_is_greater(newer: str, older: str) -> None:
    assert up._version_gt(newer, older) is True
    assert up._version_gt(older, newer) is False


@pytest.mark.parametrize("a, b", [("1.0.0", "1.0.0"), ("v1.0.0", "1.0.0"), ("1.0", "1.0.0"), ("1.0.0-beta", "1.0.0b")])
def test_same_version_is_not_greater(a: str, b: str) -> None:
    assert up._version_gt(a, b) is False
    assert up._version_gt(b, a) is False


@pytest.mark.parametrize("bad", ["", "abc", "1.0.0-unknown", "1.x.0"])
def test_unparsable_version_is_never_newer(bad: str) -> None:
    assert up._version_gt("1.0.0", bad) is False
    assert up._version_gt(bad, "1.0.0") is False


@pytest.mark.parametrize("current", ["0.9.1", "0.9.1-beta", "1.0.0-beta", "1.0.0b1"])
def test_release_1_0_0_is_offered_as_update(monkeypatch: pytest.MonkeyPatch, current: str) -> None:
    monkeypatch.setattr(up, "_list_source_files_at_tag", lambda tag: [])
    monkeypatch.setattr(up, "_find_release_zip_asset_url", lambda release, asset_prefix=None: None)
    info = up._build_update_info_from_release(
        {"tag_name": "v1.0.0", "body": ""},
        current_version=current,
        force_update=False,
        asset_prefix=None,
    )
    assert info.has_update is True
    assert info.latest_version == "1.0.0"


@pytest.mark.parametrize("current", ["1.0.0", "1.0.1"])
def test_no_update_when_current_is_same_or_newer(monkeypatch: pytest.MonkeyPatch, current: str) -> None:
    monkeypatch.setattr(up, "_list_source_files_at_tag", lambda tag: [])
    monkeypatch.setattr(up, "_find_release_zip_asset_url", lambda release, asset_prefix=None: None)
    info = up._build_update_info_from_release(
        {"tag_name": "v1.0.0", "body": ""},
        current_version=current,
        force_update=False,
        asset_prefix=None,
    )
    assert info.has_update is False
