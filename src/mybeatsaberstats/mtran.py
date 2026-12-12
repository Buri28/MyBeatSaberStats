"""MTranServer（ローカルの翻訳サーバー）の言語・設定・エラー表示。通信そのものは Playlist 画面が行う。

動作は MapMemo の MOD（譜面説明を自動翻訳）に合わせる。API の形は MTranServer 5.5.0 の応答で確かめた。
"""
from __future__ import annotations

import ctypes
import json
import sys
from dataclasses import dataclass, field
from urllib.parse import urlsplit

from .settings_store import load_settings, save_settings

DEFAULT_URL = "http://127.0.0.1:8989"
SOURCE_AUTO = "auto"
FALLBACK_TARGET = "en"
LEGACY_MANAGED_BACKEND = "Managed MTranServer"  # 移行専用。選択肢には出さない
TINYHONYAKUROUTER_BACKEND = "TinyHonyakuRouter"
# TinyHonyakuRouter の POST /translate が source に受け付ける言語（en・ja・zh）。中国語は簡体・繁体のどちらも zh で送る
TINYHONYAKUROUTER_SOURCES = ("en", "ja", "zh-Hans", "zh-Hant")

# GET /languages のうち、翻訳先にできるもの（nn は翻訳元専用なので含めない）。
LANGUAGES: dict[str, str] = {
    "af": "Afrikaans", "sq": "Albanian", "ar": "Arabic", "az": "Azerbaijani",
    "eu": "Basque", "be": "Belarusian", "bn": "Bengali", "bs": "Bosnian",
    "bg": "Bulgarian", "ca": "Catalan", "zh-Hans": "Chinese (Simplified)",
    "zh-Hant": "Chinese (Traditional)", "hr": "Croatian", "cs": "Czech", "da": "Danish",
    "nl": "Dutch", "en": "English", "et": "Estonian", "tl": "Filipino", "fi": "Finnish",
    "fr": "French", "gl": "Galician", "de": "German", "el": "Greek", "gu": "Gujarati",
    "he": "Hebrew", "hi": "Hindi", "hu": "Hungarian", "is": "Icelandic", "id": "Indonesian",
    "it": "Italian", "ja": "Japanese", "kn": "Kannada", "ko": "Korean", "lv": "Latvian",
    "lt": "Lithuanian", "ms": "Malay", "ml": "Malayalam", "mr": "Marathi",
    "nb": "Norwegian (Bokmål)", "fa": "Persian", "pl": "Polish", "pt": "Portuguese",
    "ro": "Romanian", "ru": "Russian", "sr": "Serbian", "sk": "Slovak", "sl": "Slovenian",
    "es": "Spanish", "sv": "Swedish", "ta": "Tamil", "te": "Telugu", "th": "Thai",
    "tr": "Turkish", "uk": "Ukrainian", "ur": "Urdu", "ug": "Uyghur", "vi": "Vietnamese",
}


def display_locale() -> str:
    """Windows の表示言語（地域・書式ではない）の先頭を返す。取れなければ空文字。"""
    if sys.platform != "win32":
        return ""
    try:
        get = ctypes.windll.kernel32.GetUserPreferredUILanguages
        count, size = ctypes.c_ulong(0), ctypes.c_ulong(0)
        mui_language_name = 0x8
        if not get(mui_language_name, ctypes.byref(count), None, ctypes.byref(size)) or not size.value:
            return ""
        buffer = ctypes.create_unicode_buffer(size.value)
        if not get(mui_language_name, ctypes.byref(count), buffer, ctypes.byref(size)) or not count.value:
            return ""
        return buffer.value
    except Exception:  # noqa: BLE001
        return ""


def target_for_locale(locale: str) -> str:
    """ロケール名を MTranServer の言語コードにする。対応しない言語は en。"""
    parts = (locale or "").replace("_", "-").lower().split("-")
    language, rest = parts[0], parts[1:]
    if language == "zh":
        if "hans" in rest:
            return "zh-Hans"
        return "zh-Hant" if {"hant", "tw", "hk", "mo", "cht"} & set(rest) else "zh-Hans"
    language = {"no": "nb", "fil": "tl", "iw": "he", "in": "id"}.get(language, language)
    return language if language in LANGUAGES else FALLBACK_TARGET


def system_target() -> str:
    return target_for_locale(display_locale())


def normalize_url(url: str) -> str:
    """接続先を整える。使えない形なら空文字。"""
    text = (url or "").strip()
    if not text:
        return DEFAULT_URL
    if "://" not in text:
        text = "http://" + text
    text = text.rstrip("/")
    try:
        parts = urlsplit(text)
        # 認証情報やトークンを URL に含めると表示や記録に出るので受け付けない
        if ("://" not in text or parts.scheme not in ("http", "https") or not parts.hostname or parts.username is not None
                or "?" in text or "#" in text or any(c.isspace() for c in text)):
            return ""
        _ = parts.port  # 範囲外のポートは ValueError
    except ValueError:
        return ""
    return text


@dataclass(frozen=True)
class MTranSettings:
    enabled: bool = False
    target_setting: str = ""  # 空 = Windows の表示言語
    url: str = DEFAULT_URL
    token: str = field(default="", repr=False)

    backend: str = TINYHONYAKUROUTER_BACKEND
    ollama_url: str = ""
    ollama_source: str = "en"
    source: str = SOURCE_AUTO  # MTranServer・TinyHonyakuRouter の翻訳元。auto = 自動判定

    @property
    def target(self) -> str:
        return self.target_setting or system_target()

    @property
    def tinyhonyakurouter_source(self) -> str:
        """TinyHonyakuRouter に送る翻訳元。受け付けない言語は自動判定に任せる。

        中国語は日本語にだけ訳せる（翻訳先が en だと 422）ので、翻訳先が ja 以外なら自動判定に任せる。
        """
        if self.source not in TINYHONYAKUROUTER_SOURCES:
            return SOURCE_AUTO
        if self.source.startswith("zh"):
            return "zh" if self.target == "ja" else SOURCE_AUTO
        return self.source

    @property
    def key(self) -> tuple:
        """訳文が変わる設定の組。"""
        if self.backend == "Ollama":
            return self.target, self.url, self.backend, self.ollama_url, self.ollama_source
        if self.backend == TINYHONYAKUROUTER_BACKEND:
            return self.target, self.url, self.backend, self.tinyhonyakurouter_source
        return self.target, self.url, self.token, self.source

    def payload(self, text: str) -> bytes:
        return json.dumps(
            {"from": self.source, "to": self.target, "text": text, "html": False},
        ).encode("utf-8")


def _stored_backend(raw: dict, has_token: bool) -> str:
    stored = raw.get("translation_backend")
    if stored in ("MTranServer", "Ollama", TINYHONYAKUROUTER_BACKEND):
        return stored
    if stored is None and (raw.get("mtran_url") or has_token):
        return "MTranServer"  # エンジン選択の導入前に接続先を設定していた利用者は、そのまま通常の MTranServer
    return TINYHONYAKUROUTER_BACKEND  # 未設定・旧 Managed MTranServer・不明な値


def load_mtran_settings() -> MTranSettings:
    raw = load_settings()
    target = str(raw.get("mtran_target") or "")
    token = raw.get("mtran_token")
    # 壊れた値はヘッダーに送れないので、未設定として扱う
    token = token.strip() if isinstance(token, str) and token.strip().isprintable() else ""
    if raw.get("translation_backend") == LEGACY_MANAGED_BACKEND:
        # Managed MTranServer は廃止。TinyHonyakuRouter へ移し、本体・モデルは取得しない（導入は画面の承認導線）
        save_settings({"translation_backend": TINYHONYAKUROUTER_BACKEND})
    return MTranSettings(
        enabled=raw.get("mtran_enabled") is True,
        target_setting=target if target in LANGUAGES else "",
        url=normalize_url(str(raw.get("mtran_url") or "")) or DEFAULT_URL,
        token=token,
        backend=_stored_backend(raw, bool(token)),
        ollama_url=str(raw.get("ollama_url") or ""),
        ollama_source=raw.get("ollama_source") if str(raw.get("ollama_source")) in LANGUAGES else "en",
        source=raw.get("mtran_source") if str(raw.get("mtran_source")) in LANGUAGES else SOURCE_AUTO,
    )


def source_choices(backend: str) -> list[str]:
    """設定画面の「翻訳元」に出す言語（先頭の「自動」は含めない）。Ollama は自分の欄を使う。"""
    if backend == TINYHONYAKUROUTER_BACKEND:
        return list(TINYHONYAKUROUTER_SOURCES)
    return list(LANGUAGES)


def save_mtran_enabled(enabled: bool) -> None:
    save_settings({"mtran_enabled": bool(enabled)})


def save_mtran_connection(target_setting: str, url: str, token: str) -> None:
    save_settings(mtran_connection_updates(target_setting, url, token))


def mtran_connection_updates(target_setting: str, url: str, token: str) -> dict[str, str]:
    return {
        "mtran_target": target_setting if target_setting in LANGUAGES else "",
        "mtran_url": normalize_url(url) or DEFAULT_URL,
        "mtran_token": token.strip(),
    }


# 翻訳トグルの ToolTip（英語, 日本語）。接続できないときは導入の案内に替える。
TOGGLE_TOOLTIP = (
    "Automatically translate map descriptions with MTranServer (target language can be changed in Settings)",
    "マップの説明を MTranServer で自動翻訳します（翻訳先は「設定」で変更できます）",
)
INSTALL_TOOLTIP = (
    "Install MTranServer to enable automatic translation",
    "MTranServer を導入すると自動翻訳が有効になります",
)
# 起動時などの接続確認の時間切れ。非同期なので画面は止めない。Windows は接続の拒否が分かるまで約 4 秒かかる
PROBE_TIMEOUT_MS = 10_000


def toggle_tooltip(available: bool | None) -> tuple[str, str]:
    """接続できないと分かったときだけ導入の案内。分からないとき（確認中・時間切れ）は今の説明。"""
    return INSTALL_TOOLTIP if available is False else TOGGLE_TOOLTIP


def availability(status: int | None, *, timed_out: bool) -> bool | None:
    """応答から MTranServer が使えるかを決める。HTTP の応答があれば（エラーでも）サーバーはある。

    接続できない（拒否・名前解決の失敗など）ときは False。時間切れは混んでいるだけかもしれないので None。
    """
    if timed_out:
        return None
    return status is not None


def read_result(status: int | None, body: bytes, *, timed_out: bool, failed: bool) -> tuple[str, str]:
    """応答から (訳文, エラー表示) を作る。どちらか一方だけが入る。"""
    if timed_out:
        return "", "The translation request timed out. Check MTranServer and try again."
    if status is None:
        return "", "Could not connect to MTranServer. Start it or check Server URL in Settings."
    try:
        data = json.loads(body)
    except ValueError:
        data = None
    if not isinstance(data, dict):
        data = {}
    if status in (401, 403):
        return "", f"MTranServer rejected the API token (HTTP {status}). Check API Token in Settings."
    if status != 200 or failed:
        message = str(data.get("message") or "")
        if message.startswith("No model found"):
            return "", "MTranServer does not support this language. Check To in Settings."
        if message.startswith("Failed to detect source language"):
            return "", "MTranServer could not detect the source language."
        return "", f"MTranServer could not complete the translation (HTTP {status})."
    result = data.get("result")
    if isinstance(result, str) and result.strip():
        return result, ""
    return "", "MTranServer returned an invalid translation response."
