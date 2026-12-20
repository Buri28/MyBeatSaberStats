"""譜面の詳細欄に出す ScoreSaber のリウェイトの推移。記録がある譜面だけに表示する。

記録は PPv2.9 の★だけなので、PPv3 を選択していても PPv2.9 と明記する。
"""
from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QGridLayout, QLabel, QSizePolicy, QWidget

from ..ss_reweight_history import star_chain
from ..tooltips import set_text, set_tooltip


class ReweightPanel(QWidget):
    def __init__(self):
        super().__init__()
        self._events = {}
        self._labels = []
        self._grid = QGridLayout(self)
        self._grid.setContentsMargins(0, 0, 0, 0)
        self._grid.setHorizontalSpacing(0)
        self._grid.setVerticalSpacing(2)
        self._grid.setColumnStretch(1, 1)
        self._title = QLabel()
        self._title.setStyleSheet("font-weight: 600;")
        self._grid.addWidget(self._title, 0, 0, 1, 2)
        self.hide()

    def set_events(self, events):
        """{難易度: [[日付, 旧★, 新★], …]} を表示する。空なら欄ごと隠す。"""
        if events != self._events:
            self._events = events
            for label in self._labels:
                self._grid.removeWidget(label)
                label.hide()
                label.deleteLater()
            self._labels = []
            for row, (name, changes) in enumerate(events.items(), start=1):
                # 折り返しは「→」の前だけにし、矢印と次の★を離さない
                stars = " ".join(("→\u00a0" if i else "") + f"⭐{star}" for i, star in enumerate(star_chain(changes)))
                tip = "\n".join(f"{day}  ⭐{old:.2f} → ⭐{new:.2f}" for day, old, new in changes)
                for column, text in enumerate((name, stars)):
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
                    set_tooltip(label, tip, tip)
                    self._grid.addWidget(label, row, column)
                    self._labels.append(label)
            if events:
                last = max(change[0] for changes in events.values() for change in changes)
                set_text(self._title, f"PPv2.9 reweights (last {last})", f"PPv2.9 のリウェイト（最終 {last}）")
        self.setVisible(bool(events))
        self._fit()

    def _fit(self):
        """今の幅で折り返した全行が入る高さに固定する（上下の分割の最小の高さにも反映させる）。"""
        if self._events:
            self._grid.activate()
            self.setFixedHeight(self._grid.totalHeightForWidth(max(1, self.width())))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if event.size().width() != event.oldSize().width():
            # この中で高さを変えると行の配置が前の高さのまま残るため、処理が終わってから合わせる
            QTimer.singleShot(0, self, self._fit)
