import json

import pytest
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QTextCursor
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QColorDialog, QPushButton

from mybeatsaberstats.playlist import map_memo as mm
from mybeatsaberstats.playlist.memo_markup import Markup
from mybeatsaberstats.playlist_view import _MemoEditDialog

BRAIN = "Normal🌟4.71→🌟6.41<br>Hard🌟6.63→🌟8.28<br>Expert🌟10.06→🌟10.16<br>Expert+🌟12.03→🌟12.18"
INFO = mm.SongInfo("A" * 40, "Brain Power", level_author="ZenithGD")


@pytest.fixture
def dialog(tmp_path):
    app = QApplication.instance() or QApplication([])
    from mybeatsaberstats.playlist.memo_editor import MemoEditor
    MemoEditor.last_pane, MemoEditor.last_emoji_group = "preview", None
    dialogs = []

    def create(text=None):
        if text is not None:
            (tmp_path / f"{INFO.song_hash}(test).json").write_text(
                json.dumps({"memo": text, "extra": [42]}), encoding="utf-8-sig")
        d = _MemoEditDialog(tmp_path, INFO, mm.load_memo(tmp_path, INFO.song_hash))
        dialogs.append(d)
        return d

    yield create
    for d in dialogs:
        d.close()
        d.deleteLater()
    app.processEvents()


def select(m, first, last):
    c = m.input.textCursor()
    c.setPosition(first)
    c.setPosition(last, QTextCursor.MoveMode.KeepAnchor)
    m.input.setTextCursor(c)


def test_brain_power_no_rewrite(dialog):
    d = dialog(BRAIN)
    m = d._memo
    assert m.lines == mm.count_lines(BRAIN) == 4
    assert m.preview.toPlainText() == m.input.toPlainText() == BRAIN.replace("<br>", "\n")
    m.tags.click()
    assert m.input.toPlainText() == BRAIN and m.lines == 4
    m.tags.click()
    m.toggle.click()
    assert m.preview.isHidden()
    m.toggle.click()
    assert not m.preview.isHidden()
    path = d._opened.path
    before = path.stat().st_mtime_ns, path.read_bytes()
    d._save()
    assert before == (path.stat().st_mtime_ns, path.read_bytes())


def test_composite_round_trip_and_clear(dialog, monkeypatch):
    d = dialog("🌟日本語🌟")
    m = d._memo
    select(m, 2, 5)
    monkeypatch.setattr(QColorDialog, "getColor", lambda *args: QColor("#11aaff"))
    for key in ("b", "i", "u", "s", "color", "mark"):
        m.actions[key].click()
    m.size_box.activated.emit(m.size_box.findText("150%"))
    raw = "🌟<b><i><u><s><color=#11aaff><mark=#11aaff60><size=150%>日本語</size></mark></color></s></u></i></b>🌟"
    assert m.source == raw
    assert m.input.textCursor().selectedText() == "日本語"
    m.tags.click()
    assert m.input.toPlainText() == raw
    m.tags.click()
    assert m.input.textCursor().selectedText() == "日本語"
    d._save()
    again = dialog()
    assert again._opened.text == raw
    assert json.loads(again._opened.raw)["extra"] == [42]
    m = again._memo
    select(m, 3, 4)
    m.actions["clear"].click()
    assert "</b>本<b>" in m.source
    m.input.selectAll()
    m.actions["clear"].click()
    assert m.source == "🌟日本語🌟"
    QTest.keyClick(m.input, Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier)
    assert "</b>本<b>" in m.source
    again.reject()
    assert dialog()._opened.text == raw


def test_source_mode_and_preservation(dialog):
    original = "<new a='🌟'><B>a <i>e\u0301</i></B></new>\r\nx<BR>y"
    d = dialog(original)
    m = d._memo
    m.tags.click()
    m.tags.click()
    assert m.source == original
    m.input.insertPlainText("!")
    assert m.source == mm.normalize_newlines(original) + "!"
    m.tags.click()
    m.input.insertPlainText("<color=#123456>字</color>")
    assert m.preview.toPlainText().endswith("x\ny!字")
    m.tags.click()
    d._save()
    assert dialog()._opened.text == mm.normalize_newlines(original) + "!<color=#123456>字</color>"


def test_layout_and_input_limit(dialog):
    m = dialog("1<br>2\n3<BR>4<br>5")._memo
    assert m.lines == 5 and m.warning.isHidden()
    assert "2↲\n3" in m.preview.toPlainText()
    m.actions["br"].click()
    assert m.source.endswith("<br>") and m.lines == 6 and not m.warning.isHidden()
    m.tags.click()
    m.input.setPlainText("<size=200%>one<br>two<br>three<br>four</size>")
    assert m.lines == 4 and not m.warning.isHidden()
    m.input.setPlainText("長いメモ" * 150)
    assert m.lines > 5 and not m.warning.isHidden()


def test_delete_formatted_and_cancel(dialog):
    d = dialog("<b>🌟</b>")
    path = d._opened.path
    d._editor.selectAll()
    d._editor.textCursor().removeSelectedText()
    assert d._memo.source == ""
    d.reject()
    assert path.exists()
    d = dialog()
    d._editor.selectAll()
    d._editor.textCursor().removeSelectedText()
    d._save()
    assert not path.exists()


def test_repeated_characters(dialog):
    m = dialog("<b>😀</b><i>😀</i>\n<br>")._memo
    select(m, 0, 2)
    m.input.textCursor().removeSelectedText()
    assert m.source == "<i>😀</i>\n<br>"
    select(m, 2, 3)
    m.input.textCursor().removeSelectedText()
    assert m.source == "<i>😀</i><br>"


def test_unrelated_markup_unchanged():
    raw = "<b>a</b><b>b</b><unknown><size=4>字</size></unknown>"
    model = Markup(raw)
    assert model.replace(len(model.text), len(model.text), "!") == raw + "!"
    assert mm.count_lines("<noparse><br></noparse><br>") == 2

def test_literal_boundaries_and_noparse(dialog):
    m = dialog("<b><future>x</future></b>")._memo
    m.input.selectAll()
    m.actions["clear"].click()
    assert m.source == "<future>x</future>"
    select(m, 1, 3)
    assert not m.actions["b"].isEnabled()
    m.tags.click()
    m.input.setPlainText("<noparse>abc</noparse>")
    m.tags.click()
    select(m, 9, 12)
    assert not m.actions["b"].isEnabled()
    select(m, 10, 10)
    m.actions["br"].click()
    assert m.source == "<noparse>a\nbc</noparse>"


def test_explicit_nbsp_edit(dialog):
    m = dialog("A\u00a0B")._memo
    m.tags.click()
    select(m, 1, 2)
    m.input.insertPlainText(" ")
    assert m.source == "A B"


def test_preview_cjk_width_preserves_markup(dialog):
    raw = "<b>ABCあいうDEF</b><br>★→"
    m = dialog(raw)._memo
    cursor = QTextCursor(m.preview.document())
    cursor.setPosition(1)
    latin = cursor.charFormat()
    cursor.setPosition(4)
    kana = cursor.charFormat()
    assert kana.fontStretch() > latin.fontStretch()
    assert kana.fontWeight() == latin.fontWeight()
    assert m.preview.toPlainText() == "ABCあいうDEF\n★→"
    assert m.source == raw


def test_quick_presets(dialog):
    from mybeatsaberstats.playlist.memo_presets import COLORS, SYMBOLS, colored
    d = dialog("<b>ABC</b><unknown>🌟")
    m = d._memo
    for name, color in COLORS.items():
        select(m, 0, 3)
        m.preset(name)
        assert f"<b><color={color}>ABC</color></b>" in m.source
    m.input.moveCursor(QTextCursor.MoveOperation.End)
    for name in COLORS:
        m.preset(name)
        assert m.source.endswith(colored(name))
    for s in SYMBOLS:
        m.preset(s)
    before = m.source
    assert before.endswith(SYMBOLS)
    m.insert_lines(colored("Easy") + "\n" + colored("Hard"))
    assert m.source == before + "\n" + colored("Easy") + "\n" + colored("Hard")
    m.history(False)
    assert m.source == before
    m.insert_lines(colored("Hard"))
    m.input.insertPlainText(" OK")
    assert m.input.toPlainText().endswith("\nHard OK")
    saved = m.source
    d._save()
    reopened = dialog()
    assert reopened._memo.source == saved
    reopened._memo.preset("♥")
    reopened.reject()
    assert dialog()._memo.source == saved


def test_insert_does_not_split_tags_or_erase_selection(dialog):
    m = dialog("<unknown>X<noparse><br></noparse><b>END</b>")._memo
    select(m, 0, 3)
    m.preset("♥")
    assert m.source.startswith("<unknown>♥X")
    m.tags.click()
    pos = m.source.index("<b>") + 1
    select(m, pos, pos)
    m.preset("Easy")
    assert m.source.endswith("<b><color=#35C878>Easy</color>END</b>")
    m.history(False)
    assert m.source.endswith("<b>END</b>")


def _preset_menu(m):
    from PySide6.QtWidgets import QLabel, QMenu, QPushButton
    m.open_presets()
    menu = m.findChildren(QMenu, "memo_presets")[-1]
    return menu, {b.text(): b for b in menu.findChildren(QPushButton)}, [x.text() for x in menu.findChildren(QLabel)]


def test_preset_menu_buttons(dialog):
    from mybeatsaberstats.playlist.memo_presets import COLORS, SYMBOLS
    from mybeatsaberstats.tooltips import apply_tooltip_language
    apply_tooltip_language("ja")
    try:
        m = dialog("前と後")._memo
        menu, buttons, labels = _preset_menu(m)
        assert set(buttons) == {*COLORS, *SYMBOLS, "PPv2.9 を挿入", "PPv3 を挿入", "リウェイト履歴"}
        assert labels == ["難易度名を挿入", "記号"]
        assert not buttons["リウェイト履歴"].isEnabled()
        assert "キャッシュにありません" in buttons["リウェイト履歴"].toolTip()
        menu.close()
        line = "<color=#35C878>Easy</color>⭐4.19→⭐4.99"
        m.reweights = lambda: line
        select(m, 1, 1)
        menu, buttons, _ = _preset_menu(m)
        buttons["リウェイト履歴"].click()
        assert m.source == f"前\n{line}\nと後"
        m.input.insertPlainText("X")  # カーソルは入れた行の後
        assert m.source.index("X") > m.source.index("4.99")
    finally:
        apply_tooltip_language("en")


def test_reweight_lines():
    from mybeatsaberstats.playlist.memo_presets import COLORS, in_memo, reweight_lines
    assert reweight_lines({}) == ""
    easy = ["⭐4.59(v2.9)", "⭐5.21", "⭐3.46(v3)"]
    text = reweight_lines({"Easy": easy, "Expert+": ["⭐9.28(v2.9)", "⭐9.21(v3)"]})
    assert text == ("<color=#35C878>Es</color>⭐4.59(v2.9)→⭐5.21→⭐3.46(v3)\n"
                    "<color=#BC78FF>E+</color>⭐9.28(v2.9)→⭐9.21(v3)")
    assert len(reweight_lines({n: ["⭐1.00(v2.9)"] for n in COLORS}).splitlines()) == 5
    assert in_memo(f"前\n{text}", "Easy", easy)
    old = "<color=#35C878>Easy</color>⭐4.59→⭐5.21"  # 旧形式で挿入した行
    assert in_memo(old, "Easy", ["⭐4.59(v2.9)", "⭐5.21"])
    assert not in_memo(old, "Easy", easy)  # PPv3 の★は本文に無いので、ツールチップに出す


@pytest.mark.parametrize("available", [(), ("ppv2",), ("ppv3",), ("ppv2", "ppv3")])
def test_ranked_inserts(dialog, tmp_path, available):
    from mybeatsaberstats.playlist.memo_presets import ranked_lines, colored
    from mybeatsaberstats.ss_realm import mode_cache_dir
    from mybeatsaberstats.tooltips import apply_tooltip_language

    def board(code, stars, mode="SoloStandard", digest=INFO.song_hash, ranked=True):
        return dict(songHash=digest, difficulty=dict(gameMode=mode, difficulty=code),
                    ranked=ranked, stars=stars)

    d = dialog("")
    m = d._memo
    m.ratings = lambda key: ranked_lines(tmp_path, INFO.song_hash.lower(), "Standard", key)
    expected = {"ppv2": colored("Hard") + " ⭐4.12\n" + colored("Expert") + " ⭐6.78",
                "ppv3": colored("Hard") + " ⭐5.00\n" + colored("Expert+") + " ⭐9.13"}
    apply_tooltip_language("ja")
    try:
        for key, label in (("ppv2", "PPv2.9"), ("ppv3", "PPv3")):
            folder = mode_cache_dir(tmp_path, key)
            folder.mkdir(exist_ok=True)
            rows = [board(1, 2, ranked=False), board(3, 3, "SoloOneSaber"),
                    board(3, 7, digest="B" * 40), board(3, 0)]
            if key in available:
                rows += ([board(7, 6.78), board(5, 4.12)] if key == "ppv2" else
                         [board(9, 9.13), board(5, 5)])
            path = folder / "scoresaber_ranked_maps.json"
            path.write_text(json.dumps(dict(leaderboards=dict(enumerate(rows)))))
            menu, buttons, _ = _preset_menu(m)
            btn = buttons[label + " を挿入"]
            assert btn.isEnabled() == (key in available)
            if btn.isEnabled():
                btn.click()
            else:
                assert "キャッシュ" in btn.toolTip()
                menu.close()
        assert m.source == "\n".join(expected[k] for k in available)
        if available:
            d._save()
            assert dialog()._memo.source == m.source
    finally:
        apply_tooltip_language("en")


def _bindings(folder, keys, excluded=()):
    (folder / "#key_bindings.json").write_text(
        json.dumps({"keys": keys, "excluded": list(excluded)}), encoding="utf-8")


def test_mapmemo_emojis(tmp_path):
    from mybeatsaberstats.playlist.memo_presets import mapmemo_emojis
    assert mapmemo_emojis(tmp_path) == {} and mapmemo_emojis(None) == {}
    (tmp_path / "#key_bindings.json").write_text("{broken", encoding="utf-8")
    assert mapmemo_emojis(tmp_path) == {}
    _bindings(tmp_path, [
        {"keyNo": 1, "type": "Literal", "label": "!", "char": "!"},
        {"keyNo": 1, "type": "emoji", "label": "😀",
         "ranges": [{"start": "0x1F600", "end": "0x1F603"}, {"start": "9728", "end": "9728"},
                    {"start": "U+9729", "end": "U+9729"}, {"start": "U+1F600", "end": "U+1F600"}]},
        {"keyNo": 2, "type": "Emoji", "label": "", "ranges": [{"start": "0x1F525", "end": "0x1F525"}]},
        {"keyNo": 3, "type": "Emoji", "label": "big", "ranges": [{"start": "0x1F000", "end": "0x1F900"}]},
        {"keyNo": 4, "type": "Emoji", "label": "none"},
    ], excluded=["0x1F601"])
    assert mapmemo_emojis(tmp_path) == {"😀": ["😀", "😂", "😃", "☀", "☁"], "🔥": ["🔥"]}


def test_emoji_insert(dialog, tmp_path):
    m = dialog("A<b>B</b>")._memo
    assert m.emoji_tab.isHidden()
    m.show_pane("emoji")
    assert m.pane == "preview" and not m.preview.isHidden()
    _bindings(tmp_path, [
        {"keyNo": 1, "type": "Emoji", "label": "😀", "ranges": [{"start": "0x1F600", "end": "0x1F602"}]},
        {"keyNo": 2, "type": "Emoji", "label": "🔥", "ranges": [{"start": "0x1F525", "end": "0x1F525"}]},
    ])
    m = dialog()._memo
    assert not m.emoji_tab.isHidden() and m.emoji_panel.isHidden()
    m.emoji_tab.click()
    assert m.pane == "emoji" and m.preview.isHidden() and not m.emoji_panel.isHidden()

    def items():
        return [b for b in m.emoji_items.findChildren(QPushButton, "memo_emoji_item") if not b.isHidden()]

    assert [b.text() for b in items()] == ["😀", "😁", "😂"]
    select(m, 1, 2)
    [b for b in m.findChildren(QPushButton, "memo_emoji_group") if b.text() == "🔥"][0].click()
    QApplication.processEvents()
    assert [b.text() for b in items()] == ["🔥"]
    items()[0].click()
    # Inserted after the selection, outside the bold run; the pane stays open for more input.
    assert m.source == "A<b>B</b>🔥" and m.emoji_group == "🔥"
    items()[0].click()
    assert m.source == "A<b>B</b>🔥🔥" and not m.emoji_panel.isHidden()
    # The next memo opens with the same pane and category; clicking the open tab folds it.
    m2 = dialog()._memo
    assert m2.pane == "emoji" and m2.emoji_group == "🔥"
    m2.emoji_tab.click()
    assert m2.pane is None and m2.preview.isHidden() and m2.emoji_panel.isHidden()
    m2.toggle.click()
    assert m2.pane == "preview" and not m2.preview.isHidden()


def test_pane_switch_keeps_fitted_height(dialog, tmp_path):
    _bindings(tmp_path, [{"keyNo": 1, "type": "Emoji", "label": "😀",
                          "ranges": [{"start": "0x1F600", "end": "0x1F64F"}]}])
    d = dialog()
    d.show()
    QApplication.processEvents()
    m = d._memo
    preview_h = d.height()
    m.emoji_tab.click()
    QApplication.processEvents()
    assert d.height() > preview_h
    m.toggle.click()
    QApplication.processEvents()
    assert d.height() == preview_h
    # Folding is remembered even without the MapMemo keyboard file.
    m.toggle.click()
    (tmp_path / "#key_bindings.json").unlink()
    assert dialog()._memo.pane is None


def test_preview_fits_max_lines(dialog):
    m = dialog(BRAIN + "<br>x")._memo
    m.show()
    QApplication.processEvents()
    assert m.lines == mm.MAX_LINES
    bar = m.preview.verticalScrollBar()
    assert bar.maximum() == 0
    assert m.preview.height() < (mm.MAX_LINES + 1) * m.single_height + 16
    spacing = m.input.fontMetrics().lineSpacing()
    assert mm.MAX_LINES * spacing < m.input.minimumHeight() < (mm.MAX_LINES + 1) * spacing + 16
    m.input.moveCursor(QTextCursor.MoveOperation.End)
    QTest.keyClick(m.input, Qt.Key.Key_Return)
    QApplication.processEvents()
    assert m.lines == mm.MAX_LINES + 1 and bar.maximum() > 0
