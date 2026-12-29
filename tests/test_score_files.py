"""一覧のキャッシュを再起動後に読み込む場合の検証。"""
import json
from pathlib import Path

import pytest

from mybeatsaberstats.playlist import score_files as files


@pytest.mark.parametrize("kind", ["ss_scores", "bl_scores", "bl_ranked"])
@pytest.mark.parametrize("damage", [
    "none", "old", "missing_row", "short", "long", "object", "null", "duplicate", "no_count", "suffix",
])
def test_index_integrity(tmp_path, monkeypatch, kind, damage):
    score = {"rank": 15, "pp": 77.5, "badCuts": 2, "missedNotes": 1}
    if kind == "bl_ranked":
        items = [{"id": "a", "song": {"name": "曲"}, "difficulty": {"stars": 8.5}}, {}]
        raw = {"pages": [{"data": {"data": items}}]}
    else:
        raw = {"scores": {"a": {"score": score} if kind == "ss_scores" else score, "b": {}}}
    path = tmp_path / "source.json"
    original = json.dumps(raw).encode()
    path.write_bytes(original)
    sig = files.signature(path)
    expected = files.load(path, kind)
    if kind == "bl_ranked":
        assert expected[0]["difficulty"]["stars"] == 8.5
        assert expected[1]["difficulty"]["stars"] is None
    else:
        a, b = expected.values()
        if kind == "ss_scores":
            a, b = a["score"], b["score"]
        assert {key: a[key] for key in score} == score
        assert b["rank"] is b["pp"] is None

    index = files.index_path(path)
    good = index.read_bytes()
    data = json.loads(good)
    rows = data["rows"]
    if damage == "old":
        data["version"] = 2
        del data["count"], data["crc32"]
    elif damage == "missing_row":
        rows.pop()
    elif damage == "short":
        rows[0].pop(2)
    elif damage == "long":
        rows[0].append(None)
    elif damage == "object":
        rows[0] = dict(enumerate(rows[0]))
    elif damage == "null":
        column = {"ss_scores": 2, "bl_scores": 3, "bl_ranked": len(files._MAP) + len(files._MAP_SONG)}[kind]
        assert rows[0][column] is not None
        rows[0][column] = None
    elif damage == "duplicate":
        rows[1] = rows[0]
    elif damage == "no_count":
        del data["count"]
    if damage in ("short", "long", "object") or (damage == "duplicate" and kind != "bl_ranked"):
        # CRC が一致する場合も行の構造を検査する。
        files._save_index(path, kind, sig, rows)
    elif damage == "suffix":
        index.write_bytes(good[:-1] + b',"count":0,"rows":[]}')
    elif damage != "none":
        index.write_text(json.dumps(data, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")

    reads = []
    read_text = Path.read_text

    def track(p, *args, **kwargs):
        if p == path:
            reads.append(p)
        return read_text(p, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", track)
    for _ in range(2):
        files._memory.clear()
        actual = files.load(path, kind)
        assert actual == expected
        assert files.load(path, kind) is actual
        assert index.read_bytes() == good
    assert reads == ([] if damage == "none" else [path])
    assert path.read_bytes() == original and files.signature(path) == sig


@pytest.mark.parametrize("kind", ["ss_scores", "bl_scores", "bl_ranked"])
def test_empty_source_and_wrong_count(tmp_path, kind, monkeypatch):
    path = tmp_path / "empty.json"
    path.write_bytes(b"{}")
    expected = [] if kind == "bl_ranked" else {}
    assert files.load(path, kind) == expected
    index = files.index_path(path)
    good = index.read_bytes()
    # CRC が一致していても、記録された行数と実際の行数が異なれば再構築する。
    body = good.rsplit(files._CRC_FIELD, 1)[0].replace(b'"count":0', b'"count":1')
    index.write_bytes(body + files._crc_suffix(body))
    assert index.read_bytes() != good
    files._memory.clear()
    assert files.load(path, kind) == expected
    assert index.read_bytes() == good
    files._memory.clear()
    monkeypatch.setattr(Path, "read_text", lambda *a, **kw: pytest.fail("元の JSON を再読込"))
    assert files.load(path, kind) == expected
