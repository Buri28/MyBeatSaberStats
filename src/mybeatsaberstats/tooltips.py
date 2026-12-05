"""Apply the saved UI language to live tooltips and button labels."""

from weakref import WeakMethod, WeakValueDictionary

from PySide6.QtWidgets import QDialogButtonBox, QGroupBox, QLabel, QToolTip, QTableWidgetItem, QWidget
from shiboken6 import isValid

from .settings_store import normalize_tooltip_language

_language = "en"
_targets: WeakValueDictionary[int, QWidget | QTableWidgetItem] = WeakValueDictionary()
_text_targets: WeakValueDictionary[int, QWidget] = WeakValueDictionary()
_placeholder_targets: WeakValueDictionary[int, QWidget] = WeakValueDictionary()
_listeners: list[WeakMethod] = []


def add_language_listener(method) -> None:
    """言語を切り替えたときに呼ぶメソッドを登録する（持ち主が消えたら自動で外れる）。"""
    _listeners.append(WeakMethod(method))


def ui_text(english: str, japanese: str) -> str:
    """Return the text for the language currently applied to the UI."""
    return japanese if _language == "ja" else english


# 画面の間で同じ言葉を同じ表記にするための共通の訳（英語, 日本語）。
# 一般的な UI の言葉だけを訳す。サービス名・ゲームやコミュニティの用語（BeatLeader、PP、Mapper など）は訳さない。
TERMS: dict[str, tuple[str, str]] = {
    "player": ("Player", "プレイヤー"),
    "snapshot": ("Snapshot", "スナップショット"),
    "maps": ("Maps", "マップ"),
    "playlist": ("Playlist", "プレイリスト"),
    "campaigns": ("Campaigns", "キャンペーン"),
    "milestones": ("Milestones", "マイルストーン"),
    "compare": ("Compare", "比較"),
    "graph": ("Graph", "グラフ"),
    "settings": ("Settings", "設定"),
    "latest": ("Latest", "最新"),
}


def term(key: str, prefix: str = "", suffix: str = "") -> tuple[str, str]:
    """共通の訳に前後の文字（絵文字・「:」・「 A」など）を付けた (英語, 日本語) を返す。"""
    english, japanese = TERMS[key]
    return f"{prefix}{english}{suffix}", f"{prefix}{japanese}{suffix}"


def _show_text(target: QWidget, text: str) -> None:
    # ウィンドウはタイトルバー、QGroupBox は枠の見出し（title）、それ以外（ボタン・ラベル・チェックボックス）は本文
    if getattr(target, "_ui_text_is_title", False):
        target.setWindowTitle(text)
    elif isinstance(target, QGroupBox):
        target.setTitle(text)
    else:
        target.setText(text)


def set_text(target: QWidget, english: str, japanese: str) -> None:
    """Set a button/label text and keep both texts so it follows later language changes."""
    target._ui_texts = (english, japanese)
    _text_targets[id(target)] = target
    _show_text(target, ui_text(english, japanese))


def set_window_title(target: QWidget, english: str, japanese: str) -> None:
    """ウィンドウ・ダイアログのタイトルも言語の切り替えに合わせる。"""
    target._ui_text_is_title = True
    set_text(target, english, japanese)


def set_placeholder(target: QWidget, english: str, japanese: str) -> None:
    """入力欄の薄い案内文（プレースホルダー）も言語の切り替えに合わせる。"""
    target._placeholder_texts = (english, japanese)
    _placeholder_targets[id(target)] = target
    target.setPlaceholderText(ui_text(english, japanese))


def make_label(english: str, japanese: str, parent: QWidget | None = None) -> QLabel:
    """言語の設定に合わせて切り替わるラベルを作る。"""
    label = QLabel(parent)
    set_text(label, english, japanese)
    return label


_STANDARD_BUTTON_TEXTS = (
    (QDialogButtonBox.StandardButton.Ok, "OK", "OK"),
    (QDialogButtonBox.StandardButton.Cancel, "Cancel", "キャンセル"),
    (QDialogButtonBox.StandardButton.Save, "Save", "保存"),
    (QDialogButtonBox.StandardButton.Close, "Close", "閉じる"),
)


def localize_button_box(box: QDialogButtonBox) -> None:
    """Qt の標準ボタン（OK / Cancel など）の表示名も言語の設定に合わせる。"""
    for standard, english, japanese in _STANDARD_BUTTON_TEXTS:
        button = box.button(standard)
        if button is not None:
            set_text(button, english, japanese)


def set_tooltip(target: QWidget | QTableWidgetItem, english: str, japanese: str) -> None:
    """Keep both texts so existing targets can update without rebuilding their UI."""
    target._tooltip_texts = (english, japanese)
    _targets[id(target)] = target
    target.setToolTip(japanese if _language == "ja" else english)


def apply_tooltip_language(language: str) -> None:
    global _language
    language = normalize_tooltip_language(language)
    if language == _language:
        return
    _language = language
    QToolTip.hideText()
    for target in list(_targets.values()):
        if isValid(target):
            english, japanese = target._tooltip_texts
            target.setToolTip(japanese if _language == "ja" else english)
    for target in list(_text_targets.values()):
        if isValid(target):
            _show_text(target, ui_text(*target._ui_texts))
    for target in list(_placeholder_targets.values()):
        if isValid(target):
            target.setPlaceholderText(ui_text(*target._placeholder_texts))
    for ref in list(_listeners):
        method = ref()
        owner = getattr(method, "__self__", None)
        if method is None or (isinstance(owner, QWidget) and not isValid(owner)):
            _listeners.remove(ref)
            continue
        method()


# 複数の画面から開く・名前を出すウィンドウのタイトル（英語, 日本語）
COMPARE_TITLE = ("Snapshot Compare", "スナップショットの比較")
GRAPH_TITLE = ("Snapshot Graph", "スナップショットのグラフ")
PLAYLIST_WINDOW_TITLE = (
    f"{TERMS['playlist'][0]} / {TERMS['maps'][0]}",
    f"{TERMS['playlist'][1]} / {TERMS['maps'][1]}",
)
