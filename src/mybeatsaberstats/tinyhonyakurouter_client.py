"""TinyHonyakuRouter（翻訳ハブ）への翻訳依頼。エンジンの選択とモデルの管理は TinyHonyakuRouter 側が行う。"""
import json
import os
from pathlib import Path
from PySide6.QtCore import QObject, QProcess, QUrl
from PySide6.QtNetwork import QNetworkAccessManager, QNetworkReply, QNetworkRequest
from PySide6.QtWidgets import QMessageBox
from .snapshot import resource_path
from .tooltips import ui_text


# TinyHonyakuRouter が /health の "service" に返す名前
SERVICE = "tinyhonyakurouter"


def setup_label():
    # 導入処理は Windows 版（exe）を app の直下に入れる（導入処理と同じ判定）
    installed = (Path(os.environ["LOCALAPPDATA"]) / "TinyHonyakuRouter/app/TinyHonyakuRouter.exe").is_file()
    return ("Start TinyHonyakuRouter", "TinyHonyakuRouter を起動") if installed else ("Install TinyHonyakuRouter", "TinyHonyakuRouter を導入")


def check_ready(parent, done):
    network = QNetworkAccessManager(parent)
    request = QNetworkRequest(QUrl(URL + "/health"))
    request.setTransferTimeout(2500)
    request.setAttribute(QNetworkRequest.Attribute.RedirectPolicyAttribute,
                         QNetworkRequest.RedirectPolicy.ManualRedirectPolicy)
    reply = network.get(request)

    def finished():
        try:
            data = json.loads(bytes(reply.readAll()))
            done(isinstance(data, dict) and data.get("service") == SERVICE and data.get("ok") is True
                 and reply.error() == QNetworkReply.NetworkError.NoError)
        except ValueError:
            done(False)
        finally:
            network.deleteLater()

    reply.finished.connect(finished)


def setup(parent, button, resume=None, target=None):
    process = QProcess(parent)
    button.setEnabled(False)
    def finished(code, *_):
        button.setEnabled(True)
        if code not in (0, 2, 3):
            QMessageBox.warning(parent, "TinyHonyakuRouter", "TinyHonyakuRouter setup failed. Check Python 3 with Tk and retry from Settings.")
        if code == 0 and resume:
            resume()
        process.deleteLater()
    def failed(error):
        if error == QProcess.ProcessError.FailedToStart:
            QMessageBox.warning(parent, "TinyHonyakuRouter", "Python 3 (py.exe) is required. Install Python and retry.")
            finished(3)
    process.finished.connect(finished)
    process.errorOccurred.connect(failed)
    process.start("pyw.exe", setup_arguments(target))


def setup_arguments(target=None):
    """導入処理の引数。確認画面は Stats の画面の言語（--ui）で出す。"""
    return ["-3", str(resource_path("tinyhonyakurouter_setup.py")), "--ui=" + ui_text("en", "ja"),
            *([target] if target in ("ja", "en") else [])]


URL = "http://127.0.0.1:8766"
# 利用者が押した「再試行」の依頼に付ける。TinyHonyakuRouter はモデルのダウンロードをキャンセルされた後しばらく聞かないが、
# これがあれば聞き直す（古い TinyHonyakuRouter は無視する）。
ASK_DOWNLOAD_HEADER = b"X-TinyHonyakuRouter-Ask-Download"
NOT_RUNNING = "Start TinyHonyakuRouter or install it from Settings, then retry."


class Translation(QObject):
    """ollama.Translation と同じ使い方（start / cancel / pulling）。"""

    def __init__(self, network, text, target, progress, complete, source="auto", ask_download=False):
        super().__init__(network)
        self.source = source
        self.ask_download = ask_download
        self.network = network
        self.text = text
        self.target = target
        self.progress = progress
        self.complete = complete
        self.pulling = False  # TinyHonyakuRouter はモデルを取得しないので常に False
        self.reply = None
        self.cancelled = False

    def start(self):
        if self.target not in ("en", "ja"):
            self._finish("", "TinyHonyakuRouter translates English and Japanese only. Choose English or Japanese as the target in Settings.")
            return
        self.progress("Translating with TinyHonyakuRouter…")
        request = QNetworkRequest(QUrl(URL + "/translate"))
        request.setAttribute(QNetworkRequest.Attribute.RedirectPolicyAttribute,
                             QNetworkRequest.RedirectPolicy.ManualRedirectPolicy)
        request.setHeader(QNetworkRequest.KnownHeaders.ContentTypeHeader, "application/json")
        request.setTransferTimeout(250_000)
        if self.ask_download:
            request.setRawHeader(ASK_DOWNLOAD_HEADER, b"1")
        body = json.dumps({"source": self.source, "target": self.target, "text": self.text}).encode("utf-8")
        reply = self.reply = self.network.post(request, body)
        reply.finished.connect(lambda: self._finished(reply))

    def cancel(self):
        self.cancelled = True
        if self.reply is not None:
            self.reply.abort()

    def _finish(self, text, message):
        if not self.cancelled:
            self.complete(text, message)
        self.deleteLater()

    def _finished(self, reply):
        self.reply = None
        data = bytes(reply.readAll())
        code = reply.attribute(QNetworkRequest.Attribute.HttpStatusCodeAttribute)
        reply.deleteLater()
        if self.cancelled:
            self._finish("", "")
            return
        if code is None and reply.error() == QNetworkReply.NetworkError.TimeoutError:
            self._finish("", "TinyHonyakuRouter did not answer in time. Retry.")
            return
        if code is None:
            self._finish("", NOT_RUNNING)
            return
        try:
            payload = json.loads(data.decode("utf-8"))
        except ValueError:
            payload = {}
        if not isinstance(payload, dict):
            payload = {}
        if code == 200 and isinstance(payload.get("translation"), str) and payload["translation"].strip():
            self._finish(payload["translation"].strip(), "")
        else:
            reason = payload.get("error") if isinstance(payload.get("error"), str) else reply.errorString()
            self._finish("", f"TinyHonyakuRouter: {reason} (HTTP {code})")
