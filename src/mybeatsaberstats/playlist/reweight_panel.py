"""譜面の詳細欄に出す ScoreSaber のリウェイト履歴。

PPv2.9 の★の推移の右端に、現在の PPv3 の★を並べる（ss_reweight_history.lookup_history）。
"""
from PySide6.QtCore import QSize, Qt, QTimer
from PySide6.QtWidgets import QGridLayout, QLabel, QSizePolicy, QToolButton, QWidget

from ..ss_reweight_history import SHORT_NAMES, load_expanded, save_expanded
from ..tooltips import set_text, set_tooltip


class ReweightPanel(QWidget):
    def __init__(self):
        super().__init__()
        self._history = {}
        self._events = {}
        self._labels = []
        self._grid = QGridLayout(self)
        self._grid.setContentsMargins(0, 0, 0, 0)
        self._grid.setHorizontalSpacing(0)
        self._grid.setVerticalSpacing(2)
        self._grid.setColumnStretch(1, 1)
        # 見出しを押すと履歴の行を開閉する。開閉の状態は保存し、次の起動でも使う
        self._title = QToolButton()
        self._title.setCheckable(True)
        self._title.setChecked(load_expanded())
        self._title.setIconSize(QSize(10, 10))
        self._title.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self._title.setArrowType(Qt.ArrowType.DownArrow if self._title.isChecked() else Qt.ArrowType.RightArrow)
        self._title.setStyleSheet(
            "QToolButton { border: none; background: transparent; padding: 0px; font-weight: 600; }")
        self._title.setCursor(Qt.CursorShape.PointingHandCursor)
        # 一覧のキー操作を続けられるよう、フォーカスは取らない
        self._title.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        set_text(self._title, "Reweight history", "リウェイト履歴")
        set_tooltip(self._title, "Show or hide the reweight history", "リウェイト履歴の表示を開閉します")
        self._title.toggled.connect(self._set_expanded)
        self._grid.addWidget(self._title, 0, 0, 1, 2, Qt.AlignmentFlag.AlignLeft)
        self.hide()

    def _set_expanded(self, expanded):
        self._title.setArrowType(Qt.ArrowType.DownArrow if expanded else Qt.ArrowType.RightArrow)
        for label in self._labels:
            label.setVisible(expanded)
        save_expanded(expanded)
        self._fit()

    def set_history(self, history, events=None):
        """{難易度: 表示項目} を表示する。空なら欄ごと隠す。events（日付つきの記録）はツールチップに使う。"""
        events = events or {}
        if history != self._history or events != self._events:
            self._history, self._events = history, events
            for label in self._labels:
                self._grid.removeWidget(label)
                label.hide()
                label.deleteLater()
            self._labels = []
            for row, (name, parts) in enumerate(history.items(), start=1):
                # 折り返しは「→」の前だけにし、矢印と次の★を離さない
                stars = " ".join(("→\u00a0" if i else "") + part for i, part in enumerate(parts))
                tip = "\n".join(f"{day}  ⭐{old:.2f} → ⭐{new:.2f}" for day, old, new in events.get(name, []))
                for column, text in enumerate((SHORT_NAMES[name], stars)):
                    label = QLabel(text)
                    label.setTextFormat(Qt.TextFormat.PlainText)
                    label.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
                    # 列の間もツールチップが出るよう、間隔は難易度名のラベルの余白で取る
                    if column == 0:
                        label.setContentsMargins(0, 0, 12, 0)
                    else:
                        label.setWordWrap(True)
                        # 長い推移で右の欄の最小の幅を広げない（折り返しの高さの設定は残す）
                        policy = label.sizePolicy()
                        policy.setHorizontalPolicy(QSizePolicy.Policy.Ignored)
                        label.setSizePolicy(policy)
                    if tip:
                        set_tooltip(label, tip, tip)
                    self._grid.addWidget(label, row, column)
                    # 表示中の欄に足したラベルは後で表示されるため、ここで表示しないと下の _fit の高さが 0 になる
                    label.setVisible(self._title.isChecked())
                    self._labels.append(label)
        self.setVisible(bool(history))
        self._fit()

    def _fit(self):
        """今の幅で折り返した全行が入る高さに固定する（上下の分割の最小の高さにも反映させる）。

        畳んでいる間は見出しの高さにする。
        """
        if self._history:
            self._grid.activate()
            # 折り返すラベルが無いと totalHeightForWidth は -1 になる
            self.setFixedHeight(self._grid.totalHeightForWidth(max(1, self.width()))
                                if self._title.isChecked() else self._title.sizeHint().height())

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if event.size().width() != event.oldSize().width():
            # この中で高さを変えると行の配置が前の高さのまま残るため、処理が終わってから合わせる
            QTimer.singleShot(0, self, self._fit)
