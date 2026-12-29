"""Study Planner: subjects, exam dates, tasks, daily goals, completion tracking, reminders."""
import re
from datetime import date, datetime, timedelta

from flask import Blueprint, abort, flash, g, jsonify, redirect, render_template, request, url_for

from ..db import fetch_all, fetch_one, insert, update
from ..security import (
    add_notification, clean_str, login_required, normalize_enum, parse_int, record_activity, wants_json,
)
from ..services.analytics import get_user_settings, sync_study_reminders
from ..services.mail_service import send_study_reminder_digest

bp = Blueprint("planner", __name__, url_prefix="/planner")

TASK_TYPES = {"study", "daily_goal", "exam_prep", "revision", "assignment"}
PRIORITIES = {"low", "medium", "high"}
HEX_COLOR_RE = re.compile(r"^#[0-9A-Fa-f]{6}$")


def _parse_date(val, default=None):
    if not val:
        return default
    try:
        return date.fromisoformat(str(val)[:10])
    except ValueError:
        return None


def _parse_time(val):
    if not val:
        return None
    for fmt in ("%H:%M", "%H:%M:%S"):
        try:
            return datetime.strptime(str(val).strip(), fmt).time().strftime("%H:%M:%S")
        except ValueError:
            continue
    return None


def _resolve_subject_id(payload, user_id, allow_create=True):
    """Resolve subject_id safely (ownership checked) or create/find from subject name."""
    raw_id = payload.get("subject_id")
    if raw_id not in (None, "", "0", 0):
        sid = parse_int(raw_id, 0)
        if sid <= 0:
            return None, "Invalid subject selected."
        row = fetch_one("SELECT id FROM subjects WHERE id = %s AND user_id = %s", (sid, user_id))
        if not row:
            return None, "Selected subject does not belong to your account."
        return sid, None

    name = clean_str(payload.get("subject") or payload.get("subject_name"), 120, None)
    if name:
        existing = fetch_one("SELECT id FROM subjects WHERE user_id = %s AND LOWER(name) = %s", (user_id, name.lower()))
        if existing:
            return existing["id"], None
        if allow_create:
            new_id = insert("INSERT INTO subjects (user_id, name) VALUES (%s, %s)", (user_id, name))
            return new_id, None
    return None, None


@bp.get("/")
@login_required
def index():
    uid = g.user["id"]
    sync_study_reminders(g.user)
    settings = get_user_settings(uid)

    view_filter = request.args.get("view") or request.args.get("status") or "all"
    if view_filter not in ("all", "today", "pending", "completed", "upcoming", "overdue"):
        view_filter = "all"
    subject_filter = parse_int(request.args.get("subject_id"), 0, min_val=0)

    where = ["st.user_id = %s"]
    params = [uid]
    today = date.today()
    if view_filter == "today":
        where.append("st.due_date = %s")
        params.append(today)
    elif view_filter == "pending":
        where.append("st.status != 'completed'")
    elif view_filter == "completed":
        where.append("st.status = 'completed'")
    elif view_filter == "upcoming":
        where.append("st.status != 'completed' AND st.due_date > %s")
        params.append(today)
    elif view_filter == "overdue":
        where.append("st.status != 'completed' AND st.due_date < %s")
        params.append(today)
    if subject_filter:
        where.append("st.subject_id = %s")
        params.append(subject_filter)

    tasks = fetch_all(
        f"""SELECT st.*, s.name AS subject_name, s.color AS subject_color
            FROM study_tasks st LEFT JOIN subjects s ON s.id = st.subject_id
            WHERE {' AND '.join(where)}
            ORDER BY CASE WHEN st.status = 'completed' THEN 1 ELSE 0 END,
                     CASE st.priority WHEN 'high' THEN 1 WHEN 'medium' THEN 2 ELSE 3 END,
                     st.due_date ASC, st.id DESC
            LIMIT 200""",
        params,
    )

    subjects = fetch_all(
        """SELECT s.*,
            (SELECT COUNT(*) FROM study_tasks t WHERE t.subject_id = s.id AND t.status != 'completed') AS pending_count,
            (SELECT COUNT(*) FROM study_tasks t WHERE t.subject_id = s.id AND t.status = 'completed') AS done_count
           FROM subjects s WHERE s.user_id = %s ORDER BY s.name ASC""",
        (uid,),
    )

    counts_row = fetch_one(
        """SELECT
            SUM(CASE WHEN status != 'completed' THEN 1 ELSE 0 END) AS pending,
            SUM(CASE WHEN status = 'completed' THEN 1 ELSE 0 END) AS completed,
            SUM(CASE WHEN status != 'completed' AND due_date = %s THEN 1 ELSE 0 END) AS due_today,
            SUM(CASE WHEN status != 'completed' AND due_date < %s THEN 1 ELSE 0 END) AS overdue,
            SUM(CASE WHEN status = 'completed' AND DATE(completed_at) = %s THEN 1 ELSE 0 END) AS done_today,
            COUNT(*) AS total
           FROM study_tasks WHERE user_id = %s""",
        (today, today, today, uid),
    )
    counts = {k: int(counts_row[k] or 0) for k in ("pending", "completed", "due_today", "overdue", "done_today", "total")}
    counts["completion_pct"] = round(counts["completed"] / counts["total"] * 100) if counts["total"] else 0

    study_today = fetch_one(
        "SELECT COALESCE(SUM(duration_seconds),0) AS secs FROM study_sessions WHERE user_id = %s AND activity_date = %s",
        (uid, today),
    )
    quiz_today = fetch_one(
        "SELECT COALESCE(SUM(time_taken_seconds),0) AS secs FROM quiz_attempts WHERE user_id = %s AND submitted_at IS NOT NULL AND DATE(submitted_at) = %s",
        (uid, today),
    )
    today_minutes = round((int(study_today["secs"] or 0) + int(quiz_today["secs"] or 0)) / 60)
    daily_goal_min = int(settings["daily_goal_minutes"] or 120)
    daily_goal_tasks = int(settings["daily_task_goal"] or 3)
    goal_progress = min(100, round(today_minutes / max(1, daily_goal_min) * 100))
    task_goal_progress = min(100, round(counts["done_today"] / max(1, daily_goal_tasks) * 100))

    upcoming_exams = []
    for s in subjects:
        if s["exam_date"] and s["exam_date"] >= today:
            s_dict = dict(s)
            s_dict["days_left"] = (s["exam_date"] - today).days
            upcoming_exams.append(s_dict)
    upcoming_exams.sort(key=lambda x: x["exam_date"])

    # 7-day strip with task counts
    week_strip = []
    for i in range(7):
        d = today + timedelta(days=i)
        cnt = fetch_one("SELECT COUNT(*) AS c FROM study_tasks WHERE user_id = %s AND due_date = %s AND status != 'completed'", (uid, d))
        week_strip.append({
            "date": d.isoformat(),
            "label": d.strftime("%a"),
            "day": d.day,
            "is_today": d == today,
            "count": int(cnt["c"] or 0) if cnt else 0,
        })

    return render_template(
        "planner/index.html",
        tasks=tasks,
        subjects=subjects,
        counts=counts,
        view_filter=view_filter,
        subject_filter=subject_filter,
        settings=settings,
        today_minutes=today_minutes,
        daily_goal_min=daily_goal_min,
        daily_goal_tasks=daily_goal_tasks,
        goal_progress=goal_progress,
        task_goal_progress=task_goal_progress,
        upcoming_exams=upcoming_exams,
        week_strip=week_strip,
        today=today,
        task_types=TASK_TYPES,
    )


@bp.post("/subjects/add")
@login_required
def add_subject():
    name = clean_str(request.form.get("name"), 120)
    if len(name) < 2:
        flash("Please enter a subject name (at least 2 characters).", "danger")
        return redirect(url_for("planner.index"))

    color = (request.form.get("color") or "#6366f1").strip()
    if not HEX_COLOR_RE.match(color):
        color = "#6366f1"
    exam_raw = (request.form.get("exam_date") or "").strip()
    exam_date = _parse_date(exam_raw)
    if exam_raw and exam_date is None:
        flash("Invalid examination date format. Use YYYY-MM-DD.", "danger")
        return redirect(url_for("planner.index"))

    try:
        target_hours = max(0.0, min(1000.0, float(request.form.get("target_hours") or 0)))
    except ValueError:
        target_hours = 0.0

    existing = fetch_one("SELECT id FROM subjects WHERE user_id = %s AND LOWER(name) = %s", (g.user["id"], name.lower()))
    if existing:
        update(
            "UPDATE subjects SET exam_date = COALESCE(%s, exam_date), target_hours = %s, color = %s WHERE id = %s",
            (exam_date, target_hours, color, existing["id"]),
        )
        flash(f"Subject '{name}' already existed — updated its exam date and settings.", "info")
    else:
        insert(
            "INSERT INTO subjects (user_id, name, color, exam_date, target_hours) VALUES (%s, %s, %s, %s, %s)",
            (g.user["id"], name, color, exam_date, target_hours),
        )
        flash(f"Subject '{name}' added to your planner.", "success")
    return redirect(url_for("planner.index"))


@bp.post("/subjects/<int:subject_id>/update")
@login_required
def update_subject(subject_id):
    subj = fetch_one("SELECT * FROM subjects WHERE id = %s AND user_id = %s", (subject_id, g.user["id"]))
    if not subj:
        abort(404)
    name = clean_str(request.form.get("name"), 120) or subj["name"]
    color = (request.form.get("color") or subj["color"]).strip()
    if not HEX_COLOR_RE.match(color):
        color = subj["color"]
    exam_raw = (request.form.get("exam_date") or "").strip()
    exam_date = _parse_date(exam_raw) if exam_raw else None
    try:
        target_hours = max(0.0, min(1000.0, float(request.form.get("target_hours") if request.form.get("target_hours") is not None else subj["target_hours"])))
    except ValueError:
        target_hours = float(subj["target_hours"] or 0)

    dup = fetch_one("SELECT id FROM subjects WHERE user_id = %s AND LOWER(name) = %s AND id != %s", (g.user["id"], name.lower(), subject_id))
    if dup:
        flash("You already have another subject with that name.", "warning")
        return redirect(url_for("planner.index"))

    update(
        "UPDATE subjects SET name = %s, color = %s, exam_date = %s, target_hours = %s WHERE id = %s AND user_id = %s",
        (name, color, exam_date, target_hours, subject_id, g.user["id"]),
    )
    flash("Subject updated.", "success")
    return redirect(url_for("planner.index"))


@bp.post("/subjects/<int:subject_id>/delete")
@login_required
def delete_subject(subject_id):
    subj = fetch_one("SELECT id, name FROM subjects WHERE id = %s AND user_id = %s", (subject_id, g.user["id"]))
    if not subj:
        abort(404)
    update("DELETE FROM subjects WHERE id = %s AND user_id = %s", (subject_id, g.user["id"]))
    flash(f"Subject '{subj['name']}' removed (existing tasks were kept).", "success")
    return redirect(url_for("planner.index"))


@bp.post("/tasks/add")
@login_required
def add_task():
    title = clean_str(request.form.get("title"), 200)
    if len(title) < 2:
        msg = "Please enter a task title (at least 2 characters)."
        if wants_json():
            return jsonify({"ok": False, "error": msg}), 400
        flash(msg, "danger")
        return redirect(url_for("planner.index"))

    subject_id, subj_err = _resolve_subject_id(request.form, g.user["id"])
    if subj_err:
        if wants_json():
            return jsonify({"ok": False, "error": subj_err}), 400
        flash(subj_err, "danger")
        return redirect(url_for("planner.index"))

    due_date = _parse_date(request.form.get("due_date"), date.today())
    if due_date is None:
        flash("Invalid due date.", "danger")
        return redirect(url_for("planner.index"))

    due_time = _parse_time(request.form.get("due_time"))
    task_type = normalize_enum(request.form.get("task_type"), TASK_TYPES, "study")
    priority = normalize_enum(request.form.get("priority"), PRIORITIES, "medium")
    est_minutes = parse_int(request.form.get("estimated_minutes"), 60, min_val=5, max_val=600)
    description = clean_str(request.form.get("description"), 2000, None) or None

    task_id = insert(
        """INSERT INTO study_tasks (user_id, subject_id, title, description, task_type, priority, due_date, due_time, estimated_minutes)
           VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)""",
        (g.user["id"], subject_id, title, description, task_type, priority, due_date, due_time, est_minutes),
    )
    if wants_json():
        return jsonify({"ok": True, "task_id": task_id}), 201
    flash(f"Task '{title}' added to your study schedule.", "success")
    return redirect(request.referrer if request.referrer and request.referrer.startswith(request.host_url) and "/planner" in request.referrer else url_for("planner.index"))


def _set_task_status(task, new_status):
    now = datetime.now()
    completed_at = now if new_status == "completed" else None
    update(
        "UPDATE study_tasks SET status = %s, completed_at = %s WHERE id = %s AND user_id = %s",
        (new_status, completed_at, task["id"], task["user_id"]),
    )
    if new_status == "completed" and task["status"] != "completed":
        record_activity("task_completed", f"Completed study task: {clean_str(task['title'], 90)}", user_id=task["user_id"])
        # Check daily task goal achievement (notify once per day)
        settings = get_user_settings(task["user_id"])
        goal = int(settings["daily_task_goal"] or 3)
        done_row = fetch_one(
            "SELECT COUNT(*) AS c FROM study_tasks WHERE user_id = %s AND status = 'completed' AND DATE(completed_at) = %s",
            (task["user_id"], date.today()),
        )
        done_today = int(done_row["c"] or 0) if done_row else 0
        if done_today == goal:
            notif_title = "Daily task goal achieved!"
            already = fetch_one(
                "SELECT id FROM notifications WHERE user_id = %s AND title = %s AND DATE(created_at) = %s",
                (task["user_id"], notif_title, date.today()),
            )
            if not already:
                add_notification(
                    task["user_id"], notif_title,
                    f"Fantastic work! You completed all {goal} study tasks planned for today.",
                    ntype="success", link_url="/progress",
                )


@bp.post("/tasks/<int:task_id>/toggle")
@login_required
def toggle_task(task_id):
    task = fetch_one("SELECT * FROM study_tasks WHERE id = %s AND user_id = %s", (task_id, g.user["id"]))
    if not task:
        abort(404)
    requested_status = (request.form.get("status") or (request.get_json(silent=True) or {}).get("status") or "").strip()
    if requested_status in ("pending", "in_progress", "completed"):
        new_status = requested_status
    else:
        new_status = "pending" if task["status"] == "completed" else "completed"

    _set_task_status(task, new_status)
    if wants_json():
        return jsonify({"ok": True, "task_id": task_id, "status": new_status})
    flash("Task marked as completed." if new_status == "completed" else "Task moved back to pending.", "success" if new_status == "completed" else "info")
    return redirect(request.referrer if request.referrer and request.referrer.startswith(request.host_url) else url_for("planner.index"))


@bp.post("/tasks/<int:task_id>/update")
@login_required
def update_task(task_id):
    task = fetch_one("SELECT * FROM study_tasks WHERE id = %s AND user_id = %s", (task_id, g.user["id"]))
    if not task:
        abort(404)
    payload = request.get_json(silent=True) if request.is_json else request.form
    payload = payload or {}

    title = clean_str(payload.get("title"), 200) or task["title"]
    description = clean_str(payload.get("description"), 2000, None) if "description" in payload else task["description"]
    priority = normalize_enum(payload.get("priority"), PRIORITIES, task["priority"])
    task_type = normalize_enum(payload.get("task_type"), TASK_TYPES, task["task_type"])
    due_date = _parse_date(payload.get("due_date"), task["due_date"]) if payload.get("due_date") else task["due_date"]
    due_time = _parse_time(payload.get("due_time")) if "due_time" in payload else task["due_time"]
    est_minutes = parse_int(payload.get("estimated_minutes"), int(task["estimated_minutes"]), min_val=5, max_val=600)

    subject_id = task["subject_id"]
    if "subject_id" in payload or "subject" in payload:
        subject_id, err = _resolve_subject_id(payload, g.user["id"])
        if err:
            if wants_json():
                return jsonify({"ok": False, "error": err}), 400
            flash(err, "danger")
            return redirect(url_for("planner.index"))

    update(
        """UPDATE study_tasks SET title=%s, description=%s, priority=%s, task_type=%s, due_date=%s, due_time=%s, estimated_minutes=%s, subject_id=%s
           WHERE id=%s AND user_id=%s""",
        (title, description, priority, task_type, due_date, due_time, est_minutes, subject_id, task_id, g.user["id"]),
    )
    if wants_json():
        return jsonify({"ok": True})
    flash("Task updated.", "success")
    return redirect(url_for("planner.index"))


@bp.post("/tasks/<int:task_id>/delete")
@login_required
def delete_task(task_id):
    task = fetch_one("SELECT id FROM study_tasks WHERE id = %s AND user_id = %s", (task_id, g.user["id"]))
    if not task:
        abort(404)
    update("DELETE FROM study_tasks WHERE id = %s AND user_id = %s", (task_id, g.user["id"]))
    if wants_json():
        return jsonify({"ok": True})
    flash("Task deleted.", "success")
    return redirect(url_for("planner.index"))


@bp.post("/reminders/send-email")
@login_required
def send_reminder_email():
    pending = fetch_all(
        """SELECT st.title, st.due_date, st.priority, s.name AS subject_name
           FROM study_tasks st LEFT JOIN subjects s ON s.id = st.subject_id
           WHERE st.user_id = %s AND st.status != 'completed' AND st.due_date <= %s
           ORDER BY st.due_date ASC LIMIT 10""",
        (g.user["id"], date.today() + timedelta(days=3)),
    )
    if not pending:
        flash("No pending tasks due soon — enjoy your free time!", "info")
        return redirect(url_for("planner.index"))

    sent, detail = send_study_reminder_digest(g.user, pending)
    if sent:
        flash(f"Study reminder email sent to {g.user['email']}.", "success")
    else:
        flash("SMTP email is not configured on the server. Your reminder digest was logged in the server console (configure MAIL_SERVER in .env to send real emails).", "warning")
    return redirect(url_for("planner.index"))
