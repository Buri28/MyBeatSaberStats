"""スナップショット取得の進捗ダイアログ。進捗の文と警告を表示し、高さを文の行数に合わせる。"""
from __future__ import annotations

from typing import Optional

from PySide6.QtCore import Qt
from PySide6.QtGui import QFontMetrics, QResizeEvent, QTextDocument
from PySide6.QtWidgets import QLabel, QProgressDialog, QPushButton, QWidget

from .snapshot_progress_text import progress_text, warnings_header
from .tooltips import ui_text

MIN_WIDTH = 480
#: 警告に使用する行数の上限（見出しを除く）。入らない分は件数だけを見出しに出し、全文はツールチップと完了後の画面に出す
MAX_WARNING_LINES = 3
#: 進捗の文のために常に空けておく行数（1 行と 2 行の文が交互に来ても、高さが変わらないようにする）
MESSAGE_LINES = 2


def _escape_html(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace("\n", "<br>")


def _bold(html: str) -> str:
    return f"<span style='color:#DF8511; font-weight:600;'>{html}</span>"


class SnapshotProgressDialog(QProgressDialog):
    """show_message・add_warning は英語の文（collector などが作る文）を受け取り、表示言語にして出す。"""

    def __init__(self, title: str, parent: Optional[QWidget] = None) -> None:
        super().__init__("", ui_text("Cancel", "キャンセル"), 0, 100, parent)
        self._message = ui_text("Taking snapshot...", "スナップショットを取得中...")
        self._warnings: list[str] = []
        self._cancelling = False
        self.setWindowTitle(title)
        self.setWindowModality(Qt.WindowModality.WindowModal)
        self.setAutoClose(False)
        self.setAutoReset(False)
        self.setMinimumWidth(MIN_WIDTH)
        self._label = QLabel(self)
        self._label.setWordWrap(True)
        self._label.setTextFormat(Qt.TextFormat.RichText)
        self.setLabel(self._label)
        self.canceled.connect(self._on_canceled)

    def _on_canceled(self) -> None:
        # この後に届いた進捗や警告で「キャンセル中...」を上書きしない
        self._cancelling = True

    def show_message(self, message: str) -> None:
        if not self._cancelling:
            self._message = progress_text(message)
            self._render()

    def add_warning(self, message: str) -> bool:
        """警告を足す。空・表示済みの文なら何もせず False を返す。"""
        text = progress_text(message)
        if not text or text in self._warnings:
            return False
        self._warnings.append(text)
        if not self._cancelling:
            self._render()
        return True

    def show_cancelling(self) -> None:
        """取得が止まるまでの間の表示にする。"""
        self._cancelling = True
        # QProgressDialog は Cancel を押すと自分を隠すので、止まるまでの間は再度表示する（隠れている間は大きさが決まらない）
        self.show()
        self._message = ui_text(
            "Cancelling... (waiting for the current request to finish)",
            "キャンセル中...（現在の通信の完了を待機しています）",
        )
        self._render()
        button = self.findChild(QPushButton)
        if button is not None:
            button.setEnabled(False)

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        if event.size().width() != event.oldSize().width():
            self._render()  # 幅が変わると折り返しの行数も変わる

    def _line_count(self, html: str) -> int:
        doc = QTextDocument()
        doc.setDocumentMargin(0)
        doc.setDefaultFont(self._label.font())
        doc.setHtml(html)
        doc.setTextWidth(self._label.width())
        doc.size()  # 行の割り付けを済ませる
        block, lines = doc.begin(), 0
        while block.isValid():
            lines += block.layout().lineCount()
            block = block.next()
        return lines

    def _warning_html(self) -> str:
        def _fits(texts: list[str]) -> bool:
            return self._line_count(_bold("<br>".join(map(_escape_html, texts)))) <= MAX_WARNING_LINES

        shown = self._warnings[-1:]
        if not _fits(shown):
            # 1 件だけでも長すぎるときは、入るところまで出す
            low, high = 0, len(shown[0])
            while low < high:
                middle = (low + high + 1) // 2
                if _fits([shown[0][:middle] + "…"]):
                    low = middle
                else:
                    high = middle - 1
            shown = [shown[0][:low] + "…"]
        else:
            while len(shown) < len(self._warnings) and _fits(self._warnings[-len(shown) - 1:]):
                shown = self._warnings[-len(shown) - 1:]
        header = warnings_header()
        if len(shown) < len(self._warnings):
            header = ui_text(
                f"Warnings (latest {len(shown)} of {len(self._warnings)}):",
                f"警告（{len(self._warnings)} 件のうち最新の {len(shown)} 件）:",
            )
        return _bold("<br>".join(map(_escape_html, [header, *shown])))

    def _render(self) -> None:
        if self._label.width() <= 0:
            return
        html = _escape_html(self._message)
        message_lines = self._line_count(html)
        self._label.setToolTip("\n".join(self._warnings))
        if self._warnings and not self._cancelling:
            html += "<br><br>" + self._warning_html()
        self._label.setText(html)
        spare = max(0, MESSAGE_LINES - message_lines) * QFontMetrics(self._label.font()).lineSpacing()
        needed = self._label.heightForWidth(self._label.width()) + spare
        screen = self.screen()
        limit = int(screen.availableGeometry().height() * 0.9) if screen is not None else needed * 10
        # QProgressDialog は、バーとボタンの分を除いた残りの高さをラベルに割り当てる。
        # 低いときは間隔も縮めるため、一度では合わないことがある
        for _ in range(3):
            height = min(self.height() + needed - self._label.height(), limit)
            if height == self.height():
                break
            self.resize(self.width(), height)
