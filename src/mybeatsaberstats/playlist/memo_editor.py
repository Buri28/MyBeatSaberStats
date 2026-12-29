"""MapMemo editing and approximate in-game layout. Never export Qt HTML."""
from __future__ import annotations

import re
from math import ceil

from PySide6.QtCore import Qt, QSignalBlocker
from PySide6.QtGui import QColor, QFont, QKeySequence, QSyntaxHighlighter, QTextCharFormat, QTextCursor
from PySide6.QtWidgets import (
    QCheckBox, QColorDialog, QComboBox, QFrame, QGridLayout, QMenu, QWidgetAction, QHBoxLayout, QLabel, QPlainTextEdit,
    QPushButton, QTextEdit, QVBoxLayout, QWidget,
)

from ..theme import is_dark
from ..tooltips import set_placeholder, set_text, set_tooltip, ui_text
from .map_memo import MAX_LINES, normalize_newlines
from .memo_markup import Markup, Style, size_ratio, tmp_color
from ..ss_realm import PPV2, PPV3
from .memo_presets import COLORS, SYMBOLS, colored, mapmemo_emojis

# MemoEdit.bsml: 93 units, font size 4. Use a condensed desktop fallback.
_PREVIEW_PX = 18
_WIDTH = round(93 / 4 * _PREVIEW_PX)


def _units(text):
    return len(text.encode("utf-16-le", "surrogatepass")) // 2


def _index(text, units):
    return len(text.encode("utf-16-le", "surrogatepass")[:2 * units].decode("utf-16-le", "ignore"))


def _format(styles, base):
    fmt = QTextCharFormat()
    for style in styles:
        name, value = style.name, style.value
        if name == "b":
            fmt.setFontWeight(QFont.Weight.Bold)
        elif name == "i":
            fmt.setFontItalic(True)
        elif name == "u":
            fmt.setFontUnderline(True)
        elif name == "s":
            fmt.setFontStrikeOut(True)
        elif name == "size":
            fmt.setFontPointSize(base * size_ratio(value))
        elif name in ("color", "mark"):
            # TMP uses RGBA, QColor expects ARGB.
            value = tmp_color(value)
            color = QColor("#" + value[-2:] + value[1:7] if len(value) == 9 else value)
            if name == "color":
                fmt.setForeground(color)
            else:
                fmt.setBackground(color)
    return fmt


class _Highlight(QSyntaxHighlighter):
    """Use layout formats so rendering doesn't create text edits."""
    spans = ()

    def highlightBlock(self, text):
        start = self.currentBlock().position()
        end = start + _units(text)
        for a, b, fmt in self.spans:
            if a >= end:
                break
            if b > start:
                self.setFormat(max(0, a - start), min(b, end) - max(a, start), fmt)


class _Input(QPlainTextEdit):
    def keyPressEvent(self, event):
        for key, reverse in ((QKeySequence.StandardKey.Undo, False), (QKeySequence.StandardKey.Redo, True)):
            if event.matches(key):
                self.parentWidget().history(reverse)
                return
        super().keyPressEvent(event)


class MemoEditor(QWidget):
    # 次にメモを開いたときも、最後に開いていた下の欄（プレビュー・絵文字・畳む）にする
    last_pane = "preview"

    def __init__(self, original, memo_dir=None):
        super().__init__()
        self.original = original
        # Emoji keys of the installed MapMemo keyboard; {} hides the button.
        self.emojis = mapmemo_emojis(memo_dir)
        self.emoji_group = getattr(MemoEditor, "last_emoji_group", None) or next(iter(self.emojis), None)
        self.initial = normalize_newlines(original)
        self.model = Markup(self.initial)
        self.raw = False
        self.past = []
        self.future = []
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        bar = QHBoxLayout()
        bar.setSpacing(4)
        layout.addLayout(bar)
        self.actions = {}

        def button(key, caption, en, ja, callback):
            b = QPushButton(caption)
            b.setAutoDefault(False)
            b.setObjectName("memo_" + key)
            b.setAccessibleName(ui_text(en, ja))
            set_tooltip(b, en, ja)
            b.clicked.connect(callback)
            b.setMinimumHeight(28)
            bar.addWidget(b)
            self.actions[key] = b
            return b

        for key, en, ja in (("b", "Bold", "太字"), ("i", "Italic", "斜体"),
                            ("u", "Underline", "下線"), ("s", "Strikethrough", "取り消し線")):
            b = button(key, key.upper(), en, ja, lambda checked=False, k=key: self.decorate(k))
            font = b.font()
            font.setBold(key == "b")
            font.setItalic(key == "i")
            font.setUnderline(key == "u")
            font.setStrikeOut(key == "s")
            b.setFont(font)
            b.setFixedWidth(32)
        for key, en, ja in (("color", "Text color", "文字色"), ("mark", "Highlight", "背景色")):
            b = button(key, "", en, ja, lambda checked=False, k=key: self.pick(k))
            set_text(b, en, ja)
        self.size_box = QComboBox()
        self.size_box.addItems(["75%", "90%", "100%", "110%", "125%", "150%", "200%"])
        self.size_box.setCurrentText("100%")
        self.size_box.setMinimumHeight(28)
        self.size_box.setMinimumWidth(72)
        set_tooltip(self.size_box, "Text size", "文字サイズ")
        self.size_box.activated.connect(lambda i: self.decorate("size", self.size_box.itemText(i)))
        bar.addWidget(self.size_box)
        set_text(button("clear", "", "Clear formatting", "装飾解除", lambda: self.decorate(None)),
                 "Clear", "装飾解除")
        set_text(button("br", "", "Insert <br>", "改行タグを挿入", self.line_break), "Break", "改行")
        # 開いた側が、この譜面の難易度名・リウェイト履歴（1 難易度 1 行の文）を返す関数を入れる
        self.ratings = None
        self.reweights = lambda: ""
        quick = button("quick", "", "Insert or apply color", "挿入・選択文字の色変更", self.open_presets)
        set_text(quick, "Insert ▾", "挿入 ▾")
        bar.addStretch()
        self.tags = QCheckBox()
        set_text(self.tags, "Show tags", "タグを表示")
        bar.addWidget(self.tags)
        self.input = _Input(self)
        self.input.setAccessibleName(ui_text("Memo text", "メモ本文"))
        # MapMemo の入力欄は MAX_LINES 行まで。それより長いメモはスクロールで見る
        self.input.setMinimumHeight(ceil(self.input.fontMetrics().lineSpacing() * MAX_LINES
                                         + 2 * self.input.document().documentMargin()
                                         + 2 * self.input.frameWidth()) + 2)
        set_placeholder(self.input, "Select text to format it.", "文字を選択して装飾できます。")
        self.input.setUndoRedoEnabled(False)
        self.highlight = _Highlight(self.input.document())
        layout.addWidget(self.input, 1)

        row = QHBoxLayout()
        layout.addLayout(row)
        # 下の欄は「MapMemo プレビュー」と「絵文字」を切り替える。開いている側をもう一度押すと畳む
        self.toggle = QPushButton()
        set_text(self.toggle, "MapMemo preview", "MapMemo プレビュー")
        self.emoji_tab = QPushButton()
        set_text(self.emoji_tab, "Emoji", "絵文字")
        set_tooltip(self.emoji_tab, "Emoji keys of the MapMemo keyboard. Click one to insert it.",
                    "MapMemo のキーボードの絵文字です。押すと、カーソルの位置に挿入します。")
        for tab in (self.toggle, self.emoji_tab):
            tab.setCheckable(True)
            tab.setAutoDefault(False)
            tab.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            row.addWidget(tab)
        self.emoji_tab.setVisible(bool(self.emojis))
        row.addStretch()
        self.count = QLabel()
        row.addWidget(self.count)
        self.preview = QTextEdit()
        self.preview.setReadOnly(True)
        self.preview.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.preview.setLineWrapMode(QTextEdit.LineWrapMode.FixedPixelWidth)
        self.preview.setLineWrapColumnOrWidth(_WIDTH + 16)
        self.preview.setStyleSheet(
            "QTextEdit {color: white; background: qlineargradient(x1:0,y1:0,x2:1,y2:1,"
            " stop:0 #040509, stop:0.55 #091423, stop:1 #16354a); border:1px solid #34506a;"
            " border-radius:6px; padding:0;}"
        )
        self.preview.document().setDocumentMargin(8)
        font = QFont()
        font.setFamilies(["Teko Medium", "Bahnschrift", "Arial Narrow", "Segoe UI"])
        font.setStretch(85)
        font.setWeight(QFont.Weight.Medium)
        font.setPointSizeF(_PREVIEW_PX * 72 / self.logicalDpiY())
        self.preview.setFont(font)
        self.preview.setPlainText("AgjÉÅあ漢字")
        self.single_height = max(1, self.preview.document().size().height() - 16)
        # The in-game box holds MAX_LINES lines; taller memos scroll here.
        self.preview.setFixedHeight(ceil(self.single_height * MAX_LINES) + 16
                                    + 2 * self.preview.frameWidth() + 2)
        layout.addWidget(self.preview)
        self.emoji_panel = self._build_emoji_panel(self.preview.height())
        layout.addWidget(self.emoji_panel)
        self.warning = QLabel()
        self.warning.setWordWrap(True)
        self.warning.setStyleSheet(f"color: {'#FFB74D' if is_dark() else '#B45309'};")
        layout.addWidget(self.warning)
        self.toggle.clicked.connect(lambda: self.show_pane("preview"))
        self.emoji_tab.clicked.connect(lambda: self.show_pane("emoji"))
        self.show_pane(MemoEditor.last_pane)
        self.tags.toggled.connect(self.switch)
        self.input.selectionChanged.connect(self.enable_actions)
        self._load(len(self.model.text), len(self.model.text))
        self.safe = len(self.shown) == len(self.model.text) and not any(
            0xD800 <= ord(c) <= 0xDFFF for c in original
        )
        self.change_start = 0
        self.input.document().contentsChange.connect(self._changing)
        self.input.textChanged.connect(self.edited)

    @property
    def source(self):
        return self.original if self.model.source == self.initial else self.model.source

    def enable_actions(self):
        enabled = not self.raw and self.input.textCursor().hasSelection() and self.model.can_format(*self._selection())
        for key, b in self.actions.items():
            b.setEnabled(enabled or key in ("br", "quick"))
        self.size_box.setEnabled(enabled)

    def _selection(self):
        c = self.input.textCursor()
        return _index(self.shown, c.selectionStart()), _index(self.shown, c.selectionEnd())

    def _load(self, first, last):
        with QSignalBlocker(self.input):
            self.input.setPlainText(self.model.source if self.raw else self.model.text)
            self.shown = self._document_text()
            cursor = self.input.textCursor()
            cursor.setPosition(_units(self.shown[:first]))
            cursor.setPosition(_units(self.shown[:last]), QTextCursor.MoveMode.KeepAnchor)
            self.input.setTextCursor(cursor)
        self.enable_actions()
        self.render()

    def switch(self, raw):
        first, last = self._selection()
        if raw:
            first, last = self.model.raw_range(first, last)
        else:
            first, last = map(self.model.visible_index, (first, last))
        self.raw = raw
        self._load(first, last)
        self.input.setFocus()

    def _remember(self, start):
        self.past.append((self.model.source, start if self.raw else self.model.raw_range(start, start)[0]))
        del self.past[:-100]
        self.future.clear()

    def history(self, reverse):
        src, dest = (self.future, self.past) if reverse else (self.past, self.future)
        if src:
            pos = self._selection()[1]
            dest.append((self.model.source, pos if self.raw else self.model.raw_range(pos, pos)[0]))
            source, pos = src.pop()
            self.model = Markup(source)
            if not self.raw:
                pos = self.model.visible_index(pos)
            self._load(pos, pos)

    def _document_text(self):
        # toPlainText converts NBSP to ASCII space, hiding intentional replacements.
        return self.input.document().toRawText().replace("\u2029", "\n")

    def _changing(self, pos, removed, added):
        self.change_start = pos

    def edited(self):
        new = self._document_text()
        if new == self.shown:
            return
        # Qt offsets are UTF-16. Use the actual edit location even for identical
        # adjacent characters with different formatting or newline spellings.
        first = _index(self.shown, self.change_start)
        if self.shown[:first] != new[:first]:
            first = 0
        tail = 0
        while tail < min(len(new), len(self.shown)) - first and new[-tail-1] == self.shown[-tail-1]:
            tail += 1
        last = len(self.shown) - tail
        added = new[first:len(new)-tail]
        self._remember(first)
        if self.raw:
            source = self.model.source[:first] + added + self.model.source[last:]
        else:
            source = self.model.replace(first, last, added)
        self.model = Markup(source)
        if not self.raw and len(self.model.text) != len(new):
            # An edit can complete a previously incomplete tag.
            pos = min(first + len(added), len(self.model.text))
            self._load(pos, pos)
            return
        self.shown = new
        self.render()

    def open_presets(self):
        first, last = self._selection()
        selected = not self.raw and first != last
        menu = QMenu(self)
        menu.setObjectName("memo_presets")
        # 指定しないと、Windows がダークでアプリがライトのときに背景だけ黒くなり、見出しが読めない
        menu.setStyleSheet("QMenu {background: palette(window); border: 1px solid palette(mid);}")
        panel = QWidget()
        grid = QGridLayout(panel)
        grid.setSpacing(5)

        def item(row, col, span, name, fn, color=None):
            btn = QPushButton(name)
            btn.setAutoDefault(False)
            btn.setMinimumHeight(31)
            if color:
                btn.setStyleSheet(f"QPushButton {{border-bottom: 4px solid {color}; font-weight: bold;}}")
            btn.clicked.connect(menu.close)
            btn.clicked.connect(fn)
            grid.addWidget(btn, row, col, 1, span)
            return btn

        grid.addWidget(QLabel(ui_text("Color selection", "選択文字に色を適用") if selected else
                              ui_text("Insert difficulty", "難易度名を挿入")), 0, 0, 1, 40)
        for i, (name, color) in enumerate(COLORS.items()):
            b = item(1, i * 8, 8, name, lambda checked=False, n=name: self.preset(n), color)
            if selected:
                b.setEnabled(self.model.can_format(first, last))
        for col, mode, label, desc in ((0, PPV2, "PPv2.9", "PPv2.9"),
                                       (13, PPV3, "PPv3", "PPv3")):
            lines = self.ratings(mode) if self.ratings else ""
            b = item(2, col, 13, ui_text(f"Insert {label}", f"{label} を挿入"),
                     lambda checked=False, text=lines: self.insert_lines(text))
            b.setEnabled(bool(lines))
            if not self.ratings:
                set_tooltip(b, "Unknown map mode", "この譜面のモードを確認できません")
            elif lines:
                set_tooltip(b, f"Insert ScoreSaber {desc} ranked difficulties and stars",
                            f"ScoreSaber {desc} のランク対象難易度と現在の★を挿入します")
            else:
                set_tooltip(b, f"No cached {desc} ranked stars for this map and mode",
                            f"この譜面・モードの {desc} のランク対象の★がキャッシュにありません")
        reweights = self.reweights()
        b = item(2, 26, 14, ui_text("Reweight history", "リウェイト履歴"), lambda: self.insert_lines(reweights))
        b.setEnabled(bool(reweights))
        if reweights:
            set_tooltip(b, "Insert the ScoreSaber star rating history of this map (PPv2.9 → PPv3)",
                        "この譜面の ScoreSaber の★の履歴（PPv2.9 → PPv3）を挿入します")
        else:
            set_tooltip(b, "No reweight history is cached for this map", "この譜面のリウェイト履歴がキャッシュにありません")
        grid.addWidget(QLabel(ui_text("Symbols", "記号")), 3, 0, 1, 40)
        for i, symbol in enumerate(SYMBOLS):
            item(4 + i // 8, i % 8 * 5, 5, symbol, lambda checked=False, s=symbol: self.preset(s))
        action = QWidgetAction(menu)
        action.setDefaultWidget(panel)
        menu.addAction(action)
        button = self.actions["quick"]
        menu.aboutToHide.connect(menu.deleteLater)
        menu.popup(button.mapToGlobal(button.rect().bottomLeft()))

    def show_pane(self, pane):
        """下の欄を切り替える。開いている欄のボタンをもう一度押すと畳む（None）。"""
        if pane == getattr(self, "pane", "unset"):
            pane = None
        if pane == "emoji" and not self.emojis:
            pane = "preview"
        win = self.window()
        # 開いたままのウィンドウが今の欄に合った高さなら、切り替え後も欄に合わせて縮める
        # （ユーザーが自分で広げた高さはそのまま）
        fitted = win.isVisible() and win.height() <= win.minimumSizeHint().height() + 1
        # 先に隠す。両方が出る一瞬にウィンドウが2つ分の高さへ広がり、戻らなくなるため
        for widget, shown in ((self.preview, pane == "preview"), (self.emoji_panel, pane == "emoji")):
            if not shown:
                widget.setVisible(False)
        self.preview.setVisible(pane == "preview")
        self.emoji_panel.setVisible(pane == "emoji")
        if fitted and win.layout() is not None:
            win.layout().activate()
            win.resize(win.width(), win.minimumSizeHint().height())
        self.toggle.setChecked(pane == "preview")
        self.emoji_tab.setChecked(pane == "emoji")
        self.pane = MemoEditor.last_pane = pane
        self.input.setFocus()

    _EMOJI_COLUMNS = 22
    _EMOJI_CELL = 28

    def _build_emoji_panel(self, height):
        """MapMemo のキーボードと同じ分類の絵文字。上の段で分類を選び、下の段を押すと挿入する。

        分類も絵文字も折り返して全部見せる。高さはプレビュー以上で、一番多い分類が収まる高さにする。
        """
        cols, size = self._EMOJI_COLUMNS, self._EMOJI_CELL
        panel = QWidget()
        panel.setObjectName("memo_emoji_panel")
        grid = QGridLayout(panel)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setVerticalSpacing(4)
        font = QFont()
        font.setFamilies(["Segoe UI Emoji", "Segoe UI Symbol"])
        font.setPointSizeF(12)

        def cell(text):
            b = QPushButton(text)
            b.setAutoDefault(False)
            b.setFocusPolicy(Qt.FocusPolicy.NoFocus)  # 押しても入力欄のカーソルを保つ
            b.setFont(font)
            b.setFixedSize(size, size)
            b.setStyleSheet("QPushButton { padding: 0px; }")  # 余白で絵文字の左右が切れないように
            return b

        def heading(en, ja):
            label = QLabel()
            set_text(label, en, ja)
            return label

        def cells():
            box = QGridLayout()
            box.setContentsMargins(0, 0, 0, 0)
            box.setSpacing(1)
            box.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
            return box

        # 見出しは各段の上に置き、絵文字は左端から並べる
        grid.addWidget(heading("Category", "分類"), 0, 0)
        groups = cells()
        for i, group in enumerate(self.emojis):
            b = cell(group)
            b.setObjectName("memo_emoji_group")
            b.setCheckable(True)
            set_tooltip(b, "Show this category below", "この分類の絵文字を下に表示します")
            b.clicked.connect(lambda checked=False, g=group: self.show_emoji_group(g))
            groups.addWidget(b, i // cols, i % cols)
        group_box = QWidget()
        group_box.setLayout(groups)
        grid.addWidget(group_box, 1, 0)

        line = QFrame()
        line.setFrameShape(QFrame.Shape.HLine)
        grid.addWidget(line, 2, 0, 1, 2)  # 区切り線は右端まで

        grid.addWidget(heading("Click to insert", "押すと挿入"), 3, 0)
        self.emoji_items = QWidget()
        self.emoji_grid = cells()
        self.emoji_items.setLayout(self.emoji_grid)
        grid.addWidget(self.emoji_items, 4, 0)
        grid.setRowStretch(5, 1)
        grid.setColumnStretch(1, 1)  # 右の空き列が伸びて、絵文字は左端に寄る（無いと中央に寄る）
        self._emoji_cell = cell

        def rows(n):
            return ceil(n / cols) * (size + 1)

        most = max((len(v) for v in self.emojis.values()), default=0)
        label_h = QLabel("A").sizeHint().height()
        panel.setFixedHeight(max(height, 2 * label_h + rows(len(self.emojis)) + 2 + rows(most) + 4 * 4))
        if self.emojis:
            self.show_emoji_group(self.emoji_group if self.emoji_group in self.emojis else next(iter(self.emojis)))
        return panel

    def show_emoji_group(self, group):
        self.emoji_group = group
        MemoEditor.last_emoji_group = group
        for b in self.findChildren(QPushButton, "memo_emoji_group"):
            b.setChecked(b.text() == group)
        while self.emoji_grid.count():
            old = self.emoji_grid.takeAt(0).widget()
            old.hide()
            old.deleteLater()
        for i, text in enumerate(self.emojis.get(group, [])):
            b = self._emoji_cell(text)
            b.setObjectName("memo_emoji_item")
            b.clicked.connect(lambda checked=False, t=text: self.preset(t))
            self.emoji_grid.addWidget(b, i // self._EMOJI_COLUMNS, i % self._EMOJI_COLUMNS)

    def preset(self, key):
        first, last = self._selection()
        if key in COLORS and first != last and not self.raw:
            self.decorate("color", COLORS[key])
            return
        self._insert(colored(key) if key in COLORS else key)

    def insert_lines(self, text):
        """前後の文と行を分けて入れる。"""
        self._insert(text, lines=True)

    def _insert(self, text, lines=False):
        first, last = self._selection()
        # Insert after a selection. Never replace selected memo content.
        pos = last if self.raw else self.model.raw_range(last, last)[0]
        source = self.model.source
        if self.raw:
            # A preset must not split the markup under the source cursor.
            token = re.match(r"[^<>\n]*>", source[pos:])
            if token and source.rfind("<", 0, pos) > source.rfind(">", 0, pos):
                pos += token.end()
        for start, end in self.model.literals + self.model.protected:
            left, right = self.model.raw_range(start, end)
            if left < pos < right:
                pos = right
        if lines:
            split = self.model.visible_index(pos)
            if split and self.model.text[split - 1] != "\n":
                text = "\n" + text
            if split < len(self.model.text) and self.model.text[split] != "\n":
                text += "\n"
        self._remember(last)
        self.model = Markup(source[:pos] + text + source[pos:])
        end = pos + len(text)
        cursor = end if self.raw else self.model.visible_index(end)
        self._load(cursor, cursor)
        self.input.setFocus()

    def line_break(self):
        if self.raw:
            self.input.insertPlainText("<br>")
        else:
            first, last = self._selection()
            self._remember(first)
            self.model = Markup(self.model.replace(first, last, "\n", br=True))
            self._load(first + 1, first + 1)
        self.input.setFocus()

    def pick(self, key):
        color = QColorDialog.getColor(QColor("#57ceff" if key == "color" else "#ffb400"), self,
                                     self.actions[key].text())
        if color.isValid():
            self.decorate(key, color.name() + ("60" if key == "mark" else ""))

    def decorate(self, key, value=""):
        first, last = self._selection()
        if first == last or self.raw:
            return
        style = None
        if key:
            opening = f"<{key}={value}>" if value else f"<{key}>"
            style = Style(key, opening, f"</{key}>", value)
        self._remember(first)
        self.model = Markup(self.model.format(first, last, style))
        self._load(first, last)
        self.input.setFocus()

    def render(self):
        spans = []
        pos = 0
        if not self.raw:
            base = self.input.font().pointSizeF()
            if base <= 0:
                base = self.input.font().pixelSize() * 72 / self.logicalDpiY()
            for styles, text in self.model.runs():
                end = pos + _units(text)
                if styles:
                    spans.append((pos, end, _format(styles, base)))
                pos = end
        with QSignalBlocker(self.input):
            self.highlight.spans = spans
            self.highlight.rehighlight()

        doc = self.preview.document()
        doc.clear()
        cursor = QTextCursor(doc)
        for styles, text in self.model.runs(preview=True):
            fmt = _format(styles, doc.defaultFont().pointSizeF())
            # MapMemo 1.40.8 uses condensed Teko for Latin and wider fallback glyphs.
            for i, part in enumerate(re.split(r"([\u3000-\u9fff\uff01-\uff60]+)", text)):
                if not part:
                    continue
                fmt.setFontStretch(109 if i % 2 else 72)
                cursor.insertText(part, fmt)
        doc.setTextWidth(_WIDTH + 16)
        height = doc.size().height() - 16
        lines = 0
        block = doc.begin()
        while block.isValid():
            lines += block.layout().lineCount()
            block = block.next()
        # UIHelper.IsOverMaxLine measures preferred height, not just line feeds.
        single = self.single_height
        self.lines = lines
        estimate = max(lines, ceil(height / single - .01))
        set_text(self.count, f"{lines} lines  ·  ≈ {estimate}/{MAX_LINES} in game",
                 f"表示 {lines} 行  ·  ゲーム内の目安 {estimate}/{MAX_LINES} 行")
        set_text(self.warning,
                 f"About {estimate} lines.\nYou can save, but MapMemo may block further input.",
                 f"約 {estimate} 行です。\n保存できますが、ゲーム内で追加入力できない場合があります。")
        self.warning.setVisible(estimate > MAX_LINES)
