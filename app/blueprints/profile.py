"""User Profile management: profile info, avatar, password change, learning stats & badges."""
import re
from datetime import datetime

from flask import Blueprint, flash, g, jsonify, redirect, render_template, request, session, url_for
from werkzeug.security import check_password_hash, generate_password_hash

from ..db import fetch_one, update
from ..security import (
    clean_str, login_required, password_errors, record_activity,
    validate_email, validate_username, wants_json,
)
from ..services.analytics import get_dashboard_stats, study_streak_days
from ..services.pdf_service import delete_avatar_image, save_avatar_image

bp = Blueprint("profile", __name__, url_prefix="/profile")


def _compute_badges(stats, streak):
    return [
        {"code": "first_pdf", "title": "PDF Pioneer", "desc": "Upload your first study PDF", "icon": "bi-file-earmark-pdf-fill", "earned": stats["total_pdfs"] >= 1},
        {"code": "curious", "title": "Curious Mind", "desc": "Ask 10 questions to the AI tutor", "icon": "bi-chat-square-dots-fill", "earned": stats["total_questions_asked"] >= 10},
        {"code": "notes", "title": "Note Architect", "desc": "Generate 3 sets of AI notes", "icon": "bi-journal-richtext", "earned": stats["total_notes"] >= 3},
        {"code": "quiz_first", "title": "Quiz Explorer", "desc": "Complete your first quiz", "icon": "bi-patch-question-fill", "earned": stats["completed_quizzes"] >= 1},
        {"code": "achiever", "title": "High Achiever", "desc": "Score 90% or above in a quiz", "icon": "bi-trophy-fill", "earned": stats["best_quiz_score"] >= 90},
        {"code": "streak", "title": "Consistent Learner", "desc": "Maintain a 3-day study streak", "icon": "bi-fire", "earned": streak >= 3},
        {"code": "tasks", "title": "Goal Getter", "desc": "Complete 5 planner tasks", "icon": "bi-check2-circle", "earned": stats["completed_tasks"] >= 5},
        {"code": "marathon", "title": "Study Marathon", "desc": "Log 5 hours of total study time", "icon": "bi-stopwatch-fill", "earned": stats["study_hours"] >= 5},
    ]


@bp.get("/")
@login_required
def index():
    user = fetch_one("SELECT * FROM users WHERE id = %s", (g.user["id"],))
    stats = get_dashboard_stats(user["id"])
    streak = study_streak_days(user["id"])
    badges = _compute_badges(stats, streak)
    return render_template("profile/index.html", profile=user, stats=stats, streak=streak, badges=badges)


@bp.post("/update")
@login_required
def update_profile():
    uid = g.user["id"]
    full_name = clean_str(request.form.get("full_name"), 120)
    username = clean_str(request.form.get("username"), 50).lower()
    email = clean_str(request.form.get("email"), 150).lower()
    phone = clean_str(request.form.get("phone"), 30, None) or None
    college = clean_str(request.form.get("college"), 180, None) or None
    course = clean_str(request.form.get("course"), 120, None) or None
    semester = clean_str(request.form.get("semester"), 30, None) or None
    bio = clean_str(request.form.get("bio"), 500, None) or None

    errors = []
    if len(full_name) < 2:
        errors.append("Full name must be at least 2 characters.")
    if not validate_username(username):
        errors.append("Username must be 3–30 characters (letters, numbers, underscores).")
    if not validate_email(email):
        errors.append("Please enter a valid email address.")
    if phone and not re.fullmatch(r"^[0-9+\-\s()]{7,20}$", phone):
        errors.append("Please enter a valid phone number.")

    if not errors:
        clash = fetch_one(
            "SELECT id FROM users WHERE (LOWER(email) = %s OR LOWER(username) = %s) AND id != %s LIMIT 1",
            (email, username, uid),
        )
        if clash:
            errors.append("That email or username is already used by another account.")

    if errors:
        for e in errors:
            flash(e, "danger")
        return redirect(url_for("profile.index"))

    old_user = fetch_one("SELECT email FROM users WHERE id = %s", (uid,))
    email_changed = old_user and old_user["email"].lower() != email

    update(
        """UPDATE users SET full_name=%s, username=%s, email=%s, phone=%s, college=%s, course=%s, semester=%s, bio=%s
           WHERE id=%s""",
        (full_name, username, email, phone, college, course, semester, bio, uid),
    )
    if email_changed:
        update("UPDATE users SET email_verified = 0 WHERE id = %s", (uid,))
    record_activity("profile_updated", "Updated profile details", user_id=uid)
    if wants_json():
        return jsonify({"ok": True, "message": "Profile updated."})
    flash("Your profile has been updated successfully.", "success")
    return redirect(url_for("profile.index"))


@bp.post("/avatar")
@login_required
def upload_avatar():
    filename, err = save_avatar_image(request.files.get("avatar") or request.files.get("file"))
    if err:
        if wants_json():
            return jsonify({"ok": False, "error": err}), 400
        flash(err, "danger")
        return redirect(url_for("profile.index"))

    old = g.user.get("avatar_filename") if isinstance(g.user, dict) else g.user["avatar_filename"]
    update("UPDATE users SET avatar_filename = %s WHERE id = %s", (filename, g.user["id"]))
    if old and old != filename:
        delete_avatar_image(old)
    if wants_json():
        return jsonify({"ok": True, "avatar_url": url_for("main.serve_avatar", filename=filename)})
    flash("Profile picture updated!", "success")
    return redirect(url_for("profile.index"))


@bp.post("/password")
@login_required
def change_password():
    current_pw = request.form.get("current_password") or ""
    new_pw = request.form.get("new_password") or ""
    confirm_pw = request.form.get("confirm_password") or ""

    user = fetch_one("SELECT id, password_hash, session_version FROM users WHERE id = %s", (g.user["id"],))
    errors = []
    if not check_password_hash(user["password_hash"], current_pw):
        errors.append("Your current password is incorrect.")
    pw_errs = password_errors(new_pw)
    errors.extend(pw_errs)
    if new_pw != confirm_pw:
        errors.append("New password and confirmation do not match.")
    if new_pw and current_pw and new_pw == current_pw:
        errors.append("Your new password must be different from your current password.")

    if errors:
        for e in errors:
            flash(e, "danger")
        return redirect(url_for("profile.index"))

    new_version = int(user["session_version"]) + 1
    update(
        "UPDATE users SET password_hash = %s, session_version = %s WHERE id = %s",
        (generate_password_hash(new_pw), new_version, g.user["id"]),
    )
    # Keep current browser session valid while invalidating all other sessions
    session["session_version"] = new_version
    record_activity("password_changed", "Changed account password", user_id=g.user["id"])
    flash("Password changed successfully. Other active sessions have been signed out.", "success")
    return redirect(url_for("profile.index"))
