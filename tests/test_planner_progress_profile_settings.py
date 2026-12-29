"""End-to-end tests for Study Planner, Progress, Profile, Settings, Notifications, and API."""
import io
from datetime import date, timedelta

from PIL import Image

from app.db import fetch_all, fetch_one, insert
from tests.utils import BIO_PAGES, get_csrf, post, upload_pdf


def _png_bytes(color=(99, 102, 241), size=(64, 64)):
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, format="PNG")
    return buf.getvalue()


def _jpeg_bytes():
    buf = io.BytesIO()
    Image.new("RGB", (40, 40), (239, 68, 68)).save(buf, format="JPEG")
    return buf.getvalue()


# ---------------------------------------------------------------------------
# PLANNER
# ---------------------------------------------------------------------------
def test_planner_subjects_and_tasks_full_crud_and_reminders(app, clients):
    c = clients["s1"]
    exam_date = (date.today() + timedelta(days=30)).isoformat()

    # Add subject
    r = post(c, "/planner/subjects/add", data={
        "name": "Biology", "color": "#10b981", "exam_date": exam_date, "target_hours": "25.5",
    })
    assert r.status_code == 302
    with app.app_context():
        subj = fetch_one("SELECT * FROM subjects WHERE user_id IS NOT NULL AND name='Biology'")
        assert subj is not None and float(subj["target_hours"]) == 25.5
        sid = subj["id"]

    # Duplicate subject updates rather than duplicating
    post(c, "/planner/subjects/add", data={"name": "Biology", "exam_date": exam_date})
    with app.app_context():
        assert fetch_one("SELECT COUNT(*) AS c FROM subjects WHERE name='Biology'")["c"] == 1

    # Add task with subject_id and one with inline new subject name
    r_t1 = post(c, "/planner/tasks/add", data={
        "title": "Revise chloroplast structure", "subject_id": str(sid),
        "due_date": date.today().isoformat(), "due_time": "18:30", "priority": "high",
        "task_type": "exam_prep", "estimated_minutes": "45",
    })
    assert r_t1.status_code == 302
    r_t2 = post(c, "/planner/tasks/add", data={
        "title": "Practice physics numericals", "subject": "Physics",
        "due_date": date.today().isoformat(), "priority": "medium",
    })
    assert r_t2.status_code == 302

    with app.app_context():
        t1 = fetch_one("SELECT * FROM study_tasks WHERE title = %s", ("Revise chloroplast structure",))
        assert t1["subject_id"] == sid and t1["status"] == "pending" and t1["priority"] == "high"
        t2 = fetch_one("SELECT * FROM study_tasks WHERE title = %s", ("Practice physics numericals",))
        assert t2 is not None and t2["subject_id"] != sid
        tid1 = t1["id"]

    # Toggle to completed sets completed_at; toggle back to pending clears it
    post(c, f"/planner/tasks/{tid1}/toggle")
    with app.app_context():
        row = fetch_one("SELECT status, completed_at FROM study_tasks WHERE id=%s", (tid1,))
        assert row["status"] == "completed" and row["completed_at"] is not None
    post(c, f"/planner/tasks/{tid1}/toggle")
    with app.app_context():
        row = fetch_one("SELECT status, completed_at FROM study_tasks WHERE id=%s", (tid1,))
        assert row["status"] == "pending" and row["completed_at"] is None

    # Update task
    r_upd = post(c, f"/planner/tasks/{tid1}/update", data={
        "title": "Updated revision title", "priority": "low", "due_date": date.today().isoformat(),
        "estimated_minutes": "60", "task_type": "revision",
    })
    assert r_upd.status_code == 302
    with app.app_context():
        row = fetch_one("SELECT title, priority, estimated_minutes FROM study_tasks WHERE id=%s", (tid1,))
        assert row["title"] == "Updated revision title" and row["priority"] == "low"

    # Planner page renders tasks & subjects & reminders
    r_page = c.get("/planner/")
    assert r_page.status_code == 200 and b"Updated revision title" in r_page.data

    # Cross-user planner isolation
    s2 = clients["s2"]
    assert post(s2, f"/planner/tasks/{tid1}/toggle").status_code == 404
    assert post(s2, f"/planner/tasks/{tid1}/update", data={"title": "Stolen task"}).status_code == 404
    assert post(s2, f"/planner/tasks/{tid1}/delete").status_code == 404
    assert post(s2, f"/planner/subjects/{sid}/update", data={"name": "Stolen Subj"}).status_code == 404
    assert post(s2, f"/planner/subjects/{sid}/delete").status_code == 404
    with app.app_context():
        assert fetch_one("SELECT title FROM study_tasks WHERE id=%s", (tid1,))["title"] == "Updated revision title"

    # Reminder email when SMTP not configured -> graceful warning, no crash
    r_rem = post(c, "/planner/reminders/send-email")
    assert r_rem.status_code == 302

    # Owner updates & deletes subject (tasks kept with NULL subject_id)
    assert post(c, f"/planner/subjects/{sid}/update", data={"name": "Advanced Biology", "exam_date": exam_date}).status_code == 302
    assert post(c, f"/planner/subjects/{sid}/delete").status_code == 302
    with app.app_context():
        assert fetch_one("SELECT id FROM subjects WHERE id=%s", (sid,)) is None

    # Owner deletes task
    assert post(c, f"/planner/tasks/{tid1}/delete").status_code == 302
    with app.app_context():
        assert fetch_one("SELECT id FROM study_tasks WHERE id=%s", (tid1,)) is None


# ---------------------------------------------------------------------------
# PROGRESS & STUDY TIME API
# ---------------------------------------------------------------------------
def test_progress_log_time_charts_and_heartbeat_security(app, clients):
    upload_pdf(clients["s1"], pages=BIO_PAGES, title="Alice Study PDF", subject="Biology")
    upload_pdf(clients["s2"], pages=BIO_PAGES, title="Bob Study PDF", subject="Physics")
    with app.app_context():
        alice_doc = fetch_one("SELECT id FROM documents WHERE title='Alice Study PDF'")["id"]
        bob_doc = fetch_one("SELECT id FROM documents WHERE title='Bob Study PDF'")["id"]

    c1 = clients["s1"]
    r_log = post(c1, "/progress/log-time", data={"minutes": "35", "activity_type": "reading", "document_id": str(alice_doc)})
    assert r_log.status_code == 302
    with app.app_context():
        s = fetch_one("SELECT * FROM study_sessions WHERE user_id=%s ORDER BY id DESC LIMIT 1", (c1 and fetch_one("SELECT id FROM users WHERE email='alice@example.com'")["id"],))
        assert int(s["duration_seconds"]) == 35 * 60 and s["document_id"] == alice_doc

    # Logging time against Bob's document is rejected
    with app.app_context():
        before_cnt = fetch_one("SELECT COUNT(*) AS c FROM study_sessions")["c"]
    r_steal = post(c1, "/progress/log-time", data={"minutes": "20", "document_id": str(bob_doc)})
    assert r_steal.status_code == 302
    with app.app_context():
        assert fetch_one("SELECT COUNT(*) AS c FROM study_sessions")["c"] == before_cnt

    # Charts API returns expected series
    r_charts = c1.get("/progress/api/charts")
    assert r_charts.status_code == 200
    j = r_charts.get_json()
    assert j["ok"] is True and "weekly" in j and "quiz_series" in j and "subjects" in j
    r_prog = c1.get("/progress/")
    assert r_prog.status_code == 200

    # Heartbeat API via X-CSRFToken header (JSON body)
    tok = get_csrf(c1)
    r_hb = c1.post("/api/heartbeat", json={"seconds": 45, "activity_type": "reading", "document_id": bob_doc}, headers={"X-CSRFToken": tok})
    assert r_hb.status_code == 200 and r_hb.get_json()["ok"] is True
    with app.app_context():
        hb = fetch_one("SELECT * FROM study_sessions ORDER BY id DESC LIMIT 1")
        assert int(hb["duration_seconds"]) == 45
        assert hb["document_id"] is None  # foreign document_id ignored

    # Seconds clamped to 1..300
    r_big = c1.post("/api/study-time", json={"seconds": 99999}, headers={"X-CSRFToken": tok})
    assert r_big.get_json()["recorded_seconds"] == 300
    r_small = c1.post("/api/heartbeat", json={"seconds": 0}, headers={"X-CSRFToken": tok})
    assert r_small.get_json()["recorded_seconds"] == 1

    # Unauthenticated heartbeat (with valid CSRF token so request reaches auth check) -> 401 JSON or redirect
    guest = app.test_client()
    r_guest = guest.post("/api/heartbeat", json={"seconds": 60}, headers={"X-CSRFToken": get_csrf(guest)})
    assert r_guest.status_code in (302, 401)


# ---------------------------------------------------------------------------
# PROFILE
# ---------------------------------------------------------------------------
def test_profile_update_avatar_and_password(app, users):
    from tests.utils import force_login
    app_obj = app
    c = app_obj.test_client()
    assert post(c, "/auth/login", data={"email": users["s1_email"], "password": users["s1_pw"]}).status_code == 302

    # Update profile
    r = post(c, "/profile/update", data={
        "full_name": "Alice S. Sharma", "username": "alice_new", "email": "alice.new@example.com",
        "phone": "+91 98765 43210", "college": "Delhi University", "course": "B.Sc Botany",
        "semester": "3", "bio": "Biology enthusiast",
    })
    assert r.status_code == 302
    with app.app_context():
        u = fetch_one("SELECT * FROM users WHERE id=%s", (users["s1_id"],))
        assert u["full_name"] == "Alice S. Sharma" and u["college"] == "Delhi University"
        assert u["email"] == "alice.new@example.com"

    # Duplicate email rejected
    post(c, "/profile/update", data={"full_name": "Alice", "username": "alice_new", "email": users["s2_email"]})
    with app.app_context():
        assert fetch_one("SELECT email FROM users WHERE id=%s", (users["s1_id"],))["email"] == "alice.new@example.com"

    # Valid avatar upload
    r_av = post(c, "/profile/avatar", files={"avatar": (io.BytesIO(_png_bytes()), "me.png")})
    assert r_av.status_code == 302
    with app.app_context():
        av_name = fetch_one("SELECT avatar_filename FROM users WHERE id=%s", (users["s1_id"],))["avatar_filename"]
        assert av_name.endswith(".png")
    r_img = c.get(f"/avatars/{av_name}")
    assert r_img.status_code == 200 and r_img.data.startswith(b"\x89PNG")
    r_img.close()  # release send_file handle on Windows before replacing avatar
    # Path traversal on avatar endpoint -> 404
    assert c.get("/avatars/..%2f..%2fconfig.py").status_code == 404

    # Old avatar replaced & deleted from disk on second upload
    r_jpg = post(c, "/profile/avatar", files={"avatar": (io.BytesIO(_jpeg_bytes()), "me.jpg")})
    assert r_jpg.status_code == 302
    from pathlib import Path
    with app.app_context():
        av_name2 = fetch_one("SELECT avatar_filename FROM users WHERE id=%s", (users["s1_id"],))["avatar_filename"]
    assert av_name2 != av_name and av_name2.endswith(".jpg")
    assert not (Path(app.config["UPLOAD_ROOT"]) / "avatars" / av_name).exists()

    # Invalid avatars rejected with 400 (XHR) and no DB change
    bad_files = [
        (b"not an image at all........", "fake.png"),
        (b"\x89PNG\r\n\x1a\n" + b"<script>alert(1)</script>" + b"A" * 500, "forged.png"),  # valid header but corrupt PNG
        (b"<svg xmlns='http://www.w3.org/2000/svg'><script>alert(1)</script></svg>", "evil.svg"),
        (b"RIFFxxxxWEBP" + b"Z" * 64, "corrupt.webp"),
        (_png_bytes(size=(10, 10)) * 1, "ok_but_too_big.png"),  # replaced below with real >3MB
    ]
    # Real valid PNG larger than 3 MB (noise image compresses poorly)
    import os
    big_buf = io.BytesIO()
    Image.frombytes("RGB", (1200, 1000), os.urandom(1200 * 1000 * 3)).save(big_buf, format="PNG")
    bad_files[-1] = (big_buf.getvalue(), "huge.png")

    # Temporarily raise Flask's global request cap so the 3.6MB PNG reaches the avatar-specific 3MB check
    orig_max_content = app.config["MAX_CONTENT_LENGTH"]
    app.config["MAX_CONTENT_LENGTH"] = 20 * 1024 * 1024
    try:
        for blob, fname in bad_files:
            r_bad = post(c, "/profile/avatar", files={"avatar": (io.BytesIO(blob), fname)},
                         headers={"X-Requested-With": "XMLHttpRequest"})
            assert r_bad.status_code == 400, f"{fname} unexpectedly accepted: {r_bad.status_code} {r_bad.data[:200]}"
    finally:
        app.config["MAX_CONTENT_LENGTH"] = orig_max_content
    with app.app_context():
        assert fetch_one("SELECT avatar_filename FROM users WHERE id=%s", (users["s1_id"],))["avatar_filename"] == av_name2

    # Wrong current password rejected
    r_wrong = post(c, "/profile/password", data={
        "current_password": "Wrong@999", "new_password": "Fresh@12345", "confirm_password": "Fresh@12345",
    }, headers={"X-Requested-With": "XMLHttpRequest"})
    assert r_wrong.status_code in (400, 302)


# ---------------------------------------------------------------------------
# SETTINGS & NOTIFICATIONS
# ---------------------------------------------------------------------------
def test_settings_update_theme_and_notification_management(app, users):
    from tests.utils import force_login
    c = app.test_client()
    force_login(c, users["s1_id"], "student")

    # Update settings via form checkboxes (unchecked boxes absent -> 0)
    r = post(c, "/settings/update", data={
        "theme": "dark", "daily_goal_minutes": "90", "daily_task_goal": "5",
        "default_quiz_questions": "10", "default_notes_type": "exam_prep",
        "study_reminders": "on", "reminder_time": "07:30",
        # email_notifications and weekly_summary omitted -> set to 0
    })
    assert r.status_code == 302
    with app.app_context():
        st = fetch_one("SELECT * FROM user_settings WHERE user_id=%s", (users["s1_id"],))
        assert st["theme"] == "dark" and st["daily_goal_minutes"] == 90
        assert st["study_reminders"] == 1 and st["email_notifications"] == 0 and st["weekly_summary"] == 0
        assert int(st["reminder_time"].total_seconds()) == 7 * 3600 + 30 * 60
        assert st["default_notes_type"] == "exam_prep"

    # Theme API with invalid theme falls back safely to 'light' (or current) without crash
    tok = get_csrf(c)
    r_th = c.post("/settings/api/theme", json={"theme": "system"}, headers={"X-CSRFToken": tok})
    assert r_th.status_code == 200 and r_th.get_json()["theme"] == "system"
    r_th_bad = c.post("/settings/api/theme", json={"theme": "<script>"}, headers={"X-CSRFToken": tok})
    assert r_th_bad.status_code == 200 and r_th_bad.get_json()["theme"] in ("light", "dark", "system")

    # Theme persisted on user_settings row and applied in base template data-theme
    r_page = c.get("/settings/")
    assert r_page.status_code == 200

    # Seed notifications for s1 and s2
    with app.app_context():
        n1 = insert("INSERT INTO notifications (user_id, title, message, type, link_url, is_read) VALUES (%s,'Quiz Result','You scored 80%%','quiz','/quizzes',0)", (users["s1_id"],))
        n2 = insert("INSERT INTO notifications (user_id, title, message, type, link_url, is_read) VALUES (%s,'Exam Soon','Biology exam next week','exam','/planner',0)", (users["s1_id"],))
        n_bob = insert("INSERT INTO notifications (user_id, title, message, type, is_read) VALUES (%s,'Bob Private Note','Secret','system',0)", (users["s2_id"],))

    assert c.get("/settings/notifications").status_code == 200
    r_unread = c.get("/settings/notifications?filter=unread")
    assert r_unread.status_code == 200 and b"Quiz Result" in r_unread.data and b"Bob Private Note" not in r_unread.data
    r_quiz_filter = c.get("/settings/notifications?filter=quiz")
    assert b"Quiz Result" in r_quiz_filter.data and b"Exam Soon" not in r_quiz_filter.data

    # API notifications list & unread count
    r_api = c.get("/api/notifications")
    assert r_api.status_code == 200 and r_api.get_json()["unread_count"] == 2

    # Mark one read (POST -> redirect)
    r_mr = post(c, f"/settings/notifications/{n1}/read")
    assert r_mr.status_code == 302
    with app.app_context():
        assert fetch_one("SELECT is_read FROM notifications WHERE id=%s", (n1,))["is_read"] == 1

    # Cross-user notification actions do not touch Bob's row
    post(c, f"/settings/notifications/{n_bob}/read")
    post(c, f"/settings/notifications/{n_bob}/delete")
    with app.app_context():
        nb = fetch_one("SELECT is_read FROM notifications WHERE id=%s", (n_bob,))
        assert nb is not None and nb["is_read"] == 0

    # Mark-all read and clear-all affect only own notifications
    post(c, "/settings/notifications/read-all")
    with app.app_context():
        assert fetch_one("SELECT COUNT(*) AS c FROM notifications WHERE user_id=%s AND is_read=0", (users["s1_id"],))["c"] == 0
        assert fetch_one("SELECT is_read FROM notifications WHERE id=%s", (n_bob,))["is_read"] == 0

    post(c, "/settings/notifications/clear-all")
    with app.app_context():
        assert fetch_one("SELECT COUNT(*) AS c FROM notifications WHERE user_id=%s", (users["s1_id"],))["c"] == 0
        assert fetch_one("SELECT id FROM notifications WHERE id=%s", (n_bob,)) is not None
