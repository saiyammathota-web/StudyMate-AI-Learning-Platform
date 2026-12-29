"""Dashboard statistics, progress tracking, activity feeds, and reminders."""
from datetime import date, datetime, timedelta

from ..db import fetch_all, fetch_one, insert, update


def log_study_time(user_id, seconds, activity_type="reading", document_id=None, activity_date=None):
    seconds = max(1, min(int(seconds or 0), 7200))
    allowed_types = {"reading", "chat", "quiz", "notes", "planner", "manual"}
    if activity_type not in allowed_types:
        activity_type = "manual"
    a_date = activity_date or date.today()
    return insert(
        "INSERT INTO study_sessions (user_id, document_id, activity_type, duration_seconds, activity_date) "
        "VALUES (%s, %s, %s, %s, %s)",
        (user_id, document_id, activity_type, seconds, a_date),
    )


def get_user_settings(user_id):
    row = fetch_one("SELECT * FROM user_settings WHERE user_id = %s", (user_id,))
    if row is None:
        insert("INSERT INTO user_settings (user_id) VALUES (%s)", (user_id,))
        row = fetch_one("SELECT * FROM user_settings WHERE user_id = %s", (user_id,))
    return row


def learning_progress_breakdown(user_id):
    """Explainable learning progress score (0–100) with component breakdown."""
    task_row = fetch_one(
        "SELECT COUNT(*) AS total, SUM(CASE WHEN status='completed' THEN 1 ELSE 0 END) AS done "
        "FROM study_tasks WHERE user_id = %s",
        (user_id,),
    )
    total_tasks = int(task_row["total"] or 0)
    done_tasks = int(task_row["done"] or 0)
    task_pct = (done_tasks / total_tasks * 100.0) if total_tasks else 0.0

    q_row = fetch_one(
        "SELECT AVG(percentage) AS avg_pct FROM quiz_attempts WHERE user_id = %s AND status IN ('submitted','auto_submitted')",
        (user_id,),
    )
    quiz_pct = float(q_row["avg_pct"] or 0.0)

    settings = get_user_settings(user_id)
    week_ago = date.today() - timedelta(days=6)
    study_row = fetch_one(
        "SELECT COALESCE(SUM(duration_seconds),0) AS secs FROM study_sessions WHERE user_id = %s AND activity_date >= %s",
        (user_id, week_ago),
    )
    weekly_minutes = float(study_row["secs"] or 0) / 60.0
    target_weekly = max(1, int(settings["daily_goal_minutes"] or 120) * 7)
    goal_pct = min(100.0, weekly_minutes / target_weekly * 100.0)

    coverage_row = fetch_one(
        """SELECT
            (SELECT COUNT(*) FROM documents WHERE user_id = %s) AS total_docs,
            (SELECT COUNT(DISTINCT document_id) FROM generated_notes WHERE user_id = %s AND document_id IS NOT NULL) +
            (SELECT COUNT(DISTINCT document_id) FROM chat_sessions WHERE user_id = %s AND document_id IS NOT NULL) AS engaged_raw
        """,
        (user_id, user_id, user_id),
    )
    total_docs = int(coverage_row["total_docs"] or 0)
    engaged_docs_row = fetch_one(
        """SELECT COUNT(DISTINCT d_id) AS c FROM (
            SELECT document_id AS d_id FROM generated_notes WHERE user_id = %s AND document_id IS NOT NULL
            UNION
            SELECT document_id AS d_id FROM chat_sessions WHERE user_id = %s AND document_id IS NOT NULL
        ) t""",
        (user_id, user_id),
    )
    engaged_docs = int(engaged_docs_row["c"] or 0)
    material_pct = min(100.0, engaged_docs / total_docs * 100.0) if total_docs else 0.0

    overall = round(0.40 * task_pct + 0.30 * quiz_pct + 0.20 * goal_pct + 0.10 * material_pct)
    return {
        "overall": max(0, min(100, int(overall))),
        "task_pct": round(task_pct, 1),
        "quiz_pct": round(quiz_pct, 1),
        "goal_pct": round(goal_pct, 1),
        "material_pct": round(material_pct, 1),
        "weekly_minutes": int(weekly_minutes),
        "weekly_target_minutes": target_weekly,
        "engaged_docs": engaged_docs,
        "total_docs": total_docs,
    }


def get_dashboard_stats(user_id):
    doc_row = fetch_one(
        "SELECT COUNT(*) AS c, COALESCE(SUM(page_count),0) AS pages, COALESCE(SUM(file_size),0) AS bytes FROM documents WHERE user_id = %s",
        (user_id,),
    )
    chat_q_row = fetch_one(
        "SELECT COUNT(*) AS c FROM chat_messages WHERE user_id = %s AND role = 'user'",
        (user_id,),
    )
    quiz_row = fetch_one(
        """SELECT
            COUNT(*) AS completed,
            COALESCE(AVG(percentage), 0) AS avg_pct,
            COALESCE(MAX(percentage), 0) AS best_pct
            FROM quiz_attempts WHERE user_id = %s AND status IN ('submitted','auto_submitted')""",
        (user_id,),
    )
    quiz_created_row = fetch_one("SELECT COUNT(*) AS c FROM quizzes WHERE user_id = %s", (user_id,))
    notes_row = fetch_one("SELECT COUNT(*) AS c FROM generated_notes WHERE user_id = %s", (user_id,))
    gen_q_row = fetch_one("SELECT COUNT(*) AS c FROM generated_questions WHERE user_id = %s", (user_id,))
    study_row = fetch_one(
        "SELECT COALESCE(SUM(duration_seconds), 0) AS secs FROM study_sessions WHERE user_id = %s",
        (user_id,),
    )
    task_row = fetch_one(
        "SELECT COUNT(*) AS total, SUM(CASE WHEN status='completed' THEN 1 ELSE 0 END) AS done FROM study_tasks WHERE user_id = %s",
        (user_id,),
    )
    progress = learning_progress_breakdown(user_id)
    total_secs = int(study_row["secs"] or 0)
    # Include time spent inside quiz attempts that didn't use study_sessions explicitly
    quiz_secs_row = fetch_one(
        "SELECT COALESCE(SUM(time_taken_seconds),0) AS secs FROM quiz_attempts WHERE user_id = %s AND status IN ('submitted','auto_submitted')",
        (user_id,),
    )
    combined_secs = total_secs + int(quiz_secs_row["secs"] or 0)

    return {
        "total_pdfs": int(doc_row["c"] or 0),
        "total_pages": int(doc_row["pages"] or 0),
        "storage_bytes": int(doc_row["bytes"] or 0),
        "total_questions_asked": int(chat_q_row["c"] or 0),
        "completed_quizzes": int(quiz_row["completed"] or 0),
        "created_quizzes": int(quiz_created_row["c"] or 0),
        "avg_quiz_score": round(float(quiz_row["avg_pct"] or 0), 1),
        "best_quiz_score": round(float(quiz_row["best_pct"] or 0), 1),
        "total_notes": int(notes_row["c"] or 0),
        "generated_questions": int(gen_q_row["c"] or 0),
        "study_seconds": combined_secs,
        "study_hours": round(combined_secs / 3600.0, 1),
        "study_minutes": int(round(combined_secs / 60.0)),
        "total_tasks": int(task_row["total"] or 0),
        "completed_tasks": int(task_row["done"] or 0),
        "pending_tasks": int(task_row["total"] or 0) - int(task_row["done"] or 0),
        "learning_progress": progress["overall"],
        "progress_breakdown": progress,
    }


def weekly_activity(user_id, days=7):
    today = date.today()
    start = today - timedelta(days=days - 1)
    study_rows = fetch_all(
        """SELECT activity_date, SUM(duration_seconds) AS secs
           FROM study_sessions WHERE user_id = %s AND activity_date BETWEEN %s AND %s
           GROUP BY activity_date""",
        (user_id, start, today),
    )
    study_map = {r["activity_date"]: int(r["secs"] or 0) for r in study_rows}

    task_rows = fetch_all(
        """SELECT DATE(completed_at) AS cdate, COUNT(*) AS c
           FROM study_tasks WHERE user_id = %s AND completed_at IS NOT NULL AND completed_at >= %s
           GROUP BY DATE(completed_at)""",
        (user_id, start),
    )
    task_map = {r["cdate"]: int(r["c"] or 0) for r in task_rows}

    # Also count study events (uploads/chats/notes) on days with zero tracked minutes via activity_logs
    result = []
    for i in range(days):
        d = start + timedelta(days=i)
        secs = study_map.get(d, 0)
        result.append({
            "date": d.isoformat(),
            "label": d.strftime("%a"),
            "full_label": d.strftime("%d %b"),
            "study_minutes": round(secs / 60.0, 1),
            "tasks_completed": task_map.get(d, 0),
        })
    return result


def quiz_performance_series(user_id, limit=12):
    rows = fetch_all(
        """SELECT a.percentage, a.correct_count, a.total_questions, a.submitted_at, q.title
           FROM quiz_attempts a JOIN quizzes q ON q.id = a.quiz_id
           WHERE a.user_id = %s AND a.status IN ('submitted','auto_submitted')
           ORDER BY a.submitted_at DESC, a.id DESC LIMIT %s""",
        (user_id, limit),
    )
    rows.reverse()
    return [
        {
            "label": f"{r['title'][:18]} ({r['submitted_at'].strftime('%d %b')})" if r["submitted_at"] else r["title"][:22],
            "percentage": float(r["percentage"]),
            "correct": int(r["correct_count"]),
            "total": int(r["total_questions"]),
        }
        for r in rows
    ]


def subject_performance(user_id):
    rows = fetch_all(
        """SELECT COALESCE(q.subject, 'General') AS subject, AVG(a.percentage) AS avg_pct, COUNT(*) AS attempts
           FROM quiz_attempts a JOIN quizzes q ON q.id = a.quiz_id
           WHERE a.user_id = %s AND a.status IN ('submitted','auto_submitted')
           GROUP BY COALESCE(q.subject, 'General')
           ORDER BY attempts DESC LIMIT 8""",
        (user_id,),
    )
    return [{"subject": r["subject"], "avg_pct": round(float(r["avg_pct"]), 1), "attempts": int(r["attempts"])} for r in rows]


def study_streak_days(user_id):
    rows = fetch_all(
        """SELECT DISTINCT d FROM (
            SELECT activity_date AS d FROM study_sessions WHERE user_id = %s
            UNION
            SELECT DATE(created_at) AS d FROM activity_logs WHERE user_id = %s AND action_type NOT LIKE 'rl:%%'
        ) t ORDER BY d DESC LIMIT 120""",
        (user_id, user_id),
    )
    if not rows:
        return 0
    dates = sorted({r["d"] for r in rows if r["d"]}, reverse=True)
    today = date.today()
    streak = 0
    expected = today if dates[0] == today else (today - timedelta(days=1))
    for d in dates:
        if d == expected:
            streak += 1
            expected -= timedelta(days=1)
        elif d < expected:
            break
    return streak


def recent_activities(user_id, limit=10):
    return fetch_all(
        "SELECT id, action_type, description, created_at FROM activity_logs WHERE user_id = %s ORDER BY id DESC LIMIT %s",
        (user_id, limit),
    )


def sync_study_reminders(user):
    """Generate in-app notifications for due tasks and upcoming exams (once per day per item)."""
    from ..security import add_notification

    uid = user["id"]
    settings = get_user_settings(uid)
    if not settings["study_reminders"]:
        return 0

    created = 0
    due_tasks = fetch_all(
        """SELECT st.*, s.name AS subject_name FROM study_tasks st
           LEFT JOIN subjects s ON s.id = st.subject_id
           WHERE st.user_id = %s AND st.status != 'completed' AND st.due_date <= %s
             AND (st.reminder_sent_at IS NULL OR DATE(st.reminder_sent_at) < %s)
           ORDER BY st.due_date ASC LIMIT 5""",
        (uid, date.today(), date.today()),
    )
    for t in due_tasks:
        overdue = t["due_date"] < date.today()
        label = "Overdue task" if overdue else "Due today"
        add_notification(
            uid,
            f"{label}: {t['title']}",
            f"Your {t.get('subject_name') or 'study'} task '{t['title']}' is {label.lower()} (due {t['due_date'].strftime('%d %b %Y')}). Open Study Planner to update it.",
            ntype="reminder",
            link_url="/planner",
        )
        update("UPDATE study_tasks SET reminder_sent_at = %s WHERE id = %s", (datetime.now(), t["id"]))
        created += 1

    # Exams within 7 days
    exams = fetch_all(
        """SELECT id, name, exam_date FROM subjects
           WHERE user_id = %s AND exam_date IS NOT NULL AND exam_date BETWEEN %s AND %s""",
        (uid, date.today(), date.today() + timedelta(days=7)),
    )
    for ex in exams:
        title = f"Upcoming exam: {ex['name']}"
        existing = fetch_one(
            "SELECT id FROM notifications WHERE user_id = %s AND title = %s AND type = 'exam' AND DATE(created_at) = %s",
            (uid, title, date.today()),
        )
        if not existing:
            days_left = (ex["exam_date"] - date.today()).days
            day_text = "today!" if days_left == 0 else f"in {days_left} day{'s' if days_left != 1 else ''} ({ex['exam_date'].strftime('%d %b %Y')})"
            add_notification(
                uid,
                title,
                f"Your {ex['name']} exam is {day_text}. Consider taking a practice quiz to check your readiness.",
                ntype="exam",
                link_url="/planner",
            )
            created += 1
    return created
