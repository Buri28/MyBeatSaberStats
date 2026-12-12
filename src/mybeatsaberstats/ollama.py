"""Local TranslateGemma requests for the Playlist translation UI."""
import json
from urllib.parse import urlsplit

from PySide6.QtCore import QObject, QUrl
from PySide6.QtNetwork import QNetworkReply, QNetworkRequest

from . import mtran

DEFAULT_URL = "http://127.0.0.1:11434"
MODEL = "translategemma:4b"
SOURCE = "https://ollama.com/library/translategemma:4b"


def normalize_url(value):
    try:
        parts = urlsplit(value.strip() or DEFAULT_URL)
        port = parts.port
        if (parts.scheme != "http" or parts.hostname not in {"127.0.0.1", "::1", "localhost"}
                or parts.username is not None or parts.path not in {"", "/"}
                or parts.query or parts.fragment):
            return ""
        host = "[::1]" if parts.hostname == "::1" else "127.0.0.1"
        return f"http://{host}:{port if port is not None else 11434}"
    except ValueError:
        return ""


def prompt(text, source, target):
    src = mtran.LANGUAGES[source]
    dst = mtran.LANGUAGES[target]
    return (
        f"You are a professional {src} ({source}) to {dst} ({target}) translator. "
        f"Your goal is to accurately convey the meaning and nuances of the original "
        f"{src} text while adhering to {dst} grammar, vocabulary, and cultural sensitivities.\n"
        f"Produce only the {dst} translation, without any additional explanations or commentary. "
        f"Please translate the following {src} text into {dst}:\n\n\n{text}"
    )


class Translation(QObject):
    active_pulls = {}

    def __init__(self, network, url, content, consent, progress, complete):
        super().__init__(network)
        self.network = network
        self.url = normalize_url(url)
        self.pull_key = (self.url, MODEL)
        self.content = content
        self.consent = consent
        self.progress = progress
        self.complete = complete
        self.reply = None
        self.destroyed.connect(lambda *_: self._release_pull())
        self.approved = False
        self.pulling = False
        self.cancelled = False

    def _release_pull(self, *_):
        if Translation.active_pulls.get(self.pull_key) is self:
            del Translation.active_pulls[self.pull_key]

    def start(self):
        if self.url:
            self._request("/api/tags", self._listed)
        else:
            self._finish("", "Ollama requires a loopback URL in Settings.")

    def cancel(self):
        self.cancelled = True
        if self.reply is not None and not self.pulling:
            self.reply.abort()

    def _finish(self, text, message):
        self._release_pull()
        if not self.cancelled:
            self.complete(text, message)
        self.deleteLater()

    def _request(self, path, handle, payload=None):
        request = QNetworkRequest(QUrl(self.url + path))
        request.setAttribute(QNetworkRequest.Attribute.RedirectPolicyAttribute,
                             QNetworkRequest.RedirectPolicy.ManualRedirectPolicy)
        request.setTransferTimeout(120_000 if payload is not None else 5_000)
        if payload is None:
            reply = self.network.get(request)
        else:
            request.setHeader(QNetworkRequest.KnownHeaders.ContentTypeHeader, "application/json")
            reply = self.network.post(request, json.dumps(payload).encode())
        self.reply = reply
        if path == "/api/pull":
            reply.readyRead.connect(self._read_progress)

        def finished():
            self.reply = None
            reply.deleteLater()
            if self.cancelled:
                self._finish("", "")
                return
            code = reply.attribute(QNetworkRequest.Attribute.HttpStatusCodeAttribute)
            if reply.error() != QNetworkReply.NetworkError.NoError or code != 200:
                if path == "/api/tags" and code is None:
                    self._finish("", "Start Ollama (ollama serve), or install it from https://ollama.com/download.")
                else:
                    self._finish("", f"Ollama {path} failed ({code or reply.errorString()}).")
                return
            try:
                handle(bytes(reply.readAll()))
            except (ValueError, TypeError, AttributeError, KeyError):
                self._finish("", f"Ollama returned an invalid response for {path}.")

        reply.finished.connect(finished)

    def _listed(self, data):
        models = json.loads(data)["models"]
        if not isinstance(models, list):
            raise ValueError("invalid model list")
        for item in models:
            if item.get("model", item.get("name")) != MODEL:
                continue
            if item.get("remote_host") or item.get("remote_model"):
                self._finish("", "The selected Ollama model is a cloud alias. A local model is required.")
                return
            self._request("/api/chat", self._translated, {
                "model": MODEL, "stream": False,
                "messages": [{"role": "user", "content": self.content}],
            })
            return
        if self.pulling:
            self._finish("", "Ollama did not list the downloaded model.")
        elif self.approved:
            if self.pull_key in Translation.active_pulls:
                self._finish("", "Ollama is already downloading the model. Retry when it finishes.")
                return
            Translation.active_pulls[self.pull_key] = self
            self.pulling = True
            self.pull_buffer = b""
            self.pull_success = False
            self.pull_error = ""
            self.progress("Downloading model…")
            self._request("/api/pull", self._pulled, {"model": MODEL, "stream": True})
        elif self.consent() and not self.cancelled:
            self.approved = True
            self._request("/api/tags", self._listed)
        else:
            self._finish("", "Model download cancelled.")

    def _read_progress(self):
        self._consume_progress(bytes(self.reply.readAll()))

    def _consume_progress(self, data):
        lines = (self.pull_buffer + data).split(b"\n")
        self.pull_buffer = lines.pop()
        if self.cancelled:
            return
        for line in lines:
            if not line.strip():
                continue
            try:
                event = json.loads(line)
                status = event.get("status", "")
                self.pull_error = self.pull_error or str(event.get("error") or "")
                self.pull_success = self.pull_success or status == "success"
                total, completed = event.get("total"), event.get("completed")
                if isinstance(total, int) and total > 0 and isinstance(completed, int):
                    self.progress(f"Downloading model… {completed * 100 // total}%")
                elif status:
                    self.progress(f"Ollama: {status}")
            except (ValueError, AttributeError):
                self.pull_error = "Invalid download progress."

    def _pulled(self, data):
        self._consume_progress(data + b"\n")
        if self.pull_error or not self.pull_success:
            self._finish("", self.pull_error or "Ollama did not complete the download.")
        else:
            self.progress("Checking downloaded model…")
            self._request("/api/tags", self._listed)

    def _translated(self, data):
        text = json.loads(data)["message"]["content"].strip()
        self._finish(text, "" if text else "Ollama returned an empty translation.")
