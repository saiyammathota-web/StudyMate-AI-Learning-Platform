"""JSON endpoints for study-time heartbeats and live notifications."""
from datetime import datetime, timedelta

from flask import Blueprint, g, jsonify, request

from ..db import fetch_all, fetch_one, update
from ..security import login_required, parse_int, safe_next_url
from ..services.analytics import log_study_time

bp = Blueprint("api", __name__, url_prefix="/api")


@bp.post("/heartbeat")
@bp.post("/study-time")
@login_required
def heartbeat():
    data = request.get_json(silent=True) or request.form or {}
    seconds = data.get("seconds")
    if seconds is None and data.get("minutes") is not None:
        try:
            seconds = float(data.get("minutes")) * 60
        except (TypeError, ValueError):
            seconds = 0
    seconds = parse_int(seconds, 30, min_val=1, max_val=300)

    # Throttle runaway clients: max 40 heartbeat inserts per 10 minutes
    recent_cnt = fetch_one(
        "SELECT COUNT(*) AS c FROM study_sessions WHERE user_id = %s AND created_at >= %s",
        (g.user["id"], datetime.now() - timedelta(minutes=10)),
    )
    if recent_cnt and int(recent_cnt["c"] or 0) >= 40:
        return jsonify({"ok": True, "throttled": True}), 200

    activity_type = data.get("activity_type") or data.get("type") or "reading"
    if activity_type not in ("reading", "chat", "quiz", "notes", "planner", "manual"):
        activity_type = "reading"

    doc_id = None
    raw_doc = data.get("document_id")
    if raw_doc not in (None, "", "0"):
        candidate = parse_int(raw_doc, 0)
        if candidate > 0:
            owned = fetch_one("SELECT id FROM documents WHERE id = %s AND user_id = %s", (candidate, g.user["id"]))
            if owned:
                doc_id = candidate

    log_study_time(g.user["id"], seconds, activity_type=activity_type, document_id=doc_id)
    return jsonify({"ok": True, "recorded_seconds": seconds})


@bp.get("/notifications")
@login_required
def notifications_list():
    rows = fetch_all(
        "SELECT id, title, message, type, link_url, is_read, created_at FROM notifications WHERE user_id = %s ORDER BY id DESC LIMIT 8",
        (g.user["id"],),
    )
    count_row = fetch_one("SELECT COUNT(*) AS c FROM notifications WHERE user_id = %s AND is_read = 0", (g.user["id"],))
    items = [
        {**r, "created_at": r["created_at"].strftime("%Y-%m-%d %H:%M") if r["created_at"] else ""}
        for r in rows
    ]
    return jsonify({"ok": True, "unread_count": int(count_row["c"] or 0), "items": items})


@bp.post("/notifications/read-all")
@login_required
def notifications_read_all():
    update("UPDATE notifications SET is_read = 1 WHERE user_id = %s", (g.user["id"],))
    return jsonify({"ok": True})


@bp.post("/notifications/<int:notif_id>/read")
@login_required
def notifications_mark_read(notif_id):
    update("UPDATE notifications SET is_read = 1 WHERE id = %s AND user_id = %s", (notif_id, g.user["id"]))
    return jsonify({"ok": True})
