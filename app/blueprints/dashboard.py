"""Student dashboard blueprint."""
from datetime import date, timedelta

from flask import Blueprint, g, render_template

from ..db import fetch_all
from ..security import login_required
from ..services.analytics import (
    get_dashboard_stats, get_user_settings, sync_study_reminders,
    weekly_activity,
)

bp = Blueprint("dashboard", __name__, url_prefix="/dashboard")


@bp.get("/")
@login_required
def index():
    user_id = g.user["id"]
    sync_study_reminders(g.user)
    stats = get_dashboard_stats(user_id)

    recent_documents = fetch_all(
        "SELECT * FROM documents WHERE user_id = %s ORDER BY uploaded_at DESC, id DESC LIMIT 5",
        (user_id,),
    )
    recent_activities = fetch_all(
        "SELECT action_type, description, created_at FROM activity_logs WHERE user_id = %s ORDER BY id DESC LIMIT 8",
        (user_id,),
    )
    upcoming_tasks = fetch_all(
        """SELECT st.*, s.name AS subject_name, s.color AS subject_color FROM study_tasks st
           LEFT JOIN subjects s ON s.id = st.subject_id
           WHERE st.user_id = %s AND st.status != 'completed' AND st.due_date >= %s
           ORDER BY st.due_date ASC LIMIT 6""",
        (user_id, date.today() - timedelta(days=2)),
    )
    upcoming_exams = fetch_all(
        """SELECT * FROM subjects WHERE user_id = %s AND exam_date IS NOT NULL AND exam_date >= %s
           ORDER BY exam_date ASC LIMIT 3""",
        (user_id, date.today()),
    )
    recent_quizzes = fetch_all(
        """SELECT a.id AS attempt_id, a.percentage, a.score, a.max_score, a.submitted_at,
                  q.title, q.subject, q.pass_percentage
           FROM quiz_attempts a JOIN quizzes q ON q.id = a.quiz_id
           WHERE a.user_id = %s AND a.status IN ('submitted','auto_submitted')
           ORDER BY a.submitted_at DESC, a.id DESC LIMIT 5""",
        (user_id,),
    )
    announcements = fetch_all(
        """SELECT id, title, body, published_at FROM announcements
           WHERE is_published = 1 AND audience IN ('all', 'students')
           ORDER BY published_at DESC LIMIT 3"""
    )
    weekly = weekly_activity(user_id, days=7)
    settings = get_user_settings(user_id)

    today = date.today()
    daily_tasks_done_row = fetch_all(
        "SELECT COUNT(*) AS c FROM study_tasks WHERE user_id = %s AND status = 'completed' AND DATE(completed_at) = %s",
        (user_id, today),
    )
    today_tasks_done = int(daily_tasks_done_row[0]["c"] or 0) if daily_tasks_done_row else 0
    today_study_row = fetch_all(
        "SELECT COALESCE(SUM(duration_seconds), 0) AS secs FROM study_sessions WHERE user_id = %s AND activity_date = %s",
        (user_id, today),
    )
    today_minutes = round(int(today_study_row[0]["secs"] or 0) / 60) if today_study_row else 0

    return render_template(
        "dashboard.html",
        stats=stats,
        recent_documents=recent_documents,
        recent_activities=recent_activities,
        upcoming_tasks=upcoming_tasks,
        upcoming_exams=upcoming_exams,
        recent_quizzes=recent_quizzes,
        announcements=announcements,
        weekly_activity=weekly,
        settings=settings,
        today_tasks_done=today_tasks_done,
        today_minutes=today_minutes,
    )
