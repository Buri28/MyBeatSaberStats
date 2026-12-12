"""Shared Windows installer for TinyHonyakuRouter (Tiny Honyaku Router): the Windows (exe) version."""
import hashlib
import json
import msvcrt
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
import webbrowser
from tkinter import Tk, filedialog, messagebox
from urllib.request import Request, urlopen
from zipfile import ZipFile


NAME = "TinyHonyakuRouter"
ROOT = Path(os.environ["LOCALAPPDATA"]) / NAME
APP = ROOT / "app"
# The Windows version: one exe with Bergamot (the builtin translator) in the ZIP. No Python or Node.js.
EXE = "TinyHonyakuRouter.exe"
# Files every Windows-version ZIP has (the Python-built Windows ZIP of the same name had no bergamot folder).
EXE_FILES = (EXE, "bergamot/host.html", "bergamot/bergamot-translator-worker.wasm")
REPOSITORY = "Buri28/TinyHonyakuRouter"
API = f"https://api.github.com/repos/{REPOSITORY}/releases/latest"
# The repository page linked from the install prompt (same repository as the download).
REPOSITORY_PAGE = f"https://github.com/{REPOSITORY}"
# The release asset: Windows-TinyHonyakuRouter-<version>.zip (build-release.ps1). Not the source ZIP
# (TinyHonyakuRouter-<version>.zip) or the OPUS-MT add-on (TinyHonyakuRouter-OPUS-MT-win-x64-v1.zip).
ASSET = re.compile(rf"Windows-{NAME}-[0-9][0-9A-Za-z._-]*\.zip")
# A local ZIP chosen when GitHub cannot be reached is accepted only with this SHA-256.
LOCAL_VERSION = "0.1.0"
LOCAL_SHA256 = {"82d49ccd4f6c7fb8fdce37d5f5f3b5d10e5dd488e8f15d27aa91d7f48f1f26b7"}
# What TinyHonyakuRouter answers in "service" of /health.
SERVICE = "tinyhonyakurouter"
# Set in TinyHonyakuRouter's settings.json after this installer turned on start at sign-in once
# (TinyHonyakuRouter.exe --setup-startup writes it). Later installs leave start at sign-in as the user
# set it, even when the user turned it off.
STARTUP_DONE = "startup_registered_by_setup"
# Same as TinyHonyakuRouter (TINYHONYAKUROUTER_PORT is for tests; the exe started here reads it too).
PORT = int(os.environ.get("TINYHONYAKUROUTER_PORT") or 8766)
URL = f"http://127.0.0.1:{PORT}"

# Language of the install prompt: "--ui=ja" from the caller (Stats passes its UI language).
# English otherwise (MapMemo has no language setting; its UI is English).
LANGUAGE = "en"


def ui(english, japanese):
    return japanese if LANGUAGE == "ja" else english


DESCRIPTION = (
    "TinyHonyakuRouter runs on this PC (127.0.0.1).\n"
    "It translates between English and Japanese for apps like MyBeatSaberStats and MapMemo.\n"
    "You choose the translation engine.",
    "TinyHonyakuRouter は、この PC 上（127.0.0.1）で動く翻訳ハブです。\n"
    "MyBeatSaberStats や MapMemo などのアプリで英語と日本語を翻訳します。\n",
)


def startup_note():
    return ui(
        f"\n{NAME} starts at Windows sign-in after the first install.\n"
        "Use the tray menu to turn this off.\n"
        f"If the tray icon is missing, delete {NAME}.lnk in shell:startup.",
        f"\n{NAME} は初回導入後、Windows のサインイン時に起動します。\n"
        "自動起動はトレイのメニューから停止できます。\n"
        f"トレイのアイコンが無い場合は、shell:startup の {NAME}.lnk を削除してください。",
    )


def exe_installed():
    return (APP / EXE).is_file()


def ready():
    try:
        with urlopen(f"{URL}/health", timeout=1) as response:
            data = json.load(response)
            return data.get("service") == SERVICE and data.get("ok") is True
    except (OSError, ValueError, AttributeError):
        return False


def release(choose_archive):
    local = os.environ.get("TINYHONYAKUROUTER_RELEASE_ZIP")
    if not local:
        try:
            with urlopen(API, timeout=15) as response:
                assets = json.load(response)["assets"]
        except OSError as error:
            local = choose_archive(error)
            if not local:
                return None
    if local:
        path = Path(local).resolve()
        return path.as_uri(), path.stat().st_size, LOCAL_SHA256
    for asset in assets:
        url = asset["browser_download_url"]
        digest = asset.get("digest") or ""
        if (ASSET.fullmatch(asset["name"])
                and url.startswith(f"https://github.com/{REPOSITORY}/releases/download/")
                and digest.startswith("sha256:") and len(digest) == 71 and asset["size"] > 0):
            return url, asset["size"], {digest[7:]}
    raise ValueError(f"No {NAME} Windows ZIP with a published SHA-256 digest is available.")


def local_archive(error):
    if not messagebox.askyesno(NAME, f"{API}\n{error}\nSelect a local {NAME} {LOCAL_VERSION} Windows ZIP "
                               f"(Windows-{NAME}-{LOCAL_VERSION}.zip)?", default="no"):
        return None
    return filedialog.askopenfilename(title=f"{NAME} {LOCAL_VERSION}",
                                      filetypes=[(f"{NAME} Windows release", f"Windows-{NAME}-*.zip")])


def install(confirm):
    """Download, check and unpack the Windows version into app.
    Returns True, or False when there is nothing to install or the user declined."""
    asset = release(local_archive)
    if not asset:
        return False
    source, size, digests = asset
    if not confirm(ui(f"Install {NAME}?", f"{NAME} を導入しますか？")
                   + f"\n{source}\n{size / 1_000_000:.1f} MB\n{APP}{startup_note()}"):
        return False
    ROOT.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=ROOT) as temporary:
        stage = Path(temporary)
        archive = stage / f"{NAME}.zip"
        checksum = hashlib.sha256()
        received = 0
        with urlopen(source, timeout=60) as response, archive.open("wb") as output:
            while chunk := response.read(65536):
                received += len(chunk)
                if received > size:
                    raise ValueError(f"{NAME} ZIP exceeds its published size.")
                checksum.update(chunk)
                output.write(chunk)
        if received != size or checksum.hexdigest() not in digests:
            raise ValueError(f"{NAME} ZIP integrity check failed.")
        unpacked = stage / "app"
        with ZipFile(archive) as package:
            if not set(EXE_FILES) <= set(package.namelist()):
                raise ValueError(f"{NAME} ZIP is not the Windows version ({', '.join(EXE_FILES)} are needed).")
            package.extractall(unpacked)
        if APP.exists():
            if exe_installed():  # installed meanwhile (another setup): keep it
                return True
            # This installer puts app in place whole, so an app without the exe is not its own: leave it as it is.
            raise OSError(f"{APP} exists but has no {EXE}. Delete or rename it, then retry.")
        unpacked.rename(APP)
    return True


def enable_startup():
    """Turn on start at sign-in once per user, with TinyHonyakuRouter.exe --setup-startup.
    Returns the exe's result: "registered" or "kept"."""
    result = subprocess.run([str(APP / EXE), "--setup-startup"], cwd=APP, capture_output=True, text=True, encoding="utf-8", errors="replace",
                            timeout=60, creationflags=subprocess.CREATE_NO_WINDOW)
    reason = (result.stderr or "").strip()
    if result.returncode == 7:
        raise RuntimeError(f"Start at sign-in was turned on, but this could not be recorded, "
                           f"so a later install may turn it on again.\n{reason}")
    if result.returncode != 0:
        raise RuntimeError(reason or f"{EXE} --setup-startup exited with code {result.returncode}")
    return (result.stdout or "").strip()


# An English word, a path or a URL stays whole; any other character (Japanese) can be broken before.
_TOKEN = re.compile(r"[\x21-\x7e]+|\s|.")
_NO_LINE_START = set("、。，．）」』】：；！？ーっゃゅょァィゥェォッャュョ")
_NO_LINE_END = set("（「『【")


def wrap_text(text, measure, width):
    """Break text into lines no wider than width pixels (measure(str) -> pixels).
    Tk wraps only at spaces, which breaks Japanese lines at odd places (e.g. after "Windows")."""
    lines = []
    for paragraph in text.split("\n"):
        line = ""
        for token in _TOKEN.findall(paragraph):
            if token.isspace():
                line += token if line else ""
                continue
            if line and measure(line + token) > width:
                # "。" may hang past the edge, but only one: the line itself must still fit.
                if token[0] not in _NO_LINE_START or measure(line) > width:
                    carry = line[-1] if line[-1] in _NO_LINE_END and len(line) > 1 else ""  # "（" goes down
                    lines.append(line[:len(line) - len(carry)].rstrip())
                    line = carry
            while len(token) > 1 and measure(line + token) > width:  # a path longer than a line
                cut = len(token) - 1
                while cut > 1 and measure(line + token[:cut]) > width:
                    cut -= 1
                separator = max(token.rfind(mark, 0, cut) for mark in "/\\-.")
                cut = separator + 1 if separator > 0 else cut  # break after "/" or "." when there is one
                lines.append(line + token[:cut])
                line = ""
                token = token[cut:]
            line += token
        lines.append(line.rstrip())
    return "\n".join(lines)


def install_window(parent, message, done, open_page=webbrowser.open, show=True):
    """Install prompt: the question, a short description, the repository link and the details in message.
    done(True/False) is called once when a button is pressed or the window is closed."""
    import tkinter as tk
    from tkinter import font, ttk
    question, _, details = message.partition("\n")
    dialog = tk.Toplevel(parent, name="install")
    dialog.title(NAME)
    dialog.resizable(False, False)
    frame = ttk.Frame(dialog, padding=16)
    frame.pack(fill="both", expand=True)
    measure = font.nametofont("TkDefaultFont").measure
    source, _, remaining = details.strip("\n").partition("\n")
    wrap = max(520, measure(source))
    details_text = source + "\n" + wrap_text(remaining, measure, wrap) if remaining else source
    ttk.Label(frame, text=question, font=("Segoe UI", 11, "bold")).pack(anchor="w")
    ttk.Label(frame, name="description", text=wrap_text(ui(*DESCRIPTION), measure, wrap),
              justify="left").pack(anchor="w", pady=(8, 0))
    row = ttk.Frame(frame)
    row.pack(anchor="w", pady=(6, 0))
    ttk.Label(row, text=ui("Repository (GitHub): ", "リポジトリ（GitHub）: ")).pack(side="left")
    link = tk.Label(row, name="repository_link", text=REPOSITORY_PAGE, fg="#0066cc", cursor="hand2",
                    font=("Segoe UI", 9, "underline"), takefocus=True)
    link.pack(side="left")
    dialog.open_repository = lambda: open_page(REPOSITORY_PAGE)
    for event in ("<Button-1>", "<Return>", "<space>"):
        link.bind(event, lambda _event: dialog.open_repository())
    ttk.Separator(frame).pack(fill="x", pady=10)
    ttk.Label(frame, name="details", text=details_text,
              justify="left").pack(anchor="w")

    def close(result):
        done(result)
        dialog.destroy()

    buttons = ttk.Frame(frame)
    buttons.pack(anchor="e", pady=(14, 0))
    install_button = ttk.Button(buttons, name="install_button", text=ui("Install", "導入"),
                                command=lambda: close(True))
    cancel_button = ttk.Button(buttons, name="cancel_button", text=ui("Cancel", "キャンセル"),
                               command=lambda: close(False))
    install_button.pack(side="left")
    cancel_button.pack(side="left", padx=(8, 0))
    for button in (install_button, cancel_button):
        button.bind("<Return>", lambda event: event.widget.invoke())
    dialog.protocol("WM_DELETE_WINDOW", lambda: close(False))
    dialog.bind("<Escape>", lambda _event: close(False))
    if not show:  # tests: build the window without showing it or taking focus
        dialog.withdraw()
        return dialog
    dialog.update_idletasks()
    x = (dialog.winfo_screenwidth() - dialog.winfo_reqwidth()) // 2
    y = (dialog.winfo_screenheight() - dialog.winfo_reqheight()) // 3
    dialog.geometry(f"+{max(x, 0)}+{max(y, 0)}")
    dialog.lift()
    # Come to the front over Stats or the game, then behave like a normal window.
    dialog.attributes("-topmost", True)
    dialog.after(500, lambda: dialog.winfo_exists() and dialog.attributes("-topmost", False))
    cancel_button.focus_force()  # like the old prompt, Enter alone does not install
    return dialog


def ask_install(parent, message):
    result = []
    install_window(parent, message, result.append).wait_window()
    return bool(result and result[0])


def start():
    """Start the installed exe in the tray (no window over the caller)."""
    return subprocess.Popen([str(APP / EXE), "--startup"], cwd=APP)


def setup(confirm, warn=lambda message: None):
    if ready():  # TinyHonyakuRouter usually already runs (start at sign-in)
        return 0
    if not exe_installed():
        if APP.exists():  # stop before the prompt and the download (install() checks again after unpacking)
            raise OSError(f"{APP} exists but has no {EXE}. Delete or rename it, then retry.")
        if not install(confirm):
            return 2
        try:
            enable_startup()
        except Exception as error:  # translation still works without start at sign-in
            warn(f"{NAME} was installed, but start at sign-in setup did not finish.\n{error}")
    process = start()
    for _ in range(60):
        if ready():
            return 0
        if process.poll() is not None:
            break
        time.sleep(0.25)
    raise RuntimeError(f"{NAME} did not start. Check port {PORT}.")


def prepare_model(confirm, target):
    with urlopen(f"{URL}/engines", timeout=20) as response:
        catalog = json.load(response)["engines"]
    if any(item["available"] and any(pair[1] == target for pair in item["pairs"])
           for items in catalog.values() for item in items):
        return 0
    model = "translategemma:4b"
    if not any(item["model"] == model and item["error"] == "Model is not installed"
               for item in catalog.get("ollama", [])):
        raise RuntimeError("No translation engine is ready. Start local Ollama, then retry to review "
                           "translategemma:4b (about 3.3 GB) before downloading it.")
    if not confirm(f"Download {model} for {NAME}?\nhttps://ollama.com/library/{model}\nEstimated size: 3.3 GB"):
        return 2
    request = Request("http://127.0.0.1:11434/api/pull",
                      json.dumps({"model": model, "stream": True}).encode(),
                      {"Content-Type": "application/json"})
    with urlopen(request, timeout=180) as response:
        last = {}
        for line in response:
            last = json.loads(line)
            if last.get("error"):
                raise RuntimeError(last["error"])
        if last.get("status") != "success":
            raise RuntimeError("Model download did not complete.")
    return 0


def parse_args(args):
    """[--ui=ja|en] [target]: the language of the install prompt and the translation target to prepare."""
    language, target = "en", None
    for arg in args:
        if arg.startswith("--ui="):
            language = "ja" if arg[5:] == "ja" else "en"
        elif arg in ("en", "ja"):
            target = arg
    return language, target


if __name__ == "__main__":
    LANGUAGE, target = parse_args(sys.argv[1:])
    window = Tk()
    window.withdraw()
    try:
        confirm = lambda prompt: messagebox.askyesno(NAME, prompt, default="no")
        # Both clients can open setup. The OS releases this lock even if the helper exits early.
        with (Path(tempfile.gettempdir()) / f"{NAME}-setup.lock").open("a+b") as lock:
            lock.seek(0)
            try:
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError as error:
                raise RuntimeError(f"Another {NAME} setup is open. Finish it and retry.") from error
            result = setup(lambda message: ask_install(window, message),
                           lambda message: messagebox.showwarning(NAME, message))
            if result == 0 and target:
                result = prepare_model(confirm, target)
        sys.exit(result)
    except Exception as error:
        messagebox.showerror(NAME, f"{error}\nRelease source: {API}\nRetry from Settings.")
        sys.exit(3)
