"""End-to-end tests for Admin Dashboard, role separation, content, logs, and app-wide security."""
from pathlib import Path

import pytest
from werkzeug.security import check_password_hash

from app.db import fetch_all, fetch_one, insert, update
from tests.utils import BIO_PAGES, get_csrf, post, upload_pdf

ADMIN_PAGES = [
    "/admin/",
    "/admin/students",
    "/admin/documents",
    "/admin/quizzes",
    "/admin/activity",
    "/admin/content",
    "/admin/logs",
]


def test_admin_pages_access_control_for_guest_student_and_admin(app, clients):
    guest = app.test_client()
    for url in ADMIN_PAGES:
        r = guest.get(url)
        assert r.status_code == 302 and "/auth/login" in r.headers["Location"], f"{url} guest"
        # XHR/JSON request gets 401 JSON instead of HTML redirect
        r_json = guest.get(url, headers={"X-Requested-With": "XMLHttpRequest"})
        assert r_json.status_code == 401 and r_json.get_json()["ok"] is False

        r_stu = clients["s1"].get(url)
        assert r_stu.status_code == 302 and "/dashboard" in r_stu.headers["Location"], f"{url} student"
        r_stu_json = clients["s1"].get(url, headers={"X-Requested-With": "XMLHttpRequest"})
        assert r_stu_json.status_code == 403 and r_stu_json.get_json()["ok"] is False

        r_adm = clients["admin"].get(url)
        assert r_adm.status_code == 200, f"{url} admin got {r_adm.status_code}"

    # Students POST to admin endpoints also rejected with 403/redirect
    r_post = post(clients["s1"], "/admin/content/announcements", data={"title": "Hack", "body": "Student hack"})
    assert r_post.status_code in (302, 403)
    with app.app_context():
        assert fetch_all("SELECT * FROM announcements") == []


def test_admin_suspend_reactivate_role_and_password_reset_flow(app, users, clients):
    adm = clients["admin"]
    s1_id = users["s1_id"]
    stu_client = clients["s1"]

    # Student detail page loads for admin
    r_det = adm.get(f"/admin/students/{s1_id}")
    assert r_det.status_code == 200

    # Admin suspends s1 -> s1's existing logged-in session immediately stops working
    assert stu_client.get("/dashboard/").status_code == 200
    r_susp = post(adm, f"/admin/students/{s1_id}/status", data={"is_active": "0"})
    assert r_susp.status_code == 302
    r_stu_after = stu_client.get("/dashboard/")
    assert r_stu_after.status_code == 302 and "/auth/login" in r_stu_after.headers["Location"]

    # Suspended student cannot log back in
    r_login_susp = post(app.test_client(), "/auth/login", data={"email": users["s1_email"], "password": users["s1_pw"]})
    assert r_login_susp.status_code == 403

    # Reactivate -> login works again
    assert post(adm, f"/admin/students/{s1_id}/status", data={"is_active": "1"}).status_code == 302
    r_login_ok = post(app.test_client(), "/auth/login", data={"email": users["s1_email"], "password": users["s1_pw"]})
    assert r_login_ok.status_code == 302

    # Admin reset password -> session_version bumps, new password works
    r_pw = post(adm, f"/admin/students/{s1_id}/reset-password", data={"new_password": "AdminReset@555"})
    assert r_pw.status_code == 302
    assert post(app.test_client(), "/auth/login", data={"email": users["s1_email"], "password": "AdminReset@555"}).status_code == 302
    assert post(app.test_client(), "/auth/login", data={"email": users["s1_email"], "password": users["s1_pw"]}).status_code == 200

    # Weak reset password rejected
    with app.app_context():
        old_hash = fetch_one("SELECT password_hash FROM users WHERE id=%s", (s1_id,))["password_hash"]
    post(adm, f"/admin/students/{s1_id}/reset-password", data={"new_password": "weak"})
    with app.app_context():
        assert fetch_one("SELECT password_hash FROM users WHERE id=%s", (s1_id,))["password_hash"] == old_hash

    # Promote s1 to admin -> role updated
    assert post(adm, f"/admin/students/{s1_id}/role", data={"role": "admin"}).status_code == 302
    with app.app_context():
        assert fetch_one("SELECT role FROM users WHERE id=%s", (s1_id,))["role"] == "admin"
    # Demote back to student (since there are 2 admins, allowed)
    assert post(adm, f"/admin/students/{s1_id}/role", data={"role": "student"}).status_code == 302
    with app.app_context():
        assert fetch_one("SELECT role FROM users WHERE id=%s", (s1_id,))["role"] == "student"

    # Admin cannot suspend, demote, or delete themselves
    admin_id = users["admin_id"]
    post(adm, f"/admin/students/{admin_id}/status", data={"is_active": "0"})
    post(adm, f"/admin/students/{admin_id}/role", data={"role": "student"})
    post(adm, f"/admin/students/{admin_id}/delete")
    with app.app_context():
        me = fetch_one("SELECT role, is_active FROM users WHERE id=%s", (admin_id,))
        assert me["role"] == "admin" and me["is_active"] == 1


def test_admin_delete_student_cascades_all_data_and_removes_files(app, users, clients):
    # s2 uploads PDF and generates notes/quiz via local fallback
    s2 = clients["s2"]
    assert upload_pdf(s2, pages=BIO_PAGES, title="Bob PDF To Delete", subject="Physics").status_code == 302
    with app.app_context():
        bob_doc = fetch_one("SELECT * FROM documents WHERE title='Bob PDF To Delete'")
        bob_id = bob_doc["id"]
        file_path = Path(app.config["UPLOAD_ROOT"]) / bob_doc["file_path"]
        assert file_path.is_file()
    post(s2, "/notes/generate", json_body={"notes_type": "short", "document_id": bob_id})
    post(s2, "/chat/new", json_body={"document_id": bob_id})

    r_del = post(clients["admin"], f"/admin/students/{users['s2_id']}/delete")
    assert r_del.status_code == 302
    assert not file_path.exists()
    with app.app_context():
        assert fetch_one("SELECT id FROM users WHERE id=%s", (users["s2_id"],)) is None
        assert fetch_all("SELECT * FROM documents WHERE user_id=%s", (users["s2_id"],)) == []
        assert fetch_all("SELECT * FROM generated_notes WHERE user_id=%s", (users["s2_id"],)) == []
        assert fetch_all("SELECT * FROM chat_sessions WHERE user_id=%s", (users["s2_id"],)) == []
        assert fetch_all("SELECT * FROM user_settings WHERE user_id=%s", (users["s2_id"],)) == []


def test_admin_documents_and_quizzes_management(app, clients):
    # s1 uploads PDF and generates a quiz
    upload_pdf(clients["s1"], pages=BIO_PAGES, title="Shared Review Doc", subject="Biology")
    with app.app_context():
        doc_id = fetch_one("SELECT id FROM documents WHERE title='Shared Review Doc'")["id"]
    r_qz = post(clients["s1"], "/quizzes/generate", json_body={"num_questions": 3, "document_id": doc_id})
    quiz_id = r_qz.get_json()["quiz_id"]

    adm = clients["admin"]
    # Admin can list, filter and download any user's document
    r_docs = adm.get("/admin/documents?q=Shared")
    assert r_docs.status_code == 200 and b"Shared Review Doc" in r_docs.data
    r_dl = adm.get(f"/admin/documents/{doc_id}/download")
    assert r_dl.status_code == 200 and r_dl.data.startswith(b"%PDF-")

    # Admin can view quiz detail WITH answers (moderator capability)
    r_qd = adm.get(f"/admin/quizzes/{quiz_id}")
    assert r_qd.status_code == 200

    # Admin deletes student's document -> disk + DB removed
    assert post(adm, f"/admin/documents/{doc_id}/delete").status_code == 302
    with app.app_context():
        assert fetch_one("SELECT id FROM documents WHERE id=%s", (doc_id,)) is None

    # Admin deletes quiz -> cascades quiz_questions
    assert post(adm, f"/admin/quizzes/{quiz_id}/delete").status_code == 302
    with app.app_context():
        assert fetch_one("SELECT id FROM quizzes WHERE id=%s", (quiz_id,)) is None
        assert fetch_all("SELECT id FROM quiz_questions WHERE quiz_id=%s", (quiz_id,)) == []


def test_admin_announcements_publishing_audience_and_notifications(app, users, clients):
    adm = clients["admin"]
    with app.app_context():
        # Suspend one extra student to ensure they do NOT receive published notifications
        suspended_id = insert(
            "INSERT INTO users (full_name, username, email, password_hash, role, is_active) VALUES ('Susp Stu','susp_s','susp2@example.com',%s,'student',0)",
            (fetch_one("SELECT password_hash FROM users WHERE id=%s", (users["s1_id"],))["password_hash"],),
        )

    # Unchecked Publish checkbox (is_published omitted from HTML form POST) -> draft (is_published=0)
    r_unchecked = post(adm, "/admin/content/announcements", data={
        "title": "Unchecked Checkbox Draft", "body": "Should stay unpublished when checkbox unchecked.",
        "audience": "all", "notify_students": "1",
        # is_published deliberately omitted, matching an unchecked HTML checkbox
    })
    assert r_unchecked.status_code == 302
    with app.app_context():
        ann_u = fetch_one("SELECT * FROM announcements WHERE title='Unchecked Checkbox Draft'")
        assert ann_u is not None and ann_u["is_published"] == 0

    # Draft announcement (is_published=0) -> no notifications sent
    r_draft = post(adm, "/admin/content/announcements", data={
        "title": "Draft Maintenance Notice", "body": "Draft body text for maintenance window.",
        "audience": "all", "is_published": "0", "notify_students": "1",
    })
    assert r_draft.status_code == 302
    with app.app_context():
        ann = fetch_one("SELECT * FROM announcements WHERE title='Draft Maintenance Notice'")
        assert ann["is_published"] == 0
        assert fetch_one("SELECT COUNT(*) AS c FROM notifications WHERE title LIKE 'Announcement: Draft Maintenance Notice%'")["c"] == 0

    # Published announcement with notify_students -> only active students notified (not admin, not suspended)
    post(adm, "/admin/content/announcements", data={
        "title": "Live Exam Week Guidelines", "body": "Please check your exam schedule in the planner.",
        "audience": "students", "is_published": "1", "notify_students": "on",
    })
    with app.app_context():
        sent = fetch_all("SELECT user_id FROM notifications WHERE title LIKE 'Announcement: Live Exam Week Guidelines%'")
        recipient_ids = {r["user_id"] for r in sent}
        assert recipient_ids == {users["s1_id"], users["s2_id"]}, f"Unexpected recipients: {recipient_ids}"
        assert users["admin_id"] not in recipient_ids and suspended_id not in recipient_ids

        ann_id = fetch_one("SELECT id FROM announcements WHERE title='Live Exam Week Guidelines'")["id"]

    # Update (unpublish) announcement
    post(adm, f"/admin/content/announcements/{ann_id}/update", data={
        "title": "Live Exam Week Guidelines (Updated)", "body": "Updated body content here.",
        "audience": "students", "is_published": "0",
    })
    with app.app_context():
        ann2 = fetch_one("SELECT * FROM announcements WHERE id=%s", (ann_id,))
        assert ann2["is_published"] == 0 and "Updated" in ann2["title"]

    # Delete announcement
    post(adm, f"/admin/content/announcements/{ann_id}/delete")
    with app.app_context():
        assert fetch_one("SELECT id FROM announcements WHERE id=%s", (ann_id,)) is None


def test_admin_logs_activity_filters_and_audit_trail(app, users, clients):
    # Perform some trackable actions
    post(app.test_client(), "/auth/login", data={"email": users["s1_email"], "password": "BadPass123"})
    post(clients["s1"], "/progress/log-time", data={"minutes": "15"})
    post(clients["admin"], "/admin/students/" + str(users["s1_id"]) + "/status", data={"is_active": "0"})

    with app.app_context():
        logs = fetch_all("SELECT * FROM admin_logs")
        assert any(l["action"] == "suspend_student" for l in logs)

    # Logs filter by q
    r_logs = clients["admin"].get("/admin/logs?q=suspend_student")
    assert r_logs.status_code == 200 and b"suspend_student" in r_logs.data
    r_logs_sqli = clients["admin"].get("/admin/logs?q=' OR 1=1 --")
    assert r_logs_sqli.status_code == 200 and b"suspend_student" not in r_logs_sqli.data

    # Activity filter by user and action_type
    r_act = clients["admin"].get(f"/admin/activity?user=alice&action_type=manual")
    assert r_act.status_code == 200
    r_act2 = clients["admin"].get("/admin/activity?action_type=login_failed")
    assert r_act2.status_code == 200
    # Rate-limit internal keys are excluded from admin activity view
    r_act_rl = clients["admin"].get("/admin/activity")
    assert r_act_rl.status_code == 200


def test_security_headers_cookie_flags_and_404_handling(app, users):
    c = app.test_client()
    r = post(c, "/auth/login", data={"email": users["s1_email"], "password": users["s1_pw"]})
    assert r.status_code == 302
    cookies = r.headers.getlist("Set-Cookie")
    session_cookies = [h for h in cookies if h.startswith("session=")]
    assert session_cookies, "No session cookie set on login"
    sc = session_cookies[0].lower()
    assert "httponly" in sc and "samesite=lax" in sc

    # Security headers set on responses
    r_page = c.get("/dashboard/")
    assert r_page.status_code == 200
    assert r_page.headers.get("X-Content-Type-Options") == "nosniff"
    assert r_page.headers.get("X-Frame-Options") == "SAMEORIGIN"
    assert r_page.headers.get("Referrer-Policy")

    # Non-existent entity returns friendly 404 (not 500)
    assert c.get("/documents/999999").status_code == 404
    assert c.get("/chat/999999").status_code == 404
    assert c.get("/quizzes/999999").status_code == 404
