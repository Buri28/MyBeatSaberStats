import hashlib
import importlib.util
import io
import json
from pathlib import Path
from zipfile import ZipFile

import pytest


@pytest.fixture
def helper(tmp_path, monkeypatch):
    path = Path(__file__).resolve().parents[1] / "resources/tinyhonyakurouter_setup.py"
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.delenv("TINYHONYAKUROUTER_PORT", raising=False)
    spec = importlib.util.spec_from_file_location("tinyhonyakurouter_setup", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def exe_zip(path, extra=None):
    """A Windows-version ZIP like build-release.ps1 makes (the exe, its bergamot folder and documents)."""
    with ZipFile(path, "w") as package:
        package.writestr("TinyHonyakuRouter.exe", "exe")
        package.writestr("bergamot/host.html", "<html>")
        package.writestr("bergamot/bergamot-translator-worker.wasm", "wasm")
        package.writestr("LICENSE", "MIT")
        for name, body in (extra or {}).items():
            package.writestr(name, body)
    return path


def use_local_zip(helper, monkeypatch, archive):
    monkeypatch.setenv("TINYHONYAKUROUTER_RELEASE_ZIP", str(archive))
    monkeypatch.setattr(helper, "LOCAL_SHA256", {hashlib.sha256(archive.read_bytes()).hexdigest()})


def test_consent_precedes_fetch_and_unverified_archive_is_rejected(helper, tmp_path, monkeypatch):
    archive = exe_zip(tmp_path / "release.zip")
    monkeypatch.setenv("TINYHONYAKUROUTER_RELEASE_ZIP", str(archive))
    with monkeypatch.context() as patch:
        patch.setattr(helper, "urlopen", lambda *_a, **_k: pytest.fail("download before consent"))
        assert not helper.install(lambda message: False)
    with pytest.raises(ValueError, match="integrity"):
        helper.install(lambda message: True)
    assert not helper.APP.exists()
    monkeypatch.setattr(helper, "LOCAL_SHA256", {hashlib.sha256(archive.read_bytes()).hexdigest()})
    assert helper.install(lambda message: archive.name in message and message.splitlines()[2] == "0.0 MB")
    assert (helper.APP / "TinyHonyakuRouter.exe").is_file()
    assert (helper.APP / "bergamot" / "host.html").is_file()


def test_shipped_local_digest_is_a_sha256(helper):
    """The local-ZIP digest is the Windows ZIP of the version in LOCAL_VERSION (build-release.ps1 prints it)."""
    assert len(helper.LOCAL_SHA256) == 1
    assert all(len(d) == 64 and int(d, 16) >= 0 for d in helper.LOCAL_SHA256)
    assert helper.ASSET.fullmatch(f"Windows-TinyHonyakuRouter-{helper.LOCAL_VERSION}.zip")


@pytest.mark.parametrize("entries", [
    {"TinyHonyakuRouter-0.1.0/README.md": "# source ZIP"},  # the source ZIP GitHub makes
    {"TinyHonyakuRouter.exe": "pyinstaller", "_internal/python314.dll": ""},  # the old Python-built Windows ZIP
])
def test_zip_without_the_exe_version_is_rejected(helper, tmp_path, monkeypatch, entries):
    archive = tmp_path / "release.zip"
    with ZipFile(archive, "w") as package:
        for name, body in entries.items():
            package.writestr(name, body)
    use_local_zip(helper, monkeypatch, archive)
    with pytest.raises(ValueError, match="not the Windows version"):
        helper.install(lambda message: True)
    assert not helper.APP.exists()


@pytest.mark.parametrize("approve", [False, True])
def test_release_metadata_before_body(helper, tmp_path, monkeypatch, approve):
    body = exe_zip(tmp_path / "body.zip").read_bytes()
    # This is mock metadata. The handler below owns all requests, including the ZIP.
    source = "https://github.com/Buri28/TinyHonyakuRouter/releases/download/v0.2.0/Windows-TinyHonyakuRouter-0.2.0.zip"
    metadata = {"assets": [{"name": "Windows-TinyHonyakuRouter-0.2.0.zip", "browser_download_url": source,
                            "size": len(body), "digest": "sha256:" + hashlib.sha256(body).hexdigest()}]}
    calls = []
    monkeypatch.delenv("TINYHONYAKUROUTER_RELEASE_ZIP", raising=False)

    def request(url, **kwargs):
        calls.append(url)
        if url == helper.API:
            return io.BytesIO(json.dumps(metadata).encode())
        assert url == source and approve
        return io.BytesIO(body)

    monkeypatch.setattr(helper, "urlopen", request)
    def confirm(message):
        assert message.splitlines()[1:3] == [source, "0.0 MB"]
        assert calls == [helper.API]
        return approve

    assert bool(helper.install(confirm)) == approve
    assert calls == ([helper.API, source] if approve else [helper.API])


@pytest.mark.parametrize("approve", [False, True])
def test_model_consent(helper, monkeypatch, approve):
    requests = []
    def request(url, **kwargs):
        if isinstance(url, str):
            assert url == "http://127.0.0.1:8766/engines"
            return io.BytesIO(json.dumps({"engines": {"ollama": [{
                "available": False, "model": "translategemma:4b", "error": "Model is not installed"
            }]}}).encode())
        requests.append((url.full_url, json.loads(url.data)))
        return io.BytesIO(b'{"status":"success"}\n')
    monkeypatch.setattr(helper, "urlopen", request)
    def confirm(message):
        assert "translategemma:4b" in message and "3.3 GB" in message
        return approve
    assert helper.prepare_model(confirm, "ja") == (0 if approve else 2)
    assert requests == ([("http://127.0.0.1:11434/api/pull", {"model": "translategemma:4b", "stream": True})]
                        if approve else [])


@pytest.mark.parametrize("service, ok", [("tinyhonyakurouter", True), ("other", False)])
def test_ready_accepts_only_tinyhonyakurouter(helper, monkeypatch, service, ok):
    monkeypatch.setattr(helper, "urlopen", lambda *_a, **_k: io.BytesIO(json.dumps({"ok": True, "service": service}).encode()))
    assert helper.ready() is ok


def test_release_picks_the_windows_zip(helper, monkeypatch):
    """リリースの中から Windows 版（exe）の ZIP を選ぶ。ソース版・OPUS-MT の追加部品・ほかのアプリの ZIP は選ばない。"""
    monkeypatch.delenv("TINYHONYAKUROUTER_RELEASE_ZIP", raising=False)
    digest = "sha256:" + "0" * 64
    base = "https://github.com/Buri28/"
    def asset(repository, name, size=1):
        return {"name": name, "browser_download_url": f"{base}{repository}/releases/download/v0.2.0/{name}",
                "size": size, "digest": digest}
    assets = [
        asset("OtherApp", "Windows-OtherApp-0.2.0.zip"),
        asset("TinyHonyakuRouter", "TinyHonyakuRouter-0.2.0.zip"),
        asset("TinyHonyakuRouter", "TinyHonyakuRouter-OPUS-MT-win-x64-v1.zip"),
        asset("OtherApp", "Windows-TinyHonyakuRouter-0.2.0.zip"),  # another repository
        asset("TinyHonyakuRouter", "Windows-TinyHonyakuRouter-0.2.0.zip", 2),
    ]
    assert helper.API == "https://api.github.com/repos/Buri28/TinyHonyakuRouter/releases/latest"
    monkeypatch.setattr(helper, "urlopen", lambda *_a, **_k: io.BytesIO(json.dumps({"assets": assets}).encode()))
    url, size, digests = helper.release(lambda error: None)
    assert url == base + "TinyHonyakuRouter/releases/download/v0.2.0/Windows-TinyHonyakuRouter-0.2.0.zip"
    assert size == 2 and digests == {"0" * 64}
    monkeypatch.setattr(helper, "urlopen", lambda *_a, **_k: io.BytesIO(json.dumps({"assets": assets[:4]}).encode()))
    with pytest.raises(ValueError, match="Windows ZIP"):
        helper.release(lambda error: None)


def test_no_node_or_bergamot_download(helper, tmp_path, monkeypatch):
    """exe 版は Bergamot を ZIP に持つので、Node.js・Bergamot を取得しない（確認画面にも出さない）。"""
    use_local_zip(helper, monkeypatch, exe_zip(tmp_path / "release.zip"))
    calls = []
    real = helper.urlopen
    monkeypatch.setattr(helper, "urlopen", lambda url, **kwargs: calls.append(url) or real(url, **kwargs))
    prompts = []
    assert helper.install(lambda message: prompts.append(message) or True)
    assert calls == [(tmp_path / "release.zip").resolve().as_uri()]
    assert "Node.js" not in prompts[0] and "Bergamot" not in prompts[0]
    for name in ("add_runtime", "ensure_runtime", "runtime_missing", "NODE_ZIP", "BERGAMOT"):
        assert not hasattr(helper, name)


class _Process:
    def __init__(self, code=None):
        self.code = code

    def poll(self):
        return self.code


class _Exe:
    """Records TinyHonyakuRouter.exe calls: --setup-startup (subprocess.run) and the start (Popen)."""

    def __init__(self, helper, monkeypatch, code=0, out="registered\n", err=""):
        self.runs, self.starts = [], []
        def run(args, **kwargs):
            self.runs.append((args, kwargs))
            return type("Result", (), {"returncode": code, "stdout": out, "stderr": err})()
        def popen(args, **kwargs):
            self.starts.append((args, kwargs))
            return _Process()
        monkeypatch.setattr(helper.subprocess, "run", run)
        monkeypatch.setattr(helper.subprocess, "Popen", popen)
        states = iter([False, True])  # not running before setup; running after the start
        monkeypatch.setattr(helper, "ready", lambda: next(states))


def test_first_install_registers_startup_with_the_exe_and_starts_it(helper, tmp_path, monkeypatch):
    use_local_zip(helper, monkeypatch, exe_zip(tmp_path / "release.zip"))
    exe = _Exe(helper, monkeypatch)
    prompts = []
    assert helper.setup(lambda message: prompts.append(message) or True) == 0
    assert "Windows sign-in" in prompts[0]
    path = str(helper.APP / "TinyHonyakuRouter.exe")
    assert [args for args, _ in exe.runs] == [[path, "--setup-startup"]]
    assert exe.runs[0][1]["cwd"] == helper.APP and exe.runs[0][1]["timeout"] > 0
    assert [args for args, _ in exe.starts] == [[path, "--startup"]]
    assert exe.starts[0][1]["cwd"] == helper.APP


def test_installed_exe_is_started_without_installing_or_startup(helper, tmp_path, monkeypatch):
    """導入済み（app\\TinyHonyakuRouter.exe）なら起動だけ行い、自動起動の登録には触れない。"""
    helper.APP.mkdir(parents=True)
    (helper.APP / "TinyHonyakuRouter.exe").write_text("exe")
    monkeypatch.setattr(helper, "install", lambda *a, **k: pytest.fail("installed again"))
    exe = _Exe(helper, monkeypatch)
    assert helper.setup(lambda message: pytest.fail("asked")) == 0
    assert exe.runs == [] and [args[1:] for args, _ in exe.starts] == [["--startup"]]


def test_running_app_is_left_alone(helper, monkeypatch):
    monkeypatch.setattr(helper, "ready", lambda: True)
    monkeypatch.setattr(helper.subprocess, "Popen", lambda *a, **k: pytest.fail("started"))
    assert helper.setup(lambda message: pytest.fail("asked")) == 0


@pytest.mark.parametrize("code, err, expected", [
    (6, "register failed", "register failed"),
    (7, "settings.json locked", "was turned on, but this could not be recorded"),
])
def test_startup_failure_does_not_stop_setup(helper, tmp_path, monkeypatch, code, err, expected):
    use_local_zip(helper, monkeypatch, exe_zip(tmp_path / "release.zip"))
    exe = _Exe(helper, monkeypatch, code=code, out="", err=err)
    warnings = []
    assert helper.setup(lambda message: True, warnings.append) == 0
    assert len(warnings) == 1 and expected in warnings[0] and err in warnings[0]
    assert len(exe.starts) == 1


def test_declined_install_returns_2(helper, tmp_path, monkeypatch):
    use_local_zip(helper, monkeypatch, exe_zip(tmp_path / "release.zip"))
    exe = _Exe(helper, monkeypatch)
    assert helper.setup(lambda message: False) == 2
    assert exe.runs == [] and exe.starts == [] and not helper.APP.exists()


def test_exe_that_exits_reports_the_port(helper, tmp_path, monkeypatch):
    helper.APP.mkdir(parents=True)
    (helper.APP / "TinyHonyakuRouter.exe").write_text("exe")
    monkeypatch.setattr(helper, "ready", lambda: False)
    monkeypatch.setattr(helper.subprocess, "Popen", lambda *a, **k: _Process(1))
    with pytest.raises(RuntimeError, match="port 8766") as error:
        helper.setup(lambda message: True)
    assert "Python" not in str(error.value)


def test_app_folder_without_the_exe_is_left_alone(helper, tmp_path, monkeypatch):
    """app があるのに exe が無いとき（この導入処理が作ったものではない）は、確認画面もダウンロードも出さず、
    中身を移したり消したりせずに止める。"""
    helper.APP.mkdir(parents=True)
    (helper.APP / "kept.txt").write_text("kept")
    use_local_zip(helper, monkeypatch, exe_zip(tmp_path / "release.zip"))
    exe = _Exe(helper, monkeypatch)
    monkeypatch.setattr(helper, "urlopen", lambda *_a, **_k: pytest.fail("downloaded"))
    with pytest.raises(OSError, match="has no TinyHonyakuRouter.exe"):
        helper.setup(lambda message: pytest.fail("asked"), lambda message: pytest.fail("warned instead of stopping"))
    assert sorted(path.name for path in helper.APP.iterdir()) == ["kept.txt"]
    assert sorted(path.name for path in helper.ROOT.iterdir()) == ["app"]  # nothing moved aside
    assert exe.runs == [] and exe.starts == []


def test_app_made_during_the_download_is_left_alone(helper, tmp_path, monkeypatch):
    """確認の後に exe の無い app ができたときも、展開したものを置かずに止める（一時フォルダーは残さない）。"""
    use_local_zip(helper, monkeypatch, exe_zip(tmp_path / "release.zip"))

    def confirm(message):
        helper.APP.mkdir(parents=True)
        (helper.APP / "kept.txt").write_text("kept")
        return True

    with pytest.raises(OSError, match="has no TinyHonyakuRouter.exe"):
        helper.install(confirm)
    assert sorted(path.name for path in helper.APP.iterdir()) == ["kept.txt"]
    assert sorted(path.name for path in helper.ROOT.iterdir()) == ["app"]


def test_failed_rename_leaves_no_app(helper, tmp_path, monkeypatch):
    use_local_zip(helper, monkeypatch, exe_zip(tmp_path / "release.zip"))
    rename = Path.rename

    def failing(self, target):
        if Path(target) == helper.APP:
            raise PermissionError("in use")
        return rename(self, target)

    monkeypatch.setattr(Path, "rename", failing)
    with pytest.raises(PermissionError):
        helper.install(lambda message: True)
    assert not helper.APP.exists() and list(helper.ROOT.iterdir()) == []


def test_setup_label_finds_only_the_exe(tmp_path, monkeypatch):
    from mybeatsaberstats import tinyhonyakurouter_client as client
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    app = tmp_path / "TinyHonyakuRouter/app"
    app.mkdir(parents=True)
    (app / "README.md").write_text("")
    assert client.setup_label()[0] == "Install TinyHonyakuRouter"
    (app / "TinyHonyakuRouter.exe").write_text("")
    assert client.setup_label()[0] == "Start TinyHonyakuRouter"



@pytest.mark.parametrize("language, question, description", [
    ("en", "Install TinyHonyakuRouter?", "TinyHonyakuRouter runs on this PC"),
    ("ja", "TinyHonyakuRouter を導入しますか？", "この PC 上（127.0.0.1）で動く翻訳ハブ"),
])
def test_install_prompt_language(helper, monkeypatch, language, question, description):
    """導入の確認画面を指定言語で表示し、容量は小数点以下1桁の MB で示す。"""
    monkeypatch.setattr(helper, "release", lambda _: ("release.zip", 3_266_959, set()))
    monkeypatch.setattr(helper, "LANGUAGE", language)
    prompts = []
    assert not helper.install(lambda message: prompts.append(message) or False)
    assert prompts[0].splitlines()[:3] == [question, "release.zip", "3.3 MB"]
    intro = helper.ui(*helper.DESCRIPTION).splitlines()
    assert len(intro) == (2 if language == "ja" else 3) and description in intro[0]
    assert all(line.endswith("。" if language == "ja" else ".") for line in intro)
    assert len(helper.startup_note().strip().splitlines()) == 3
    assert ("サインイン" in prompts[0]) == (language == "ja")


@pytest.mark.parametrize("args, expected", [
    ([], ("en", None)), (["ja"], ("en", "ja")), (["--ui=ja"], ("ja", None)),
    (["--ui=ja", "en"], ("ja", "en")), (["--ui=fr", "ja"], ("en", "ja")),
])
def test_parse_args(helper, args, expected):
    assert helper.parse_args(args) == expected


@pytest.fixture(scope="module")
def tk_root():
    """Tk はテストのファイルごとに1回だけ作る（pytest の出力の取り込み中に作り直すと、まれに Tk の初期化が失敗した）。"""
    import tkinter

    root = tkinter.Tk()
    root.withdraw()
    yield root
    root.destroy()


@pytest.mark.parametrize("language", ["en", "ja"])
def test_install_window_shows_description_and_opens_repository(helper, monkeypatch, language, tk_root):
    """確認画面に説明文とリポジトリのリンクがあり、リンクは GitHub のリポジトリのページを開く（ブラウザは開かない）。"""
    monkeypatch.setattr(helper, "LANGUAGE", language)
    assert helper.REPOSITORY_PAGE == "https://github.com/Buri28/TinyHonyakuRouter"
    root = tk_root
    opened, results = [], []
    source = ("https://github.com/Buri28/TinyHonyakuRouter/releases/download/v0.1.0/"
              "Windows-TinyHonyakuRouter-0.1.0.zip")
    question = helper.ui("Install TinyHonyakuRouter?", "TinyHonyakuRouter を導入しますか？")
    message = f"{question}\n{source}\n3.3 MB\nfolder"
    dialog = helper.install_window(root, message, results.append, opened.append, show=False)
    description = dialog.nametowidget("!frame.description").cget("text")
    assert description.replace(chr(10), "").replace(" ", "") == helper.ui(*helper.DESCRIPTION).replace(chr(10), "").replace(" ", "")
    for sentence in helper.ui(*helper.DESCRIPTION).splitlines():
        assert any(sentence.startswith(line) for line in description.splitlines() if line)
    assert dialog.nametowidget("!frame.details").cget("text").splitlines()[:2] == [source, "3.3 MB"]
    link = dialog.nametowidget("!frame.!frame.repository_link")
    assert link.cget("text") == helper.REPOSITORY_PAGE
    assert {"<Button-1>", "<Key-Return>", "<Key-space>"} <= set(link.bind())  # クリックとキーで開く
    dialog.open_repository()  # リンクに割り当てた処理（ブラウザの代わりに記録する）
    assert opened == [helper.REPOSITORY_PAGE] and results == []  # リンクでは導入も閉じもしない
    dialog.nametowidget("!frame.!frame2.cancel_button").invoke()
    assert results == [False]
    results.clear()
    helper.install_window(root, message, results.append, opened.append, show=False) \
        .nametowidget("!frame.!frame2.install_button").invoke()
    assert results == [True]


@pytest.mark.parametrize("language", ["en", "ja"])
def test_setup_passes_ui_language(monkeypatch, language):
    from mybeatsaberstats import tinyhonyakurouter_client as client, tooltips

    monkeypatch.setattr(tooltips, "_language", language)
    args = client.setup_arguments("ja")
    assert args[0] == "-3" and args[1].endswith("tinyhonyakurouter_setup.py")
    assert args[2:] == [f"--ui={language}", "ja"]
    assert client.setup_arguments(None)[2:] == [f"--ui={language}"]


def test_wrap_text_breaks_japanese_between_characters_and_keeps_words(helper):
    """日本語は文字の間で折り返し、英単語・パス・URL は途中で切らない。行頭に「。」などを置かない。"""
    measure = len  # 1 文字 = 1 ピクセルとして測る
    lines = helper.wrap_text("TinyHonyakuRouter は Windows へのサインイン時に起動します。", measure, 24).splitlines()
    assert lines == ["TinyHonyakuRouter は", "Windows へのサインイン時に起動します。"]
    assert helper.wrap_text("かきくけこさしすせそ", measure, 4).splitlines() == ["かきくけ", "こさしす", "せそ"]
    assert helper.wrap_text("あいうえお。", measure, 5) == "あいうえお。"  # 「。」は行頭に送らない
    assert helper.wrap_text("Install it now", measure, 9).splitlines() == ["Install", "it now"]
    path = "C:/Users/someone/AppData/Local/TinyHonyakuRouter/app"
    wrapped = helper.wrap_text(path, measure, 20).splitlines()
    assert "".join(wrapped) == path and all(len(line) <= 20 for line in wrapped)  # 長いパスは切っても欠けない
    assert helper.wrap_text("a" + chr(10) * 2 + "b", measure, 10).split(chr(10)) == ["a", "", "b"]  # 改行はそのまま


def test_wrap_text_line_rules(helper):
    """行頭に置けない文字は1文字だけ前の行にはみ出させ、行末の「（」は次の行へ送り、長い URL は「/」「.」の後で切る。"""
    measure = len
    lines = helper.wrap_text("ああああ。。。。", measure, 4).splitlines()
    assert "".join(lines) == "ああああ。。。。" and all(len(line) <= 5 for line in lines)
    assert helper.wrap_text("あいう（えお）", measure, 4).splitlines() == ["あいう", "（えお）"]
    url = "https://example.com/TinyHonyakuRouter-0.1.0.zip"
    lines = helper.wrap_text(url, measure, 30).splitlines()
    assert "".join(lines) == url and lines[0].endswith("/") and all(len(line) <= 30 for line in lines)


@pytest.mark.parametrize("close", ["escape", "window"])
def test_install_window_escape_and_close_cancel_once(helper, tk_root, close):
    """Esc とウィンドウを閉じる操作はキャンセルで、結果は1回だけ返る。"""
    results = []
    dialog = helper.install_window(tk_root, "Install?\ndetails", results.append, lambda url: None, show=False)
    if close == "escape":
        # 隠したウィンドウにはキー入力を送れないので、Esc に割り当てた処理をそのまま実行する
        import re
        dialog.tk.eval(re.sub(r"%\S", "0", dialog.bind("<Escape>")))
    else:
        tk_root.tk.call(dialog.protocol("WM_DELETE_WINDOW"))
    assert results == [False]
    assert not dialog.winfo_exists()

