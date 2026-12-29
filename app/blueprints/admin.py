"""Admin Dashboard: students, documents, quizzes, activity, content, audit logs."""
from datetime import date, datetime, timedelta

from flask import Blueprint, abort, flash, g, jsonify, redirect, render_template, request, send_file, url_for
from werkzeug.security import generate_password_hash

from ..db import Pagination, fetch_all, fetch_one, insert, tx, update
from ..security import (
    admin_required, clean_str, log_admin_action, normalize_enum, parse_int,
    password_errors, record_activity,
)
from ..services.analytics import get_dashboard_stats
from ..services.pdf_service import delete_avatar_image, document_absolute_path, remove_stored_file
from ..services.quiz_service import get_quiz_questions

bp = Blueprint("admin", __name__, url_prefix="/admin")


def _per_page():
    from flask import current_app

    return current_app.config["ADMIN_ITEMS_PER_PAGE"]


def _platform_stats():
    row = fetch_one(
        """SELECT
            (SELECT COUNT(*) FROM users WHERE role = 'student') AS total_students,
            (SELECT COUNT(*) FROM users WHERE role = 'student' AND is_active = 1) AS active_students,
            (SELECT COUNT(*) FROM users WHERE role = 'student' AND is_active = 0) AS suspended_students,
            (SELECT COUNT(*) FROM users WHERE role = 'admin') AS total_admins,
            (SELECT COUNT(*) FROM documents) AS total_documents,
            (SELECT COUNT(*) FROM quizzes) AS total_quizzes,
            (SELECT COUNT(*) FROM quiz_attempts WHERE status IN ('submitted','auto_submitted')) AS completed_attempts,
            (SELECT COUNT(*) FROM chat_messages WHERE role = 'user') AS total_chat_questions,
            (SELECT COUNT(*) FROM generated_notes) AS total_notes,
            (SELECT COUNT(*) FROM generated_questions) AS total_generated_questions,
            (SELECT COUNT(*) FROM study_tasks WHERE status = 'completed') AS completed_tasks,
            (SELECT COALESCE(AVG(percentage), 0) FROM quiz_attempts WHERE status IN ('submitted','auto_submitted')) AS avg_quiz_score,
            (SELECT COALESCE(SUM(file_size), 0) FROM documents) AS storage_bytes,
            (SELECT COUNT(*) FROM users WHERE created_at >= %s) AS new_users_week,
            (SELECT COUNT(*) FROM activity_logs WHERE created_at >= %s AND action_type NOT LIKE 'rl:%%') AS actions_today
        """,
        (datetime.now() - timedelta(days=7), datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)),
    )
    return row


@bp.get("/")
@admin_required
def index():
    stats = _platform_stats()
    recent_students = fetch_all(
        """SELECT u.*,
              (SELECT COUNT(*) FROM documents d WHERE d.user_id = u.id) AS doc_count,
              (SELECT COUNT(*) FROM quiz_attempts a WHERE a.user_id = u.id AND a.status IN ('submitted','auto_submitted')) AS quiz_count
           FROM users u WHERE u.role = 'student' ORDER BY u.created_at DESC, u.id DESC LIMIT 6"""
    )
    recent_activities = fetch_all(
        """SELECT al.*, u.full_name, u.username FROM activity_logs al
           LEFT JOIN users u ON u.id = al.user_id
           WHERE al.action_type NOT LIKE 'rl:%%'
           ORDER BY al.id DESC LIMIT 12"""
    )
    recent_admin_logs = fetch_all(
        """SELECT al.*, u.full_name AS admin_name FROM admin_logs al
           LEFT JOIN users u ON u.id = al.admin_id ORDER BY al.id DESC LIMIT 6"""
    )
    announcements = fetch_all("SELECT * FROM announcements ORDER BY published_at DESC LIMIT 5")
    subject_popularity = fetch_all(
        "SELECT subject, COUNT(*) AS c FROM documents GROUP BY subject ORDER BY c DESC LIMIT 6"
    )

    # 14-day growth & activity series
    labels, signups, active_actions = [], [], []
    today = date.today()
    signup_rows = fetch_all(
        "SELECT DATE(created_at) AS d, COUNT(*) AS c FROM users WHERE created_at >= %s GROUP BY DATE(created_at)",
        (today - timedelta(days=13),),
    )
    signup_map = {r["d"]: int(r["c"]) for r in signup_rows}
    act_rows = fetch_all(
        """SELECT DATE(created_at) AS d, COUNT(*) AS c FROM activity_logs
           WHERE created_at >= %s AND action_type NOT LIKE 'rl:%%' GROUP BY DATE(created_at)""",
        (today - timedelta(days=13),),
    )
    act_map = {r["d"]: int(r["c"]) for r in act_rows}
    for i in range(13, -1, -1):
        d = today - timedelta(days=i)
        labels.append(d.strftime("%d %b"))
        signups.append(signup_map.get(d, 0))
        active_actions.append(act_map.get(d, 0))

    chart_data = {"labels": labels, "signups": signups, "actions": active_actions}
    return render_template(
        "admin/dashboard.html",
        stats=stats,
        recent_students=recent_students,
        recent_activities=recent_activities,
        recent_admin_logs=recent_admin_logs,
        announcements=announcements,
        subject_popularity=subject_popularity,
        chart_data=chart_data,
    )


# ---------------------------------------------------------------------------
# Students management
# ---------------------------------------------------------------------------
@bp.get("/students")
@admin_required
def students():
    q = clean_str(request.args.get("q"), 120)
    status = request.args.get("status", "")
    if status not in ("active", "suspended", ""):
        status = ""
    page = parse_int(request.args.get("page"), 1, min_val=1)

    where = ["role = 'student'"]
    params = []
    if q:
        where.append("(LOCATE(%s, LOWER(full_name)) > 0 OR LOCATE(%s, LOWER(email)) > 0 OR LOCATE(%s, LOWER(username)) > 0)")
        params.extend([q.lower(), q.lower(), q.lower()])
    if status == "active":
        where.append("is_active = 1")
    elif status == "suspended":
        where.append("is_active = 0")

    where_sql = " AND ".join(where)
    total = int(fetch_one(f"SELECT COUNT(*) AS c FROM users WHERE {where_sql}", params)["c"])
    pagination = Pagination(page, _per_page(), total)
    users = fetch_all(
        f"""SELECT u.*,
              (SELECT COUNT(*) FROM documents d WHERE d.user_id = u.id) AS doc_count,
              (SELECT COUNT(*) FROM quiz_attempts a WHERE a.user_id = u.id AND a.status IN ('submitted','auto_submitted')) AS quiz_count,
              (SELECT COALESCE(AVG(a.percentage),0) FROM quiz_attempts a WHERE a.user_id = u.id AND a.status IN ('submitted','auto_submitted')) AS avg_score
            FROM users u WHERE {where_sql}
            ORDER BY u.created_at DESC, u.id DESC LIMIT %s OFFSET %s""",
        [*params, pagination.per_page, pagination.offset],
    )
    return render_template("admin/students.html", users=users, pagination=pagination, q=q, status=status)


@bp.get("/students/<int:user_id>")
@admin_required
def student_detail(user_id):
    student = fetch_one("SELECT * FROM users WHERE id = %s", (user_id,))
    if not student:
        abort(404)
    stats = get_dashboard_stats(user_id) if student["role"] == "student" else None
    docs = fetch_all("SELECT id, title, subject, page_count, uploaded_at FROM documents WHERE user_id = %s ORDER BY uploaded_at DESC LIMIT 10", (user_id,))
    attempts = fetch_all(
        """SELECT a.*, q.title AS quiz_title FROM quiz_attempts a JOIN quizzes q ON q.id = a.quiz_id
           WHERE a.user_id = %s ORDER BY a.id DESC LIMIT 10""",
        (user_id,),
    )
    activities = fetch_all(
        "SELECT action_type, description, created_at FROM activity_logs WHERE user_id = %s AND action_type NOT LIKE 'rl:%%' ORDER BY id DESC LIMIT 12",
        (user_id,),
    )
    return render_template(
        "admin/student_detail.html", student=student, stats=stats, docs=docs, attempts=attempts, activities=activities
    )


@bp.post("/students/<int:user_id>/status")
@admin_required
def toggle_student_status(user_id):
    user = fetch_one("SELECT id, role, is_active, full_name FROM users WHERE id = %s", (user_id,))
    if not user:
        abort(404)
    if user["id"] == g.user["id"]:
        flash("You cannot suspend your own administrator account.", "warning")
        return redirect(url_for("admin.students"))

    raw = request.form.get("is_active")
    new_status = (1 if raw == "1" else 0) if raw in ("0", "1") else (0 if user["is_active"] else 1)
    update(
        "UPDATE users SET is_active = %s, session_version = session_version + 1 WHERE id = %s",
        (new_status, user_id),
    )
    action = "activate_student" if new_status else "suspend_student"
    log_admin_action(action, "user", user_id, f"{user['full_name']} -> {'active' if new_status else 'suspended'}")
    flash(
        f"{user['full_name']}'s account has been {'activated' if new_status else 'suspended'}.",
        "success",
    )
    return redirect(request.form.get("next_url") if request.form.get("next_url", "").startswith("/admin") else url_for("admin.students"))


@bp.post("/students/<int:user_id>/role")
@admin_required
def change_role(user_id):
    user = fetch_one("SELECT id, role, full_name FROM users WHERE id = %s", (user_id,))
    if not user:
        abort(404)
    new_role = normalize_enum(request.form.get("role"), ("student", "admin"), user["role"])
    if user["id"] == g.user["id"] and new_role != "admin":
        flash("You cannot remove your own admin role while logged in.", "warning")
        return redirect(url_for("admin.students"))

    if new_role != user["role"] and new_role == "student":
        admins = int(fetch_one("SELECT COUNT(*) AS c FROM users WHERE role = 'admin' AND is_active = 1")["c"])
        if admins <= 1:
            flash("Cannot demote the last active administrator.", "danger")
            return redirect(url_for("admin.students"))

    update("UPDATE users SET role = %s, session_version = session_version + 1 WHERE id = %s", (new_role, user_id))
    log_admin_action("change_role", "user", user_id, f"Role changed {user['role']} -> {new_role}")
    flash(f"{user['full_name']} is now a {new_role}.", "success")
    return redirect(url_for("admin.students"))


@bp.post("/students/<int:user_id>/reset-password")
@admin_required
def reset_student_password(user_id):
    user = fetch_one("SELECT id, full_name, email FROM users WHERE id = %s", (user_id,))
    if not user:
        abort(404)
    new_pw = request.form.get("new_password") or ""
    errs = password_errors(new_pw)
    if errs:
        for e in errs:
            flash(e, "danger")
        return redirect(url_for("admin.student_detail", user_id=user_id))

    update(
        "UPDATE users SET password_hash = %s, session_version = session_version + 1 WHERE id = %s",
        (generate_password_hash(new_pw), user_id),
    )
    log_admin_action("reset_user_password", "user", user_id, f"Admin reset password for {user['email']}")
    flash(f"Password reset for {user['full_name']}. Their other sessions were signed out.", "success")
    return redirect(url_for("admin.student_detail", user_id=user_id))


@bp.post("/students/<int:user_id>/delete")
@admin_required
def delete_student(user_id):
    user = fetch_one("SELECT id, role, full_name, avatar_filename FROM users WHERE id = %s", (user_id,))
    if not user:
        abort(404)
    if user["id"] == g.user["id"]:
        flash("You cannot delete your own account while logged in.", "danger")
        return redirect(url_for("admin.students"))
    if user["role"] == "admin":
        admins = int(fetch_one("SELECT COUNT(*) AS c FROM users WHERE role = 'admin'")["c"])
        if admins <= 1:
            flash("Cannot delete the only administrator account.", "danger")
            return redirect(url_for("admin.students"))

    # Clean up stored PDF files before cascade delete removes rows
    files = fetch_all("SELECT file_path FROM documents WHERE user_id = %s", (user_id,))
    update("DELETE FROM users WHERE id = %s", (user_id,))
    for f in files:
        remove_stored_file(f["file_path"])
    if user["avatar_filename"]:
        delete_avatar_image(user["avatar_filename"])

    log_admin_action("delete_user", "user", user_id, f"Deleted account {user['full_name']}")
    flash(f"Account '{user['full_name']}' and all associated data have been deleted.", "success")
    return redirect(url_for("admin.students"))


# ---------------------------------------------------------------------------
# Documents management
# ---------------------------------------------------------------------------
@bp.get("/documents")
@admin_required
def documents():
    q = clean_str(request.args.get("q"), 120)
    subject = clean_str(request.args.get("subject"), 120)
    page = parse_int(request.args.get("page"), 1, min_val=1)

    where = ["1=1"]
    params = []
    if q:
        where.append("(LOCATE(%s, LOWER(d.title)) > 0 OR LOCATE(%s, LOWER(u.email)) > 0 OR LOCATE(%s, LOWER(u.username)) > 0)")
        params.extend([q.lower(), q.lower(), q.lower()])
    if subject:
        where.append("d.subject = %s")
        params.append(subject)
    where_sql = " AND ".join(where)

    total = int(fetch_one(f"SELECT COUNT(*) AS c FROM documents d JOIN users u ON u.id = d.user_id WHERE {where_sql}", params)["c"])
    pagination = Pagination(page, _per_page(), total)
    docs = fetch_all(
        f"""SELECT d.*, u.full_name AS owner_name, u.email AS owner_email, u.username AS owner_username
            FROM documents d JOIN users u ON u.id = d.user_id
            WHERE {where_sql} ORDER BY d.uploaded_at DESC, d.id DESC LIMIT %s OFFSET %s""",
        [*params, pagination.per_page, pagination.offset],
    )
    subjects = [r["subject"] for r in fetch_all("SELECT DISTINCT subject FROM documents ORDER BY subject")]
    return render_template("admin/documents.html", documents=docs, pagination=pagination, q=q, subject=subject, subjects=subjects)


@bp.get("/documents/<int:doc_id>/download")
@admin_required
def download_document(doc_id):
    doc = fetch_one("SELECT * FROM documents WHERE id = %s", (doc_id,))
    if not doc:
        abort(404)
    path = document_absolute_path(doc["file_path"])
    if not path.is_file():
        abort(404)
    log_admin_action("download_document", "document", doc_id, f"Downloaded '{doc['title']}' for moderation")
    return send_file(path, mimetype="application/pdf", as_attachment=True, download_name=doc["original_filename"])


@bp.post("/documents/<int:doc_id>/delete")
@admin_required
def delete_document(doc_id):
    doc = fetch_one("SELECT * FROM documents WHERE id = %s", (doc_id,))
    if not doc:
        abort(404)
    rel_path = doc["file_path"]
    update("DELETE FROM documents WHERE id = %s", (doc_id,))
    remove_stored_file(rel_path)
    log_admin_action("delete_document", "document", doc_id, f"Deleted PDF '{doc['title']}' (owner user_id={doc['user_id']})")
    flash(f"Document '{doc['title']}' removed from the platform.", "success")
    return redirect(url_for("admin.documents"))


# ---------------------------------------------------------------------------
# Quizzes management
# ---------------------------------------------------------------------------
@bp.get("/quizzes")
@admin_required
def quizzes():
    q = clean_str(request.args.get("q"), 120)
    page = parse_int(request.args.get("page"), 1, min_val=1)
    where = ["1=1"]
    params = []
    if q:
        where.append("(LOCATE(%s, LOWER(qz.title)) > 0 OR LOCATE(%s, LOWER(u.username)) > 0 OR LOCATE(%s, LOWER(qz.topic)) > 0)")
        params.extend([q.lower(), q.lower(), q.lower()])
    where_sql = " AND ".join(where)
    total = int(fetch_one(f"SELECT COUNT(*) AS c FROM quizzes qz JOIN users u ON u.id = qz.user_id WHERE {where_sql}", params)["c"])
    pagination = Pagination(page, _per_page(), total)
    quizzes_list = fetch_all(
        f"""SELECT qz.*, u.full_name AS owner_name, u.username AS owner_username,
              (SELECT COUNT(*) FROM quiz_attempts a WHERE a.quiz_id = qz.id) AS attempts_count,
              (SELECT COALESCE(AVG(a.percentage),0) FROM quiz_attempts a WHERE a.quiz_id = qz.id AND a.status IN ('submitted','auto_submitted')) AS avg_pct
            FROM quizzes qz JOIN users u ON u.id = qz.user_id
            WHERE {where_sql} ORDER BY qz.created_at DESC, qz.id DESC LIMIT %s OFFSET %s""",
        [*params, pagination.per_page, pagination.offset],
    )
    return render_template("admin/quizzes.html", quizzes=quizzes_list, pagination=pagination, q=q)


@bp.get("/quizzes/<int:quiz_id>")
@admin_required
def quiz_detail(quiz_id):
    quiz = fetch_one(
        "SELECT qz.*, u.full_name AS owner_name, u.email AS owner_email FROM quizzes qz JOIN users u ON u.id = qz.user_id WHERE qz.id = %s",
        (quiz_id,),
    )
    if not quiz:
        abort(404)
    questions = get_quiz_questions(quiz_id, include_answers=True)
    attempts = fetch_all(
        """SELECT a.*, u.full_name AS student_name, u.username FROM quiz_attempts a
           JOIN users u ON u.id = a.user_id WHERE a.quiz_id = %s ORDER BY a.id DESC LIMIT 25""",
        (quiz_id,),
    )
    return render_template("admin/quiz_detail.html", quiz=quiz, questions=questions, attempts=attempts)


@bp.post("/quizzes/<int:quiz_id>/delete")
@admin_required
def delete_quiz(quiz_id):
    quiz = fetch_one("SELECT id, title FROM quizzes WHERE id = %s", (quiz_id,))
    if not quiz:
        abort(404)
    update("DELETE FROM quizzes WHERE id = %s", (quiz_id,))
    log_admin_action("delete_quiz", "quiz", quiz_id, f"Deleted quiz '{quiz['title']}'")
    flash(f"Quiz '{quiz['title']}' deleted.", "success")
    return redirect(url_for("admin.quizzes"))


# ---------------------------------------------------------------------------
# Activity monitoring
# ---------------------------------------------------------------------------
@bp.get("/activity")
@admin_required
def activity():
    action_type = clean_str(request.args.get("action_type"), 60)
    user_q = clean_str(request.args.get("user"), 100)
    page = parse_int(request.args.get("page"), 1, min_val=1)

    where = ["al.action_type NOT LIKE 'rl:%%'"]
    params = []
    if action_type:
        where.append("al.action_type = %s")
        params.append(action_type)
    if user_q:
        where.append("(LOCATE(%s, LOWER(u.username)) > 0 OR LOCATE(%s, LOWER(u.email)) > 0 OR LOCATE(%s, LOWER(u.full_name)) > 0)")
        params.extend([user_q.lower(), user_q.lower(), user_q.lower()])

    where_sql = " AND ".join(where)
    total = int(fetch_one(f"SELECT COUNT(*) AS c FROM activity_logs al LEFT JOIN users u ON u.id = al.user_id WHERE {where_sql}", params)["c"])
    pagination = Pagination(page, 20, total)
    logs = fetch_all(
        f"""SELECT al.*, u.full_name, u.username, u.email FROM activity_logs al
            LEFT JOIN users u ON u.id = al.user_id
            WHERE {where_sql} ORDER BY al.id DESC LIMIT %s OFFSET %s""",
        [*params, pagination.per_page, pagination.offset],
    )
    action_types = [r["action_type"] for r in fetch_all("SELECT DISTINCT action_type FROM activity_logs WHERE action_type NOT LIKE 'rl:%%' ORDER BY action_type")]
    summary = fetch_all(
        "SELECT action_type, COUNT(*) AS c FROM activity_logs WHERE action_type NOT LIKE 'rl:%%' AND created_at >= %s GROUP BY action_type ORDER BY c DESC LIMIT 8",
        (datetime.now() - timedelta(days=7),),
    )
    return render_template(
        "admin/activity.html", logs=logs, pagination=pagination, action_type=action_type, user_q=user_q,
        action_types=action_types, summary=summary,
    )


# ---------------------------------------------------------------------------
# Content management (announcements)
# ---------------------------------------------------------------------------
@bp.get("/content")
@admin_required
def content():
    announcements = fetch_all(
        "SELECT a.*, u.full_name AS author_name FROM announcements a LEFT JOIN users u ON u.id = a.admin_id ORDER BY a.created_at DESC, a.id DESC"
    )
    return render_template("admin/content.html", announcements=announcements)


@bp.post("/content/announcements")
@admin_required
def create_announcement():
    title = clean_str(request.form.get("title"), 200)
    body = clean_str(request.form.get("body"), 5000)
    audience = normalize_enum(request.form.get("audience"), ("all", "students"), "all")
    is_published = 1 if request.form.get("is_published") in ("1", "on", "true") else 0
    notify_students = request.form.get("notify_students") in ("1", "on")

    if len(title) < 3 or len(body) < 5:
        flash("Announcement title and message body are required.", "danger")
        return redirect(url_for("admin.content"))

    ann_id = insert(
        "INSERT INTO announcements (admin_id, title, body, audience, is_published) VALUES (%s, %s, %s, %s, %s)",
        (g.user["id"], title, body, audience, is_published),
    )

    if is_published and notify_students:
        from ..security import add_notification

        students = fetch_all("SELECT id FROM users WHERE role = 'student' AND is_active = 1 LIMIT 2000")
        for st in students:
            add_notification(st["id"], f"Announcement: {title}"[:200], body[:500], ntype="system", link_url="/dashboard")

    log_admin_action("create_announcement", "announcement", ann_id, title)
    flash("Announcement created successfully.", "success")
    return redirect(url_for("admin.content"))


@bp.post("/content/announcements/<int:ann_id>/update")
@admin_required
def update_announcement(ann_id):
    ann = fetch_one("SELECT * FROM announcements WHERE id = %s", (ann_id,))
    if not ann:
        abort(404)
    title = clean_str(request.form.get("title"), 200) or ann["title"]
    body = clean_str(request.form.get("body"), 5000) or ann["body"]
    audience = normalize_enum(request.form.get("audience"), ("all", "students"), ann["audience"])
    is_published = 1 if request.form.get("is_published") in ("1", "on", "true") else 0

    update(
        "UPDATE announcements SET title = %s, body = %s, audience = %s, is_published = %s WHERE id = %s",
        (title, body, audience, is_published, ann_id),
    )
    log_admin_action("update_announcement", "announcement", ann_id, title)
    flash("Announcement updated.", "success")
    return redirect(url_for("admin.content"))


@bp.post("/content/announcements/<int:ann_id>/delete")
@admin_required
def delete_announcement(ann_id):
    ann = fetch_one("SELECT id, title FROM announcements WHERE id = %s", (ann_id,))
    if not ann:
        abort(404)
    update("DELETE FROM announcements WHERE id = %s", (ann_id,))
    log_admin_action("delete_announcement", "announcement", ann_id, ann["title"])
    flash("Announcement deleted.", "success")
    return redirect(url_for("admin.content"))


@bp.get("/logs")
@admin_required
def logs():
    page = parse_int(request.args.get("page"), 1, min_val=1)
    q = clean_str(request.args.get("q"), 100)
    where = ["1=1"]
    params = []
    if q:
        where.append("(LOCATE(%s, LOWER(al.action)) > 0 OR LOCATE(%s, LOWER(al.details)) > 0)")
        params.extend([q.lower(), q.lower()])
    where_sql = " AND ".join(where)
    total = int(fetch_one(f"SELECT COUNT(*) AS c FROM admin_logs al WHERE {where_sql}", params)["c"])
    pagination = Pagination(page, _per_page(), total)
    rows = fetch_all(
        f"""SELECT al.*, u.full_name AS admin_name, u.username AS admin_username
            FROM admin_logs al LEFT JOIN users u ON u.id = al.admin_id
            WHERE {where_sql} ORDER BY al.id DESC LIMIT %s OFFSET %s""",
        [*params, pagination.per_page, pagination.offset],
    )
    return render_template("admin/logs.html", logs=rows, pagination=pagination, q=q)
