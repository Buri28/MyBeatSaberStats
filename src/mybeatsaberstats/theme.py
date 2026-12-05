"""アプリ全体のテーマ（ダーク / ライト / クリスタル（ライト） / クリスタル（ダーク））管理モジュール。

クリスタル（ライト）（保存値 "crystal"）はライトを土台にした明るいテーマ。is_dark() は False を返し、
各画面のライト用の配色（文字色・ランクの色・差分の背景・アイコンなど）をそのまま使う。土台の色・枠・
ボタンだけを白に近い淡い水色の地と、青緑から淡い紫の光の色に置き換える。

クリスタル（ダーク）（保存値 "crystal_dark"）はダークを土台にしたテーマ。is_dark() は True を返し、
各画面のダーク用の配色をそのまま使う。土台の色・枠・ボタンだけを深い藍の地と、水晶の青緑の光に置き換える。

is_crystal() はどちらのクリスタルでも True。ライト・ダークで色を分けるときは is_dark() で分ける。

既定（保存値 "default"、または設定が無い初回起動）は、Windows がダークならクリスタル（ダーク）、
ライトならクリスタル（ライト）で表示する。明示して選んだダーク・ライト・クリスタルはその値を保つ。

使い方:
    from .theme import apply_dark, apply_light, is_dark, table_stylesheet, init_theme

    # 起動時に保存済み設定 or Windows システム設定でテーマを初期化
    init_theme(QApplication.instance())

    # テーブルの QSS を取得
    self.table.setStyleSheet(table_stylesheet())
"""

from __future__ import annotations

import json

from PySide6.QtGui import QColor, QPalette
from PySide6.QtWidgets import QApplication

from .snapshot import BASE_DIR
from .fileio import atomic_write_text

# 設定ファイルパス（cache/settings.json に dark_mode キーで保存）
_PREF_PATH = BASE_DIR / "cache" / "settings.json"

# ------------------------------------------------------------------ #
#  内部状態
# ------------------------------------------------------------------ #
_dark_mode: bool = False           # 実際の表示状態 (True=ダーク。クリスタルは False)
_crystal_mode: bool = False        # クリスタル（ライト・ダークのどちらか）表示中か
# 設定モード: "default"（Windows に合わせたクリスタル） | "dark" | "light" | "crystal"（クリスタル（ライト）） | "crystal_dark"（クリスタル（ダーク））
# "crystal" は 2 種類に分ける前からの保存値なので、そのままクリスタル（ライト）として読む。
_theme_mode: str = "default"

THEME_ORDER = ("light", "dark", "crystal", "crystal_dark")
THEME_MODES = ("default", *THEME_ORDER)


def detect_system_dark() -> bool | None:
    """Windows のテーマ設定を返す。設定が取得できない場合は None。"""
    try:
        import winreg  # Windows のみ利用可能
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize",
        ) as key:
            value, _ = winreg.QueryValueEx(key, "AppsUseLightTheme")
            return value == 0 if value in (0, 1) else None
    except Exception:
        return None


def _load_pref() -> str | None:
    """保存済みのテーマモードを返す（THEME_MODES のどれか）。未保存の場合は None。"""
    try:
        if _PREF_PATH.exists():
            data = json.loads(_PREF_PATH.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                # 新フォーマット
                if "theme_mode" in data:
                    v = data["theme_mode"]
                    if v in THEME_MODES:
                        return v
                # 旧フォーマット (bool) との互換性
                if "dark_mode" in data:
                    return "dark" if data["dark_mode"] else "light"
    except Exception:
        pass
    return None


def _save_pref(mode: str) -> None:
    """テーマモードを JSON ファイルに保存する。"""
    try:
        _PREF_PATH.parent.mkdir(parents=True, exist_ok=True)
        existing: dict = {}
        if _PREF_PATH.exists():
            try:
                existing = json.loads(_PREF_PATH.read_text(encoding="utf-8"))
            except Exception:
                pass
        existing["theme_mode"] = mode
        existing.pop("dark_mode", None)  # 旧フォーマットキーを削除
        atomic_write_text(_PREF_PATH, 
            json.dumps(existing, ensure_ascii=False, indent=2), encoding="utf-8"
        )
    except Exception:
        pass


def is_dark() -> bool:
    """現在ダークモードが有効かどうかを返す。"""
    return _dark_mode


def is_crystal() -> bool:
    """現在クリスタルテーマ（ライト・ダークのどちらか）が有効かどうかを返す。"""
    return _crystal_mode


def is_crystal_dark() -> bool:
    """現在クリスタル（ダーク）が有効かどうかを返す。"""
    return _crystal_mode and _dark_mode


def default_theme_mode() -> str | None:
    """Windows の設定に対応する既定テーマを返す。"""
    system_dark = detect_system_dark()
    if system_dark is None:
        return None
    return "crystal_dark" if system_dark else "crystal"


def displayed_theme_mode() -> str:
    """現在表示している4種類のテーマのいずれかを返す。"""
    if _theme_mode == "default":
        return "crystal_dark" if _dark_mode else "crystal"
    return _theme_mode


def next_theme_mode() -> str:
    """テーマボタンを押したときの切り替え先を返す。"""
    index = THEME_ORDER.index(displayed_theme_mode())
    return THEME_ORDER[(index + 1) % len(THEME_ORDER)]


def current_theme_mode() -> str:
    """現在のテーマモードを返す（THEME_MODES のどれか）。"""
    return _theme_mode


def _pick(dark, light, crystal, crystal_dark=None):
    """現在のテーマに合う値を返す（クリスタル → ダーク → ライトの順に判定）。

    crystal はクリスタル（ライト）、crystal_dark はクリスタル（ダーク）の値。
    crystal_dark を省くと、クリスタル（ダーク）ではダークの値を使う。
    """
    if _crystal_mode:
        if _dark_mode:
            return dark if crystal_dark is None else crystal_dark
        return crystal
    return dark if _dark_mode else light


def button_label() -> str:
    """選択中のテーマを表す既存の絵文字を返す。"""
    mode = displayed_theme_mode()
    if mode == "crystal":
        return "💎"
    if mode == "crystal_dark":
        return ""  # カスタム画像は PlayerWindow で設定する。
    if detect_system_dark():
        return "⭐" if mode == "dark" else "🌅"
    return "🌙" if mode == "dark" else "☀️"


# ------------------------------------------------------------------ #
#  テーブル QSS
# ------------------------------------------------------------------ #
_TABLE_STYLE_LIGHT = (
    "QTableWidget { background-color: #ffffff; alternate-background-color: #f6f7fb; }"
    "QTableWidget::item { padding-top: 0px; padding-bottom: 0px; }"
)

_TABLE_STYLE_DARK = (
    "QTableWidget { background-color: #121212; alternate-background-color: #191919; "
    "color: #d4d4d4; gridline-color: #434343; }"
    "QTableWidget::item { padding-top: 0px; padding-bottom: 0px; }"
)


_TABLE_STYLE_CRYSTAL = (
    "QTableWidget { background-color: #fbfeff; alternate-background-color: #eef7fc; "
    "color: #13294f; gridline-color: #c6deee; "
    "selection-background-color: #c9ecf4; selection-color: #0b1f45; }"
    "QTableWidget::item { padding-top: 0px; padding-bottom: 0px; }"
)


# クリスタル（ダーク）の表は深い藍の地に、青緑の罫線
_TABLE_STYLE_CRYSTAL_DARK = (
    "QTableWidget { background-color: #08142a; alternate-background-color: #0d1d38; "
    "color: #dcf4ff; gridline-color: #1f4670; "
    "selection-background-color: #1c5c8c; selection-color: #ffffff; }"
    "QTableWidget::item { padding-top: 0px; padding-bottom: 0px; }"
)


def table_stylesheet() -> str:
    """現在のテーマに合ったテーブル用スタイルシートを返す。"""
    return _pick(_TABLE_STYLE_DARK, _TABLE_STYLE_LIGHT, _TABLE_STYLE_CRYSTAL, _TABLE_STYLE_CRYSTAL_DARK)


_TOGGLE_ON_DARK = (
    "QPushButton { background-color: #2a2a2a; color: #888888; "
    "border: 1px solid #555555; border-radius: 3px; padding: 2px 8px; } "
    "QPushButton:checked { background-color: #1e6423; color: #ffffff; "
    "border: 1px solid #4caf50; font-weight: bold; } "
    "QPushButton:hover:!checked { background-color: #3a3a3a; } "
    "QPushButton:hover:checked { background-color: #2a8530; }"
)
_TOGGLE_ON_LIGHT = (
    "QPushButton { background-color: #cccccc; color: #888888; "
    "border: 1px solid #aaaaaa; border-radius: 3px; padding: 2px 8px; } "
    "QPushButton:checked { background-color: #2e7d32; color: #ffffff; "
    "border: 1px solid #43a047; font-weight: bold; } "
    "QPushButton:hover:!checked { background-color: #bbbbbb; } "
    "QPushButton:hover:checked { background-color: #388e3c; }"
)

# 排他選択（ラジオボタン的）のトグルボタン—青系で緿のトグルと区別する
_RADIO_TOGGLE_DARK = (
    "QPushButton { background-color: #2a2a2a; color: #888888; "
    "border: 1px solid #555555; border-radius: 3px; padding: 2px 8px; } "
    "QPushButton:checked { background-color: #1a4a7a; color: #ffffff; "
    "border: 1px solid #4a9edd; font-weight: bold; } "
    "QPushButton:hover:!checked { background-color: #3a3a3a; } "
    "QPushButton:hover:checked { background-color: #1e5c9a; }"
)
_RADIO_TOGGLE_LIGHT = (
    "QPushButton { background-color: #cccccc; color: #888888; "
    "border: 1px solid #aaaaaa; border-radius: 3px; padding: 2px 8px; } "
    "QPushButton:checked { background-color: #1565c0; color: #ffffff; "
    "border: 1px solid #42a5f5; font-weight: bold; } "
    "QPushButton:hover:!checked { background-color: #bbbbbb; } "
    "QPushButton:hover:checked { background-color: #1976d2; }"
)


# OFF は淡い水色の面、ON は青緑（トグル）・青から淡い紫（排他選択）の面にする。白い文字が乗る中ほど以下は
# 白との比が 4.5 を超える濃さにし、上端だけ明るくして水晶の光にする
_TOGGLE_ON_CRYSTAL = (
    "QPushButton { background-color: #e6f1f8; color: #7088a2; "
    "border: 1px solid #b6d3e6; border-radius: 3px; padding: 2px 8px; } "
    "QPushButton:checked { background-color: qlineargradient(x1:0, y1:0, x2:0, y2:1, "
    "stop:0 #4cc4aa, stop:0.3 #1a8270, stop:1 #14705f); color: #ffffff; "
    "border: 1px solid #14705f; font-weight: bold; } "
    "QPushButton:hover:!checked { background-color: #f4faff; border-color: #8fcfe4; } "
    "QPushButton:hover:checked { background-color: #178070; }"
)
_RADIO_TOGGLE_CRYSTAL = (
    "QPushButton { background-color: #e6f1f8; color: #7088a2; "
    "border: 1px solid #b6d3e6; border-radius: 3px; padding: 2px 8px; } "
    "QPushButton:checked { background-color: qlineargradient(x1:0, y1:0, x2:0, y2:1, "
    "stop:0 #7fa6ec, stop:0.3 #3f68c8, stop:1 #4a4cb4); color: #ffffff; "
    "border: 1px solid #5a68c8; font-weight: bold; } "
    "QPushButton:hover:!checked { background-color: #f4faff; border-color: #8fcfe4; } "
    "QPushButton:hover:checked { background-color: #3f63c6; }"
)


# クリスタル（ダーク）: OFF は暗い藍の面、ON は上側を明るくした青緑（トグル）・青（排他選択）の面に光の枠
_TOGGLE_ON_CRYSTAL_DARK = (
    "QPushButton { background-color: #0f2140; color: #7d97b8; "
    "border: 1px solid #2a4f7a; border-radius: 3px; padding: 2px 8px; } "
    "QPushButton:checked { background-color: qlineargradient(x1:0, y1:0, x2:0, y2:1, "
    "stop:0 #2fae8f, stop:1 #146a5a); color: #ffffff; "
    "border: 1px solid #7ff5d6; font-weight: bold; } "
    "QPushButton:hover:!checked { background-color: #18325a; } "
    "QPushButton:hover:checked { background-color: #23947a; }"
)
_RADIO_TOGGLE_CRYSTAL_DARK = (
    "QPushButton { background-color: #0f2140; color: #7d97b8; "
    "border: 1px solid #2a4f7a; border-radius: 3px; padding: 2px 8px; } "
    "QPushButton:checked { background-color: qlineargradient(x1:0, y1:0, x2:0, y2:1, "
    "stop:0 #3a8fd0, stop:1 #1a4f8a); color: #ffffff; "
    "border: 1px solid #8fe6ff; font-weight: bold; } "
    "QPushButton:hover:!checked { background-color: #18325a; } "
    "QPushButton:hover:checked { background-color: #2a72b0; }"
)


def toggle_button_stylesheet() -> str:
    """ON/OFF がわかりやすいトグルボタン用スタイルシートを返す。"""
    return _pick(_TOGGLE_ON_DARK, _TOGGLE_ON_LIGHT, _TOGGLE_ON_CRYSTAL, _TOGGLE_ON_CRYSTAL_DARK)


def radio_toggle_stylesheet() -> str:
    """排他的選択（ラジオボタン的）なトグルボタン用スタイルシートを返す。青系で通常トグルと区別する。"""
    return _pick(_RADIO_TOGGLE_DARK, _RADIO_TOGGLE_LIGHT, _RADIO_TOGGLE_CRYSTAL, _RADIO_TOGGLE_CRYSTAL_DARK)


_ACTION_BUTTON_DARK = (
    "QPushButton { background-color: #1a4a7a; color: #ffffff; "
    "border: 1px solid #4a9edd; border-radius: 3px; padding: 2px 8px; font-weight: bold; } "
    "QPushButton:hover { background-color: #1e5c9a; }"
)
_ACTION_BUTTON_LIGHT = (
    "QPushButton { background-color: #1565c0; color: #ffffff; "
    "border: 1px solid #42a5f5; border-radius: 3px; padding: 2px 8px; font-weight: bold; } "
    "QPushButton:hover { background-color: #1976d2; }"
)


def action_button_stylesheet() -> str:
    """常時アクティブ（ON 色）に見えるアクションボタン用スタイルシートを返す。"""
    return _pick(_ACTION_BUTTON_DARK, _ACTION_BUTTON_LIGHT, _ACTION_BUTTON_CRYSTAL, _ACTION_BUTTON_CRYSTAL_DARK)


_ACTION_BUTTON_CRYSTAL = (
    "QPushButton { background-color: qlineargradient(x1:0, y1:0, x2:0, y2:1, "
    "stop:0 #6fbce8, stop:0.3 #2a74b8, stop:1 #2a5ca8); color: #ffffff; "
    "border: 1px solid #2f78b8; border-radius: 3px; padding: 2px 8px; font-weight: bold; } "
    "QPushButton:hover { background-color: #2a6cb4; border-color: #8a78d8; }"
)
_ACTION_BUTTON_CRYSTAL_DARK = (
    "QPushButton { background-color: qlineargradient(x1:0, y1:0, x2:0, y2:1, "
    "stop:0 #3a8fd0, stop:1 #1a4f8a); color: #ffffff; "
    "border: 1px solid #8fe6ff; border-radius: 3px; padding: 2px 8px; font-weight: bold; } "
    "QPushButton:hover { background-color: #2a72b0; }"
)


_ACTION_BUTTON_RED_DARK = (
    "QPushButton { background-color: #7a1a1a; color: #ffffff; "
    "border: 1px solid #dd4a4a; border-radius: 3px; padding: 2px 8px; font-weight: bold; } "
    "QPushButton:hover { background-color: #9a1e1e; }"
)
_ACTION_BUTTON_RED_LIGHT = (
    "QPushButton { background-color: #c62828; color: #ffffff; "
    "border: 1px solid #ef9a9a; border-radius: 3px; padding: 2px 8px; font-weight: bold; } "
    "QPushButton:hover { background-color: #d32f2f; }"
)


def action_button_red_stylesheet() -> str:
    """赤系のアクションボタン用スタイルシートを返す。"""
    return _ACTION_BUTTON_RED_DARK if _dark_mode else _ACTION_BUTTON_RED_LIGHT


_ACTION_BUTTON_GREEN_DARK = (
    "QPushButton { background-color: #1a5c2a; color: #ffffff; "
    "border: 1px solid #4aaa5a; border-radius: 3px; padding: 2px 8px; font-weight: bold; } "
    "QPushButton:hover { background-color: #1e7a34; }"
)
_ACTION_BUTTON_GREEN_LIGHT = (
    "QPushButton { background-color: #2e7d32; color: #ffffff; "
    "border: 1px solid #81c784; border-radius: 3px; padding: 2px 8px; font-weight: bold; } "
    "QPushButton:hover { background-color: #388e3c; }"
)


def action_button_green_stylesheet() -> str:
    """緑系のアクションボタン用スタイルシートを返す。"""
    return _ACTION_BUTTON_GREEN_DARK if _dark_mode else _ACTION_BUTTON_GREEN_LIGHT


# ------------------------------------------------------------------ #
#  テーマ別カラーヘルパー
# ------------------------------------------------------------------ #
def label_cell_color() -> QColor:
    """Metric / ★ などラベル列のセル背景色。"""
    return _pick(QColor("#2d2d2d"), QColor(248, 248, 248), QColor("#e4f2fa"), QColor("#132a4c"))


def label_cell_text_color() -> QColor:
    """ラベル列のテキスト色。"""
    return _pick(QColor("#e0e0e0"), QColor("#111111"), QColor("#13294f"), QColor("#bfefff"))


def diff_positive_bg() -> QColor:
    """diff がプラス（改善）のセル背景色。"""
    return QColor("#3a7a3a") if _dark_mode else QColor(180, 255, 180)


def diff_negative_bg() -> QColor:
    """diff がマイナス（悪化）のセル背景色。"""
    return QColor("#7a3a3a") if _dark_mode else QColor(255, 200, 200)


def diff_neutral_bg() -> QColor:
    """diff がゼロ（変化なし）のセル背景色。"""
    return _pick(QColor("#2a2a2a"), QColor(230, 230, 230), QColor("#e3edf5"), QColor("#122848"))


def diff_text_color() -> QColor:
    """diff セルのテキスト色。ダーク時は明るめ、ライト時は暗め。"""
    return QColor("#e0e0e0") if _dark_mode else QColor("#111111")


# ------------------------------------------------------------------ #
#  パレット生成
# ------------------------------------------------------------------ #
def _dark_palette() -> QPalette:
    p = QPalette()

    base        = QColor("#121212")
    alt_base    = QColor("#191919")
    window      = QColor("#252526")
    window_text = QColor("#d4d4d4")
    button      = QColor("#3c3c3c")
    button_text = QColor("#d4d4d4")
    highlight   = QColor("#264f78")
    hi_text     = QColor("#ffffff")
    text        = QColor("#d4d4d4")
    disabled    = QColor("#6b6b6b")
    mid         = QColor("#3c3c3c")
    tooltip_bg  = QColor("#252526")
    tooltip_fg  = QColor("#d4d4d4")
    link        = QColor("#4ec9b0")

    p.setColor(QPalette.ColorRole.Window,          window)
    p.setColor(QPalette.ColorRole.WindowText,      window_text)
    p.setColor(QPalette.ColorRole.Base,            base)
    p.setColor(QPalette.ColorRole.AlternateBase,   alt_base)
    p.setColor(QPalette.ColorRole.ToolTipBase,     tooltip_bg)
    p.setColor(QPalette.ColorRole.ToolTipText,     tooltip_fg)
    p.setColor(QPalette.ColorRole.Text,            text)
    p.setColor(QPalette.ColorRole.Button,          button)
    p.setColor(QPalette.ColorRole.ButtonText,      button_text)
    p.setColor(QPalette.ColorRole.BrightText,      QColor("#ffffff"))
    p.setColor(QPalette.ColorRole.Highlight,       highlight)
    p.setColor(QPalette.ColorRole.HighlightedText, hi_text)
    p.setColor(QPalette.ColorRole.Link,            link)
    p.setColor(QPalette.ColorRole.Mid,             mid)

    p.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.Text,       disabled)
    p.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.ButtonText, disabled)
    p.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.WindowText, disabled)

    return p


_DARK_GLOBAL_QSS = """
QDialog {
    background-color: #141414;
}
QToolTip {
    color: #d4d4d4;
    background-color: #252526;
    border: 1px solid #3c3c3c;
}
QHeaderView::section {
    background-color: #333333;
    color: #e0e0e0;
    border: none;
    border-right: 1px solid #434343;
    border-bottom: 1px solid #434343;
}
QHeaderView::section:vertical {
    background-color: #2d2d2d;
    color: #e0e0e0;
    border: none;
    border-right: 1px solid #434343;
    border-bottom: 1px solid #434343;
    padding-right: 4px;
}
QScrollBar:horizontal, QScrollBar:vertical {
    background: #181818;
    border: 1px solid #303030;
}
QScrollBar::handle:horizontal, QScrollBar::handle:vertical {
    background: #6f6f6f;
    border: 1px solid #a8a8a8;
    border-radius: 4px;
    min-height: 28px;
    min-width: 28px;
}
QScrollBar::handle:horizontal:hover, QScrollBar::handle:vertical:hover {
    background: #858585;
    border-color: #c0c0c0;
}
QScrollBar::handle:horizontal:pressed, QScrollBar::handle:vertical:pressed {
    background: #9a9a9a;
    border-color: #d0d0d0;
}
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal,
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {
    background: transparent;
    border: none;
    width: 0px;
    height: 0px;
}
QPushButton {
    background-color: #3a3a3a;
    color: #e0e0e0;
    border: 1px solid #5a5a5a;
    border-radius: 3px;
    padding: 2px 8px;
}
QPushButton:hover {
    background-color: #4a4a4a;
    border-color: #777777;
}
QPushButton:pressed {
    background-color: #2a2a2a;
}
QPushButton:checked {
    background-color: #264f78;
    color: #ffffff;
    border-color: #4a90d9;
}
QPushButton:disabled {
    background-color: #2a2a2a;
    color: #6b6b6b;
    border-color: #3c3c3c;
}
QComboBox {
    background-color: #3c3c3c;
    color: #d4d4d4;
    border: 1px solid #555555;
}
QComboBox QAbstractItemView {
    background-color: #252526;
    color: #d4d4d4;
    selection-background-color: #264f78;
}
QLineEdit, QDateTimeEdit {
    background-color: #3c3c3c;
    color: #d4d4d4;
    border: 1px solid #555555;
}
QGroupBox {
    color: #d4d4d4;
    border: 1px solid #555555;
}
QCheckBox {
    color: #CCAA99;
}
QProgressDialog QLabel {
    color: #d4d4d4;
}
"""


# ------------------------------------------------------------------ #
#  クリスタル（白に近い淡い水色の地に、半透明の水晶の面と青緑〜淡い紫の光の枠）
# ------------------------------------------------------------------ #
def _crystal_palette() -> QPalette:
    p = QPalette()

    base        = QColor("#fbfeff")
    alt_base    = QColor("#eef7fc")
    window      = QColor("#eaf5fb")
    text        = QColor("#13294f")
    button      = QColor("#dcf0f9")
    highlight   = QColor("#c9ecf4")
    hi_text     = QColor("#0b1f45")
    disabled    = QColor("#8ea3ba")
    mid         = QColor("#8fb6d2")
    link        = QColor("#1f6fb0")

    p.setColor(QPalette.ColorRole.Window,          window)
    p.setColor(QPalette.ColorRole.WindowText,      text)
    p.setColor(QPalette.ColorRole.Base,            base)
    p.setColor(QPalette.ColorRole.AlternateBase,   alt_base)
    p.setColor(QPalette.ColorRole.ToolTipBase,     QColor("#f7fcff"))
    p.setColor(QPalette.ColorRole.ToolTipText,     text)
    p.setColor(QPalette.ColorRole.Text,            text)
    p.setColor(QPalette.ColorRole.Button,          button)
    p.setColor(QPalette.ColorRole.ButtonText,      text)
    p.setColor(QPalette.ColorRole.BrightText,      QColor("#c62828"))
    p.setColor(QPalette.ColorRole.Highlight,       highlight)
    p.setColor(QPalette.ColorRole.HighlightedText, hi_text)
    p.setColor(QPalette.ColorRole.Link,            link)
    p.setColor(QPalette.ColorRole.Mid,             mid)

    p.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.Text,       disabled)
    p.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.ButtonText, disabled)
    p.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.WindowText, disabled)

    return p


# ウィンドウの地は上から下へ、白から淡い水色へのグラデーション。ボタン・見出し・タブは
# 上半分を白く光らせた半透明の水晶の面にし、枠・選択・強調は青緑から淡い紫の光の色にする。
_CRYSTAL_GLOBAL_QSS = """
QMainWindow, QDialog {
    background-color: qlineargradient(x1:0, y1:0, x2:0.25, y2:1,
        stop:0 #ffffff, stop:0.45 #eef8fd, stop:1 #d2e8f6);
}
QToolTip {
    color: #13294f;
    background-color: #f7fcff;
    border: 1px solid #7fcde0;
}
QHeaderView::section {
    background-color: qlineargradient(x1:0, y1:0, x2:0, y2:1,
        stop:0 #ffffff, stop:0.48 #e8f6fc, stop:0.52 #d4eef8, stop:1 #c6e6f5);
    color: #13294f;
    border: none;
    border-right: 1px solid #a9d3e8;
    border-bottom: 1px solid #7fc4dc;
}
QHeaderView::section:vertical {
    background-color: qlineargradient(x1:0, y1:0, x2:1, y2:0,
        stop:0 #ffffff, stop:1 #e2f2fa);
    color: #1f3f6a;
    border: none;
    border-right: 1px solid #a9d3e8;
    border-bottom: 1px solid #cfe4f1;
    padding-right: 4px;
}
QTableCornerButton::section {
    background-color: #e2f2fa;
    border: none;
}
QScrollBar:horizontal, QScrollBar:vertical {
    background: #e9f4fa;
    border: 1px solid #c3dced;
}
QScrollBar::handle:horizontal, QScrollBar::handle:vertical {
    background: #9fd2e8;
    border: 1px solid #5fb4d2;
    border-radius: 4px;
    min-height: 28px;
    min-width: 28px;
}
QScrollBar::handle:horizontal:hover, QScrollBar::handle:vertical:hover {
    background: #86c4e4;
    border-color: #8a7cd8;
}
QScrollBar::handle:horizontal:pressed, QScrollBar::handle:vertical:pressed {
    background: #b3a8ec;
    border-color: #7466c8;
}
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal,
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {
    background: transparent;
    border: none;
    width: 0px;
    height: 0px;
}
QPushButton {
    background-color: qlineargradient(x1:0, y1:0, x2:0, y2:1,
        stop:0 rgba(255, 255, 255, 235), stop:0.48 rgba(228, 245, 252, 220),
        stop:0.52 rgba(206, 236, 248, 215), stop:1 rgba(190, 226, 244, 215));
    color: #13294f;
    border: 1px solid #7fc4dc;
    border-radius: 3px;
    padding: 2px 8px;
}
QPushButton:hover {
    background-color: qlineargradient(x1:0, y1:0, x2:0, y2:1,
        stop:0 #ffffff, stop:0.48 #eef9fd, stop:0.52 #dcf1fa, stop:1 #d6e4fa);
    border-color: #8a7cd8;
}
QPushButton:pressed {
    background-color: #c4e2f2;
}
QPushButton:checked {
    background-color: qlineargradient(x1:0, y1:0, x2:0, y2:1,
        stop:0 #f4fbff, stop:0.48 #cdeef6, stop:0.52 #b4e3f0, stop:1 #c9c3f2);
    color: #0b1f45;
    border-color: #3fa8c8;
}
QPushButton:disabled {
    background-color: #eef4f8;
    color: #9aaec2;
    border-color: #cbdbe7;
}
QComboBox {
    background-color: #ffffff;
    color: #13294f;
    border: 1px solid #8fcbe0;
}
QComboBox QAbstractItemView {
    background-color: #fbfeff;
    color: #13294f;
    selection-background-color: #c9ecf4;
    selection-color: #0b1f45;
}
QLineEdit, QDateTimeEdit {
    background-color: #ffffff;
    color: #13294f;
    border: 1px solid #a9d3e8;
}
QGroupBox {
    color: #1f3f6a;
    border: 1px solid #a9d3e8;
}
QTabBar::tab {
    background: qlineargradient(x1:0, y1:0, x2:0, y2:1,
        stop:0 #ffffff, stop:1 #e2f1f9);
    color: #35587e;
    border: 1px solid #a9d3e8;
    padding: 4px 12px;
}
QTabBar::tab:selected {
    background: qlineargradient(x1:0, y1:0, x2:0, y2:1,
        stop:0 #ffffff, stop:0.48 #d8f2fa, stop:0.52 #bfe6f4, stop:1 #cfc8f4);
    color: #0b1f45;
    border-color: #6fb8d8;
}
QMenu {
    background-color: #fbfeff;
    color: #13294f;
    border: 1px solid #7fc4dc;
}
QMenu::item {
    padding: 4px 24px 4px 24px;
}
QMenu::item:selected {
    background-color: #d6eef8;
    color: #0b1f45;
}
QMenu::item:disabled {
    color: #9aaec2;
}
QMenu::separator {
    height: 1px;
    background: #c3dced;
    margin: 4px 8px;
}
QCheckBox {
    color: #17507a;
}
QProgressBar {
    background-color: #ffffff;
    color: #13294f;
    border: 1px solid #a9d3e8;
    border-radius: 3px;
    text-align: center;
}
QProgressBar::chunk {
    background-color: qlineargradient(x1:0, y1:0, x2:1, y2:0,
        stop:0 #7fd8e8, stop:0.6 #8fc4f0, stop:1 #c2b6f4);
}
QProgressDialog QLabel {
    color: #13294f;
}
"""


# ------------------------------------------------------------------ #
#  クリスタル（ダーク）（深い藍の地に、水晶の青緑の光と枠）
# ------------------------------------------------------------------ #
def _crystal_dark_palette() -> QPalette:
    p = QPalette()

    base        = QColor("#08142a")
    alt_base    = QColor("#0d1d38")
    window      = QColor("#0b1a33")
    text        = QColor("#dcf4ff")
    button      = QColor("#14305a")
    highlight   = QColor("#1c5c8c")
    disabled    = QColor("#5a7290")
    mid         = QColor("#2a5684")
    link        = QColor("#7fe3ff")

    p.setColor(QPalette.ColorRole.Window,          window)
    p.setColor(QPalette.ColorRole.WindowText,      text)
    p.setColor(QPalette.ColorRole.Base,            base)
    p.setColor(QPalette.ColorRole.AlternateBase,   alt_base)
    p.setColor(QPalette.ColorRole.ToolTipBase,     QColor("#10284a"))
    p.setColor(QPalette.ColorRole.ToolTipText,     text)
    p.setColor(QPalette.ColorRole.Text,            text)
    p.setColor(QPalette.ColorRole.Button,          button)
    p.setColor(QPalette.ColorRole.ButtonText,      text)
    p.setColor(QPalette.ColorRole.BrightText,      QColor("#ffffff"))
    p.setColor(QPalette.ColorRole.Highlight,       highlight)
    p.setColor(QPalette.ColorRole.HighlightedText, QColor("#ffffff"))
    p.setColor(QPalette.ColorRole.Link,            link)
    p.setColor(QPalette.ColorRole.Mid,             mid)

    p.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.Text,       disabled)
    p.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.ButtonText, disabled)
    p.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.WindowText, disabled)

    return p


# ウィンドウの地は上から下へ藍が深くなるグラデーション。ボタン・見出しは上側を明るくして
# 水晶の面のように見せ、枠は青緑の光の色にする。
_CRYSTAL_DARK_GLOBAL_QSS = """
QMainWindow, QDialog {
    background-color: qlineargradient(x1:0, y1:0, x2:0.35, y2:1,
        stop:0 #132c55, stop:0.55 #0b1a33, stop:1 #070f22);
}
QToolTip {
    color: #dcf4ff;
    background-color: #10284a;
    border: 1px solid #5fd4f0;
}
QHeaderView::section {
    background-color: qlineargradient(x1:0, y1:0, x2:0, y2:1,
        stop:0 #22497c, stop:0.5 #183a66, stop:1 #12305a);
    color: #c8f4ff;
    border: none;
    border-right: 1px solid #2c5f92;
    border-bottom: 1px solid #3f86b8;
}
QHeaderView::section:vertical {
    background-color: #112a4e;
    color: #bfefff;
    border: none;
    border-right: 1px solid #2c5f92;
    border-bottom: 1px solid #1f4670;
    padding-right: 4px;
}
QTableCornerButton::section {
    background-color: #12305a;
    border: none;
}
QScrollBar:horizontal, QScrollBar:vertical {
    background: #07112a;
    border: 1px solid #1a3a62;
}
QScrollBar::handle:horizontal, QScrollBar::handle:vertical {
    background: #2f6a9e;
    border: 1px solid #6fd6f2;
    border-radius: 4px;
    min-height: 28px;
    min-width: 28px;
}
QScrollBar::handle:horizontal:hover, QScrollBar::handle:vertical:hover {
    background: #3b82bb;
    border-color: #9cecff;
}
QScrollBar::handle:horizontal:pressed, QScrollBar::handle:vertical:pressed {
    background: #4a96d0;
    border-color: #c8f6ff;
}
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal,
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {
    background: transparent;
    border: none;
    width: 0px;
    height: 0px;
}
QPushButton {
    background-color: qlineargradient(x1:0, y1:0, x2:0, y2:1,
        stop:0 #2a5a8e, stop:0.5 #1a3f6c, stop:1 #14305a);
    color: #e4f8ff;
    border: 1px solid #4fa8d6;
    border-radius: 3px;
    padding: 2px 8px;
}
QPushButton:hover {
    background-color: qlineargradient(x1:0, y1:0, x2:0, y2:1,
        stop:0 #3a74ad, stop:0.5 #24538a, stop:1 #1b3f70);
    border-color: #8fe6ff;
}
QPushButton:pressed {
    background-color: #102848;
}
QPushButton:checked {
    background-color: qlineargradient(x1:0, y1:0, x2:0, y2:1,
        stop:0 #2f9fb8, stop:1 #17607e);
    color: #ffffff;
    border-color: #9cf2ff;
}
QPushButton:disabled {
    background-color: #0f2140;
    color: #5a7290;
    border-color: #23426a;
}
QComboBox {
    background-color: #102a4e;
    color: #dcf4ff;
    border: 1px solid #3f86b8;
}
QComboBox QAbstractItemView {
    background-color: #0c1f3c;
    color: #dcf4ff;
    selection-background-color: #1c5c8c;
}
QLineEdit, QDateTimeEdit {
    background-color: #0a1a34;
    color: #dcf4ff;
    border: 1px solid #2f6a9e;
}
QGroupBox {
    color: #bfefff;
    border: 1px solid #2f6a9e;
}
QTabBar::tab {
    background: #10284a;
    color: #bcd6ee;
    border: 1px solid #2c5f92;
    padding: 4px 12px;
}
QTabBar::tab:selected {
    background: #1c5c8c;
    color: #ffffff;
}
QMenu {
    background-color: #0c1f3c;
    color: #dcf4ff;
    border: 1px solid #3f86b8;
}
QMenu::item {
    padding: 4px 24px 4px 24px;
}
QMenu::item:selected {
    background-color: #1c5c8c;
    color: #ffffff;
}
QMenu::item:disabled {
    color: #5a7290;
}
QMenu::separator {
    height: 1px;
    background: #2c5f92;
    margin: 4px 8px;
}
QCheckBox {
    color: #9fe8e0;
}
QProgressBar {
    background-color: #0a1a34;
    color: #e4f8ff;
    border: 1px solid #2f6a9e;
    border-radius: 3px;
    text-align: center;
}
QProgressBar::chunk {
    background-color: qlineargradient(x1:0, y1:0, x2:1, y2:0,
        stop:0 #2f7fd0, stop:0.6 #3fc6e6, stop:1 #9cf2ff);
}
QProgressDialog QLabel {
    color: #dcf4ff;
}
"""


# ------------------------------------------------------------------ #
#  公開 API
# ------------------------------------------------------------------ #

# Windows がライトモードのとき: ネイティブ描画を極力維持しつつ、見づらいスクロールバーだけ補正する。
# QPushButton などは指定しない。スクロールバーのみ最小限の QSS を当てる。
_LIGHT_NATIVE_QSS = """
QScrollBar:horizontal, QScrollBar:vertical {
    background: #efefef;
    border: 1px solid #b8b8b8;
}
QScrollBar::handle:horizontal, QScrollBar::handle:vertical {
    background: #7a7a7a;
    border-radius: 4px;
    min-height: 28px;
    min-width: 28px;
}
QScrollBar::handle:horizontal:hover, QScrollBar::handle:vertical:hover {
    background: #606060;
}
QScrollBar::handle:horizontal:pressed, QScrollBar::handle:vertical:pressed {
    background: #4a4a4a;
}
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal,
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {
    background: transparent;
    border: none;
    width: 0px;
    height: 0px;
}
"""

# Windows がダークモードで強制ライトのとき: ネイティブダークスタイルを完全上書きする必要がある。
_LIGHT_FORCED_QSS = """
QToolTip {
    color: #000000;
    background-color: #ffffdc;
    border: 1px solid #aaaaaa;
}
QHeaderView::section {
    background-color: #f0f0f0;
    color: #000000;
    border: none;
    border-right: 1px solid #d0d0d0;
    border-bottom: 1px solid #d0d0d0;
}
QHeaderView::section:vertical {
    background-color: #f8f8f8;
    color: #111111;
    border: none;
    border-right: 1px solid #d0d0d0;
    border-bottom: 1px solid #d0d0d0;
    padding-right: 4px;
}
QScrollBar:horizontal, QScrollBar:vertical {
    background: #f3f3f3;
    border: 1px solid #bbbbbb;
}
QScrollBar::handle:horizontal, QScrollBar::handle:vertical {
    background: #767676;
    border-radius: 4px;
    min-height: 28px;
    min-width: 28px;
}
QScrollBar::handle:horizontal:hover, QScrollBar::handle:vertical:hover {
    background: #5f5f5f;
}
QScrollBar::handle:horizontal:pressed, QScrollBar::handle:vertical:pressed {
    background: #4b4b4b;
}
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal,
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {
    background: transparent;
    border: none;
    width: 0px;
    height: 0px;
}
QPushButton {
    background-color: #e1e1e1;
    color: #000000;
    border: 1px solid #adadad;
    border-radius: 3px;
    padding: 2px 8px;
}
QPushButton:hover {
    background-color: #e5f1fb;
    border-color: #0078d4;
}
QPushButton:pressed {
    background-color: #cce4f7;
}
QPushButton:checked {
    background-color: #cce4f7;
    color: #000000;
    border-color: #0078d4;
}
QPushButton:disabled {
    background-color: #f0f0f0;
    color: #a0a0a0;
    border-color: #d0d0d0;
}
QComboBox {
    background-color: #ffffff;
    color: #000000;
    border: 1px solid #adadad;
}
QComboBox QAbstractItemView {
    background-color: #ffffff;
    color: #000000;
    selection-background-color: #0078d4;
    selection-color: #ffffff;
}
QLineEdit, QDateTimeEdit {
    background-color: #ffffff;
    color: #000000;
    border: 1px solid #adadad;
}
QGroupBox {
    color: #000000;
    border: 1px solid #adadad;
}

QCheckBox {
    color: #003580;
}
QProgressDialog QLabel {
    color: #000000;
}
"""


def _light_palette() -> QPalette:
    """明示的なライトパレットを生成する。

    Windows ダークモード時に QPalette() がシステムのダークパレットを返してしまう問題を
    回避するため、白ベースの色を明示的に指定する。
    """
    p = QPalette()
    white      = QColor("#ffffff")
    light_gray = QColor("#f0f0f0")
    mid_gray   = QColor("#c0c0c0")
    dark_text  = QColor("#000000")
    window     = QColor("#f0f0f0")
    highlight  = QColor("#0078d4")
    hi_text    = QColor("#ffffff")
    link       = QColor("#0066cc")
    disabled   = QColor("#a0a0a0")

    p.setColor(QPalette.ColorRole.Window,          window)
    p.setColor(QPalette.ColorRole.WindowText,      dark_text)
    p.setColor(QPalette.ColorRole.Base,            white)
    p.setColor(QPalette.ColorRole.AlternateBase,   light_gray)
    p.setColor(QPalette.ColorRole.ToolTipBase,     white)
    p.setColor(QPalette.ColorRole.ToolTipText,     dark_text)
    p.setColor(QPalette.ColorRole.Text,            dark_text)
    p.setColor(QPalette.ColorRole.Button,          window)
    p.setColor(QPalette.ColorRole.ButtonText,      dark_text)
    p.setColor(QPalette.ColorRole.BrightText,      QColor("#ff0000"))
    p.setColor(QPalette.ColorRole.Highlight,       highlight)
    p.setColor(QPalette.ColorRole.HighlightedText, hi_text)
    p.setColor(QPalette.ColorRole.Link,            link)
    p.setColor(QPalette.ColorRole.Mid,             mid_gray)

    p.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.Text,       disabled)
    p.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.ButtonText, disabled)
    p.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.WindowText, disabled)

    return p


def apply_dark(app: QApplication | None = None) -> None:
    """アプリ全体にダークテーマを適用する。"""
    global _dark_mode, _crystal_mode
    _dark_mode = True
    _crystal_mode = False
    a: QApplication | None = app or QApplication.instance()  # type: ignore[assignment]
    if a:
        a.setPalette(_dark_palette())
        a.setStyleSheet(_DARK_GLOBAL_QSS)


def apply_light(app: QApplication | None = None) -> None:
    """アプリ全体をライトテーマに戻す。

    - Windows がライトモードのとき: QPalette() + 最小限QSS でネイティブ描画を維持する。
      QCheckBox などを QSS で明示するとネイティブスタイルが無効化されるため使わない。
    - Windows がダークモードのとき: 明示的なパレット + 完全QSS でダーク描画を上書きする。
    """
    global _dark_mode, _crystal_mode
    _dark_mode = False
    _crystal_mode = False
    a: QApplication | None = app or QApplication.instance()  # type: ignore[assignment]
    if a:
        if detect_system_dark():
            # システムがダーク → 強制ライトパレット + 完全QSSで上書き
            a.setPalette(_light_palette())
            a.setStyleSheet(_LIGHT_FORCED_QSS)
        else:
            # システムがライト → ネイティブパレット + 最小限QSS (ネイティブ描画を維持)
            a.setPalette(QPalette())
            a.setStyleSheet(_LIGHT_NATIVE_QSS)


def apply_crystal(app: QApplication | None = None) -> None:
    """アプリ全体にクリスタル（ライト）を適用する（ライトを土台にする）。"""
    global _dark_mode, _crystal_mode
    _dark_mode = False
    _crystal_mode = True
    a: QApplication | None = app or QApplication.instance()  # type: ignore[assignment]
    if a:
        a.setPalette(_crystal_palette())
        a.setStyleSheet(_CRYSTAL_GLOBAL_QSS)


def apply_crystal_dark(app: QApplication | None = None) -> None:
    """アプリ全体にクリスタル（ダーク）を適用する（ダークを土台にする）。"""
    global _dark_mode, _crystal_mode
    _dark_mode = True
    _crystal_mode = True
    a: QApplication | None = app or QApplication.instance()  # type: ignore[assignment]
    if a:
        a.setPalette(_crystal_dark_palette())
        a.setStyleSheet(_CRYSTAL_DARK_GLOBAL_QSS)


def _apply_mode(mode: str, app: QApplication | None) -> None:
    if mode == "dark":
        apply_dark(app)
    elif mode == "light":
        apply_light(app)
    elif mode == "crystal":
        apply_crystal(app)
    elif mode == "crystal_dark":
        apply_crystal_dark(app)
    else:
        # 既定: Windows のダーク／ライトに合わせたクリスタル
        _apply_mode(default_theme_mode() or "crystal", app)


def toggle(app: QApplication | None = None) -> bool:
    """テーマを順に切り替えて、切り替え後のダーク状態 (True=dark) を返す。順番は next_theme_mode を参照。"""
    global _theme_mode
    _theme_mode = next_theme_mode()
    _apply_mode(_theme_mode, app)
    _save_pref(_theme_mode)
    return _dark_mode


def set_theme_mode(mode: str, app: QApplication | None = None, *, persist: bool = True) -> bool:
    """テーマモードを直接指定して適用する。"""
    global _theme_mode
    if mode not in THEME_MODES:
        mode = "default"
    _theme_mode = mode
    _apply_mode(mode, app)
    if persist:
        _save_pref(_theme_mode)
    return _dark_mode


def init_theme(app: QApplication | None = None) -> None:
    """起動時のテーマを決定して適用する。

    保存済みの設定があればそれを使用し、なければ既定（Windows のダーク／ライトに合わせたクリスタル）を使用する。
    """
    global _theme_mode
    mode = _load_pref() or "default"
    _theme_mode = mode
    _apply_mode(mode, app)
