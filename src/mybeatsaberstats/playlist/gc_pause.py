"""表の描画中と裏での読み込み中に、ガベージコレクション（GC）が裏のスレッドで動かないようにする。

GC は、オブジェクトを多く作ったスレッドでその場で動く。
裏のスレッドで JSON を読んでいる間に動くと、画面側のスレッドが作りかけている Qt の部品
（QTableWidgetItem など）に触れ、アクセス違反でアプリごと終了することがある。
そのため、その間は GC を止めておき、終わってから画面側のスレッドで再開する。
"""
from __future__ import annotations

import gc
from typing import Callable, List, Optional

from PySide6.QtCore import QCoreApplication, QTimer
from shiboken6 import isValid

_CHECK_INTERVAL_MS = 100

_active: List[Callable[[], bool]] = []
_timer: Optional[QTimer] = None


def pause_while(is_active: Callable[[], bool]) -> None:
    """is_active() が False を返すまで GC を止める。画面側のスレッドから呼ぶ。"""
    global _timer
    app = QCoreApplication.instance()
    if app is None or (not _active and not gc.isenabled()):
        return  # 再開できない、またはほかの処理が GC を止めている
    if _timer is None or not isValid(_timer):
        _timer = QTimer(app)
        _timer.setInterval(_CHECK_INTERVAL_MS)
        _timer.timeout.connect(_resume_if_idle)
    _active.append(is_active)
    gc.disable()
    _timer.start()


def _resume_if_idle() -> None:
    _active[:] = [is_active for is_active in _active if is_active()]
    if _active:
        return
    if _timer is not None:
        _timer.stop()
    # 溜まった分をここ（画面側のスレッド）で片付けてから戻す。先に戻すと、次に動くスレッドを選べない
    gc.collect(0)
    gc.enable()
