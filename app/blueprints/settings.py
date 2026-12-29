"""Settings (theme, goals, reminders, preferences) and notification center."""
from flask import Blueprint, flash, g, jsonify, redirect, render_template, request, url_for

from ..db import Pagination, fetch_all, fetch_one, update
from ..security import clean_str, login_required, normalize_enum, parse_int
from ..services.analytics import get_user_settings

bp = Blueprint("settings", __name__, url_prefix="/settings")

THEMES = ("light", "dark", "system")
DEFAULT_NOTES = ("short", "detailed", "topic_wise", "definitions", "key_points", "exam_prep")


def _parse_time_str(val, default="18:00:00"):
    if not val:
        return default
    s = str(val).strip()
    for fmt in ("%H:%M", "%H:%M:%S"):
        try:
            from datetime import datetime

            return datetime.strptime(s, fmt).time().strftime("%H:%M:%S")
        except ValueError:
            continue
    return default


@bp.get("/")
@login_required
def index():
    settings = get_user_settings(g.user["id"])
    return render_template("settings/index.html", settings=settings)


@bp.post("/update")
@login_required
def update_settings():
    current = get_user_settings(g.user["id"])
    theme = normalize_enum(request.form.get("theme"), THEMES, current["theme"])
    daily_goal = parse_int(request.form.get("daily_goal_minutes"), int(current["daily_goal_minutes"]), min_val=15, max_val=1440)
    task_goal = parse_int(request.form.get("daily_task_goal"), int(current["daily_task_goal"]), min_val=1, max_val=50)
    quiz_default = parse_int(request.form.get("default_quiz_questions"), int(current["default_quiz_questions"]), min_val=1, max_val=25)
    notes_default = normalize_enum(request.form.get("default_notes_type"), DEFAULT_NOTES, current["default_notes_type"])

    # Checkbox handling: supports standard HTML form checkboxes (absent = 0) as well as explicit value="0"
    def checkbox(name):
        if name in request.form:
            return 1 if request.form.get(name) in ("1", "on", "true", "yes") else 0
        return 0

    email_notifications = checkbox("email_notifications")
    study_reminders = checkbox("study_reminders")
    weekly_summary = checkbox("weekly_summary")
    reminder_time = _parse_time_str(request.form.get("reminder_time"), str(current["reminder_time"] or "18:00:00"))

    update(
        """UPDATE user_settings SET
             theme = %s, daily_goal_minutes = %s, daily_task_goal = %s,
             default_quiz_questions = %s, default_notes_type = %s,
             email_notifications = %s, study_reminders = %s,
             reminder_time = %s, weekly_summary = %s
           WHERE user_id = %s""",
        (
            theme, daily_goal, task_goal, quiz_default, notes_default,
            email_notifications, study_reminders, reminder_time, weekly_summary, g.user["id"],
        ),
    )
    if request.is_json or request.headers.get("X-Requested-With") == "XMLHttpRequest":
        return jsonify({"ok": True, "theme": theme, "message": "Settings saved."})
    flash("Your preferences have been saved.", "success")
    return redirect(url_for("settings.index"))


@bp.post("/api/theme")
@login_required
def api_theme():
    data = request.get_json(silent=True) or request.form
    theme = normalize_enum(data.get("theme"), THEMES, "light")
    get_user_settings(g.user["id"])
    update("UPDATE user_settings SET theme = %s WHERE user_id = %s", (theme, g.user["id"]))
    return jsonify({"ok": True, "theme": theme})


@bp.get("/notifications")
@login_required
def notifications():
    page = parse_int(request.args.get("page"), 1, min_val=1)
    filter_mode = request.args.get("filter", "all")
    where = ["user_id = %s"]
    params = [g.user["id"]]
    if filter_mode == "unread":
        where.append("is_read = 0")
    elif filter_mode in ("reminder", "quiz", "exam", "system", "info"):
        where.append("type = %s")
        params.append(filter_mode)

    total = int(fetch_one(f"SELECT COUNT(*) AS c FROM notifications WHERE {' AND '.join(where)}", params)["c"])
    pagination = Pagination(page, 15, total)
    items = fetch_all(
        f"SELECT * FROM notifications WHERE {' AND '.join(where)} ORDER BY id DESC LIMIT %s OFFSET %s",
        [*params, pagination.per_page, pagination.offset],
    )
    return render_template(
        "settings/notifications.html",
        notifications=items,
        pagination=pagination,
        filter_mode=filter_mode,
    )


@bp.post("/notifications/<int:notif_id>/read")
@login_required
def mark_notification_read(notif_id):
    row = fetch_one("SELECT id, link_url FROM notifications WHERE id = %s AND user_id = %s", (notif_id, g.user["id"]))
    if row:
        update("UPDATE notifications SET is_read = 1 WHERE id = %s AND user_id = %s", (notif_id, g.user["id"]))
    if request.headers.get("X-Requested-With") == "XMLHttpRequest" or request.is_json:
        return jsonify({"ok": True})
    if row and row["link_url"] and row["link_url"].startswith("/") and not row["link_url"].startswith("//"):
        return redirect(row["link_url"])
    return redirect(url_for("settings.notifications"))


@bp.post("/notifications/read-all")
@login_required
def mark_all_notifications_read():
    update("UPDATE notifications SET is_read = 1 WHERE user_id = %s", (g.user["id"],))
    if request.headers.get("X-Requested-With") == "XMLHttpRequest" or request.is_json:
        return jsonify({"ok": True})
    flash("All notifications marked as read.", "success")
    return redirect(url_for("settings.notifications"))


@bp.post("/notifications/<int:notif_id>/delete")
@login_required
def delete_notification(notif_id):
    update("DELETE FROM notifications WHERE id = %s AND user_id = %s", (notif_id, g.user["id"]))
    if request.headers.get("X-Requested-With") == "XMLHttpRequest" or request.is_json:
        return jsonify({"ok": True})
    return redirect(url_for("settings.notifications"))


@bp.post("/notifications/clear-all")
@login_required
def clear_notifications():
    update("DELETE FROM notifications WHERE user_id = %s", (g.user["id"],))
    flash("Notification history cleared.", "success")
    return redirect(url_for("settings.notifications"))
