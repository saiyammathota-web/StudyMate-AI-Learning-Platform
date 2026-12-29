"""My Progress blueprint: study time, quiz scores, weekly charts, progress breakdown."""
from datetime import date, datetime

from flask import Blueprint, flash, g, jsonify, redirect, render_template, request, url_for

from ..db import fetch_all, fetch_one
from ..security import login_required, parse_int
from ..services.analytics import (
    get_dashboard_stats, get_user_settings, learning_progress_breakdown, log_study_time,
    quiz_performance_series, study_streak_days, subject_performance, weekly_activity,
)

bp = Blueprint("progress", __name__, url_prefix="/progress")


@bp.get("/")
@login_required
def index():
    uid = g.user["id"]
    stats = get_dashboard_stats(uid)
    weekly14 = weekly_activity(uid, days=14)
    weekly7 = weekly14[-7:]
    quiz_series = quiz_performance_series(uid, limit=12)
    subj_perf = subject_performance(uid)
    streak = study_streak_days(uid)
    settings = get_user_settings(uid)
    breakdown = learning_progress_breakdown(uid)

    activity_breakdown = fetch_all(
        """SELECT activity_type, COALESCE(SUM(duration_seconds),0) AS secs
           FROM study_sessions WHERE user_id = %s GROUP BY activity_type ORDER BY secs DESC""",
        (uid,),
    )
    recent_sessions = fetch_all(
        """SELECT ss.*, d.title AS document_title FROM study_sessions ss
           LEFT JOIN documents d ON d.id = ss.document_id
           WHERE ss.user_id = %s ORDER BY ss.id DESC LIMIT 10""",
        (uid,),
    )
    recent_attempts = fetch_all(
        """SELECT a.*, q.title AS quiz_title, q.pass_percentage, q.subject
           FROM quiz_attempts a JOIN quizzes q ON q.id = a.quiz_id
           WHERE a.user_id = %s AND a.status IN ('submitted','auto_submitted')
           ORDER BY a.id DESC LIMIT 12""",
        (uid,),
    )
    monthly_row = fetch_one(
        """SELECT COALESCE(SUM(duration_seconds),0) AS secs FROM study_sessions
           WHERE user_id = %s AND activity_date >= DATE_FORMAT(%s, '%%Y-%%m-01')""",
        (uid, date.today()),
    )
    month_minutes = int(int(monthly_row["secs"] or 0) / 60)

    docs = fetch_all("SELECT id, title FROM documents WHERE user_id = %s ORDER BY title", (uid,))

    return render_template(
        "progress/index.html",
        stats=stats,
        weekly14=weekly14,
        weekly7=weekly7,
        quiz_series=quiz_series,
        subj_perf=subj_perf,
        streak=streak,
        settings=settings,
        breakdown=breakdown,
        activity_breakdown=activity_breakdown,
        recent_sessions=recent_sessions,
        recent_attempts=recent_attempts,
        month_minutes=month_minutes,
        documents=docs,
    )


@bp.get("/api/charts")
@login_required
def charts_json():
    uid = g.user["id"]
    return jsonify({
        "ok": True,
        "weekly": weekly_activity(uid, days=14),
        "quiz_series": quiz_performance_series(uid, limit=12),
        "subjects": subject_performance(uid),
    })


@bp.post("/log-time")
@login_required
def log_time():
    minutes = parse_int(request.form.get("minutes"), 0, min_val=1, max_val=720)
    activity_type = (request.form.get("activity_type") or "manual").strip()
    doc_id_raw = request.form.get("document_id")
    doc_id = parse_int(doc_id_raw, 0) if doc_id_raw not in (None, "", "0") else None
    if doc_id and not fetch_one("SELECT id FROM documents WHERE id = %s AND user_id = %s", (doc_id, g.user["id"])):
        flash("Selected document was not found in your account.", "danger")
        return redirect(url_for("progress.index"))
    study_date = date.today()
    date_str = (request.form.get("activity_date") or "").strip()
    if date_str:
        try:
            parsed_date = date.fromisoformat(date_str)
            if parsed_date <= date.today():
                study_date = parsed_date
        except ValueError:
            pass

    log_study_time(g.user["id"], minutes * 60, activity_type=activity_type, document_id=doc_id, activity_date=study_date)
    flash(f"Logged {minutes} minutes of study time.", "success")
    return redirect(url_for("progress.index"))
