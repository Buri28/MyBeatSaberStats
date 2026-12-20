"""Stats と比較画面の選択行。履歴自体は展開しない。"""
from dataclasses import dataclass
from datetime import datetime, timezone

from PySide6.QtCore import QSignalBlocker, Qt
from PySide6.QtWidgets import QComboBox

from . import ss_realm as ss
from .snapshot import Snapshot
from .tooltips import ui_text

ROW_ROLE = Qt.ItemDataRole.UserRole + 1


@dataclass(frozen=True)
class Choice:
    index: int
    mode: str | None

    def label(self, snap: Snapshot) -> str:
        if self.mode:
            return ss.LABELS[self.mode]
        if snap.scoresaber_v3_fetch_status == "failed":
            return ui_text("SS fetch failed", "SS取得失敗")
        return ui_text("SS not fetched", "SS未取得")


def _utc(snap: Snapshot) -> datetime:
    try:
        dt = datetime.fromisoformat(snap.taken_at.replace("Z", "+00:00"))
        return dt.astimezone(timezone.utc) if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except (ValueError, AttributeError):
        return datetime.min.replace(tzinfo=timezone.utc)


def choices(snaps: list[Snapshot], mode: str, include: bool) -> list[Choice]:
    rows = []
    for i, snap in enumerate(snaps):
        # 絞り込み前に両方式を判定。共通の ID・総プレイ数は方式の根拠にしない。
        saved = [m for m in ss.MODES if ss.has_snapshot_data(snap, m)]
        if not saved:
            rows.append(Choice(i, None))
        for m in saved:
            if m == mode or (mode == ss.PPV3 and include):
                rows.append(Choice(i, m))
    return sorted(rows, key=lambda r: (_utc(snaps[r.index]), r.mode == ss.PPV3), reverse=True)


def populate(combo: QComboBox, snaps: list[Snapshot], *, preserve=False) -> None:
    previous = combo.currentData(ROW_ROLE) if preserve else None
    mode = ss.load_mode()
    switched = combo.property("ssMode") != mode
    combo.setProperty("ssMode", mode)
    rows = choices(snaps, mode, ss.load_include_ppv2())
    with QSignalBlocker(combo):
        combo.clear()
        for row in rows:
            snap = snaps[row.index]
            dt = _utc(snap)
            stamp = dt.astimezone().strftime("%Y-%m-%d %H:%M:%S") if dt.year > 1 else snap.taken_at
            combo.addItem(f"{stamp}  [{row.label(snap)}]", snap.taken_at)
            combo.setItemData(combo.count() - 1, row, ROW_ROLE)
        if rows:
            # 同じ記録の別方式があれば優先し、対象外なら最新へ移動する。
            index = next((i for i, r in enumerate(rows) if previous and r.index == previous.index), 0)
            combo.setCurrentIndex(rows.index(previous) if not switched and previous in rows else index)
        longest = ui_text("SS not fetched", "SS取得失敗")
        width = combo.fontMetrics().horizontalAdvance(f"2026-12-20 14:08:42  [{longest}]") + 50
        combo.setFixedWidth(max(270, width))
