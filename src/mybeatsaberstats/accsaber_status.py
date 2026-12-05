"""Snapshot-local acquisition status; never infer history from current settings."""

_WARNING_EN = {
    "AccSaber XP: 未取得。": "AccSaber XP: Not fetched.",
    "AccSaber Milestones: 未取得。": "AccSaber Milestones: Not fetched.",
    "AccSaber: プレイヤーIDがないため取得できません。": "AccSaber: Cannot fetch without a player ID.",
    **{f"AccSaber Skill Level {category}: 未取得。": f"AccSaber Skill Level {category}: Not fetched."
       for category in ("overall", "true", "standard", "tech")},
}


def tooltip_errors(snap, *, english=False):
    """Translate known warnings from old snapshots and keep diagnostic details as stored."""
    errors = getattr(snap, "accsaber_fetch_errors", []) or []
    return [_WARNING_EN.get(error, error) for error in errors] if english else errors


def status_text(snap, *, english=False):
    status = getattr(snap, "accsaber_fetch_status", None)
    labels = {
        "ok": ("Fetched", "取得済み"),
        "skipped": ("Fetching disabled", "取得OFF"),
        "missing_id": ("Cannot fetch (missing ID)", "取得不可（IDなし）"),
        "failed": ("Fetch failed", "取得失敗"),
        "partial": ("Partially fetched", "一部未取得"),
        "not_registered": ("Not registered", "未登録"),
    }
    if status in labels:
        return labels[status][0 if english else 1]
    if any(getattr(snap, f"accsaber_reloaded_{cat}_ap", None) is not None
           for cat in ("overall", "true", "standard", "tech")):
        return "Saved data" if english else "保存済みデータ"
    return "Not fetched (older snapshot, no reason recorded)" if english else "未取得（旧スナップショット・理由の記録なし）"
