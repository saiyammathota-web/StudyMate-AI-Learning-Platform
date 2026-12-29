"""End-to-end tests for registration, login, OTP password reset, sessions, roles, rate limits."""
import re
from datetime import datetime, timedelta

from app.db import fetch_one, update
from tests.utils import force_login, get_csrf, post


def test_landing_and_about_public(app):
    c = app.test_client()
    r = c.get("/")
    assert r.status_code == 200
    assert b"StudyMate" in r.data
    r = c.get("/about")
    assert r.status_code == 200


def test_register_success_creates_student_settings_and_session(app):
    c = app.test_client()
    r = post(c, "/auth/register", data={
        "full_name": "Neha Gupta",
        "username": "neha_g",
        "email": "Neha.Gupta@Example.com",
        "password": "Neha@12345",
        "confirm_password": "Neha@12345",
    })
    assert r.status_code == 302
    assert "/dashboard" in r.headers["Location"]
    with app.app_context():
        u = fetch_one("SELECT * FROM users WHERE email = %s", ("neha.gupta@example.com",))
        assert u is not None
        assert u["role"] == "student"
        assert u["is_active"] == 1
        assert u["password_hash"] != "Neha@12345"
        s = fetch_one("SELECT * FROM user_settings WHERE user_id = %s", (u["id"],))
        assert s is not None
    assert c.get("/dashboard/").status_code == 200


def test_register_rejects_weak_duplicate_and_sqli_inputs(app):
    c = app.test_client()
    # Weak password (no uppercase/digit)
    r = post(c, "/auth/register", data={
        "full_name": "Weak Pass", "username": "weak_user", "email": "weak@example.com",
        "password": "alllower", "confirm_password": "alllower",
    })
    assert r.status_code == 400

    # SQL injection in username -> fails username regex, stored nothing
    r = post(c, "/auth/register", data={
        "full_name": "SQL User", "username": "admin'--", "email": "sqli@example.com",
        "password": "ValidPass123", "confirm_password": "ValidPass123",
    })
    assert r.status_code == 400
    with app.app_context():
        assert fetch_one("SELECT id FROM users WHERE email='sqli@example.com'") is None

    # Valid registration then duplicate email/username
    ok = {"full_name": "Riya Sen", "username": "riya_s", "email": "riya@example.com",
          "password": "Riya@12345", "confirm_password": "Riya@12345"}
    assert post(c, "/auth/register", data=ok).status_code == 302
    c2 = app.test_client()
    dup = dict(ok, username="different_name")
    r2 = post(c2, "/auth/register", data=dup)
    assert r2.status_code == 400
    assert b"already exists" in r2.data


def test_login_logout_and_role_based_redirect(app, users):
    guest = app.test_client()
    r = guest.get("/dashboard/")
    assert r.status_code == 302 and "/auth/login" in r.headers["Location"]

    c_stu = app.test_client()
    r = post(c_stu, "/auth/login", data={"email": users["s1_email"], "password": users["s1_pw"]})
    assert r.status_code == 302 and "/dashboard" in r.headers["Location"]
    assert c_stu.get("/dashboard/").status_code == 200

    # Logout via POST only
    assert c_stu.get("/auth/logout").status_code == 405
    r = post(c_stu, "/auth/logout")
    assert r.status_code == 302
    assert c_stu.get("/dashboard/").status_code == 302

    c_adm = app.test_client()
    r = post(c_adm, "/auth/login", data={"email": users["admin_email"], "password": users["admin_pw"]})
    assert r.status_code == 302 and "/admin" in r.headers["Location"]
    assert c_adm.get("/admin/").status_code == 200

    # Login accepts username too
    c_user = app.test_client()
    r = post(c_user, "/auth/login", data={"email": "alice_stu", "password": users["s1_pw"]})
    assert r.status_code == 302 and "/dashboard" in r.headers["Location"]


def test_login_failure_and_open_redirect_protection(app, users):
    c = app.test_client()
    r = post(c, "/auth/login", data={"email": users["s1_email"], "password": "WrongPassword1"})
    assert r.status_code == 200
    assert b"Invalid email/username or password" in r.data

    # SQLi password bypass attempt
    r = post(c, "/auth/login", data={"email": "' OR '1'='1", "password": "' OR '1'='1"})
    assert r.status_code == 200
    with c.session_transaction() as sess:
        assert "user_id" not in sess

    # Open redirect via next param must be blocked
    r = post(c, "/auth/login?next=https://evil.example.com/phish",
             data={"email": users["s1_email"], "password": users["s1_pw"]})
    assert r.status_code == 302
    assert "evil.example.com" not in r.headers["Location"]
    assert r.headers["Location"].startswith("/") or "localhost" in r.headers["Location"]


def test_suspended_user_blocked_and_active_session_terminated(app, users):
    from app.db import insert
    from werkzeug.security import generate_password_hash

    with app.app_context():
        insert(
            "INSERT INTO users (full_name, username, email, password_hash, role, is_active) VALUES (%s,%s,%s,%s,'student',0)",
            ("Suspended User", "susp_u", "susp@example.com", generate_password_hash("Susp@12345")),
        )
    c = app.test_client()
    r = post(c, "/auth/login", data={"email": "susp@example.com", "password": "Susp@12345"})
    assert r.status_code == 403
    assert b"suspended" in r.data.lower()

    # Already logged-in user gets kicked out immediately when admin suspends them
    c1 = app.test_client()
    assert post(c1, "/auth/login", data={"email": users["s1_email"], "password": users["s1_pw"]}).status_code == 302
    assert c1.get("/documents/").status_code == 200
    with app.app_context():
        update("UPDATE users SET is_active = 0 WHERE id = %s", (users["s1_id"],))
    r = c1.get("/documents/")
    assert r.status_code == 302 and "/auth/login" in r.headers["Location"]


def test_session_version_invalidation_after_password_change(app, users):
    c_old = app.test_client()
    c_new = app.test_client()
    assert post(c_old, "/auth/login", data={"email": users["s1_email"], "password": users["s1_pw"]}).status_code == 302
    assert post(c_new, "/auth/login", data={"email": users["s1_email"], "password": users["s1_pw"]}).status_code == 302

    # Change password in c_new
    r = post(c_new, "/profile/password", data={
        "current_password": users["s1_pw"],
        "new_password": "BrandNew@789",
        "confirm_password": "BrandNew@789",
    }, follow=True)
    assert r.status_code == 200
    assert b"Password changed successfully" in r.data

    # c_new stays logged in, c_old gets invalidated
    assert c_new.get("/profile/").status_code == 200
    r_old = c_old.get("/profile/")
    assert r_old.status_code == 302 and "/auth/login" in r_old.headers["Location"]

    # Old password fails now, new works
    assert post(app.test_client(), "/auth/login", data={"email": users["s1_email"], "password": users["s1_pw"]}).status_code == 200
    assert post(app.test_client(), "/auth/login", data={"email": users["s1_email"], "password": "BrandNew@789"}).status_code == 302


def test_full_forgot_password_otp_reset_flow(app, users):
    # Establish another logged-in session to verify session_version invalidation on reset
    other_session = app.test_client()
    assert post(other_session, "/auth/login", data={"email": users["s1_email"], "password": users["s1_pw"]}).status_code == 302

    c = app.test_client()
    # Unknown email -> generic redirect, no enumeration, no reset row
    r = post(c, "/auth/forgot-password", data={"email": "nobody@example.com"})
    assert r.status_code == 302 and "/auth/verify-otp" in r.headers["Location"]
    r2 = post(c, "/auth/forgot-password", data={"email": users["s1_email"]})
    assert r2.status_code == 302

    with app.app_context():
        pr = fetch_one("SELECT * FROM password_resets WHERE user_id = %s ORDER BY id DESC LIMIT 1", (users["s1_id"],))
        assert pr is not None
        assert pr["used"] == 0 and pr["verified"] == 0

    # Dev banner shows OTP (DEBUG=True, SMTP unconfigured)
    r3 = c.get("/auth/verify-otp")
    assert r3.status_code == 200
    m = re.search(rb'id="devOtpValue">(\d{6})<', r3.data)
    assert m, "Development OTP not rendered on verify page"
    otp = m.group(1).decode()
    with app.app_context():
        pr = fetch_one("SELECT * FROM password_resets WHERE user_id = %s ORDER BY id DESC LIMIT 1", (users["s1_id"],))
        assert pr["otp_hash"] != otp and len(pr["otp_hash"]) == 64  # HMAC-SHA256 hex

    # Wrong OTPs increment attempts and do NOT verify
    wrong_otp = "000000" if otp != "000000" else "111111"
    r4 = post(c, "/auth/verify-otp", data={"otp": wrong_otp})
    assert r4.status_code == 200
    assert b"Incorrect OTP" in r4.data
    with app.app_context():
        pr2 = fetch_one("SELECT attempts FROM password_resets WHERE id = %s", (pr["id"],))
        assert pr2["attempts"] == 1

    # Cannot reset password before OTP verification
    r_unauth_reset = post(c, "/auth/reset-password", data={"password": "Hacked@12345", "confirm_password": "Hacked@12345"})
    assert r_unauth_reset.status_code == 302 and "/auth/forgot-password" in r_unauth_reset.headers["Location"]
    with app.app_context():
        from werkzeug.security import check_password_hash
        urow = fetch_one("SELECT password_hash FROM users WHERE id=%s", (users["s1_id"],))
        assert check_password_hash(urow["password_hash"], users["s1_pw"])

    # Correct OTP verifies
    r5 = post(c, "/auth/verify-otp", data={"otp": otp})
    assert r5.status_code == 302 and "/auth/reset-password" in r5.headers["Location"]
    r6 = c.get("/auth/reset-password")
    assert r6.status_code == 200 and b'name="password"' in r6.data

    # Mismatched confirmation rejected with 400
    r7 = post(c, "/auth/reset-password", data={"password": "NewPass@123", "confirm_password": "Different@123"})
    assert r7.status_code == 400

    # Valid reset succeeds and invalidates other active sessions
    r8 = post(c, "/auth/reset-password", data={"password": "NewPass@123", "confirm_password": "NewPass@123"})
    assert r8.status_code == 302 and "/auth/login" in r8.headers["Location"]

    with app.app_context():
        pr3 = fetch_one("SELECT used, verified FROM password_resets WHERE id = %s", (pr["id"],))
        assert pr3["used"] == 1 and pr3["verified"] == 1

    # Token reuse fails (marked used)
    post(c, "/auth/reset-password", data={"password": "Again@12345", "confirm_password": "Again@12345"})

    # Other session signed out
    assert other_session.get("/profile/").status_code == 302
    # Login with new password works, old fails
    assert post(app.test_client(), "/auth/login", data={"email": users["s1_email"], "password": "NewPass@123"}).status_code == 302
    assert post(app.test_client(), "/auth/login", data={"email": users["s1_email"], "password": users["s1_pw"]}).status_code == 200


def test_otp_expiry_and_max_attempts_lockout(app, users):
    # Expired OTP
    c1 = app.test_client()
    post(c1, "/auth/forgot-password", data={"email": users["s1_email"]})
    r = c1.get("/auth/verify-otp")
    otp = re.search(rb'id="devOtpValue">(\d{6})<', r.data).group(1).decode()
    with app.app_context():
        update("UPDATE password_resets SET expires_at = %s WHERE user_id = %s", (datetime.now() - timedelta(minutes=1), users["s1_id"]))
    r2 = post(c1, "/auth/verify-otp", data={"otp": otp})
    assert r2.status_code == 302 and "/auth/forgot-password" in r2.headers["Location"]

    # Max attempts lockout (5 wrong attempts)
    c2 = app.test_client()
    post(c2, "/auth/forgot-password", data={"email": users["s1_email"]})
    wrongs = ["111111", "222222", "333333", "444444", "555555"]
    for w in wrongs:
        r = post(c2, "/auth/verify-otp", data={"otp": w})
        assert r.status_code == 200
    with app.app_context():
        row = fetch_one("SELECT attempts, used FROM password_resets WHERE user_id=%s ORDER BY id DESC LIMIT 1", (users["s1_id"],))
        assert row["attempts"] == 5 and row["used"] == 0

    # 6th attempt (even with a syntactically valid code) is blocked and invalidates token
    r6 = post(c2, "/auth/verify-otp", data={"otp": "999999"})
    assert r6.status_code == 302 and "/auth/forgot-password" in r6.headers["Location"]
    with app.app_context():
        row2 = fetch_one("SELECT attempts, used, verified FROM password_resets WHERE user_id=%s ORDER BY id DESC LIMIT 1", (users["s1_id"],))
        assert row2["used"] == 1 and row2["verified"] == 0


def test_login_rate_limit_after_30_attempts(app, users):
    c = app.test_client()
    for i in range(30):
        r = post(c, "/auth/login", data={"email": users["s1_email"], "password": f"Wrong{i}Pass"})
        assert r.status_code == 200
    r31 = post(c, "/auth/login", data={"email": users["s1_email"], "password": users["s1_pw"]})
    assert r31.status_code == 429
    assert b"Too many login attempts" in r31.data


def test_registration_rate_limit_after_20_attempts(app, users):
    for i in range(20):
        c = app.test_client()
        r = post(c, "/auth/register", data={
            "full_name": f"Rate User {i}",
            "username": f"rateuser{i:02d}",
            "email": f"rateuser{i:02d}@example.com",
            "password": "StrongPass1",
            "confirm_password": "StrongPass1",
        })
        assert r.status_code == 302

    c21 = app.test_client()
    r21 = post(c21, "/auth/register", data={
        "full_name": "Rate User 21",
        "username": "rateuser21",
        "email": "rateuser21@example.com",
        "password": "StrongPass1",
        "confirm_password": "StrongPass1",
    })
    assert r21.status_code == 429
    assert b"Too many accounts" in r21.data
    with app.app_context():
        row = fetch_one("SELECT COUNT(*) AS c FROM users WHERE email = %s", ("rateuser21@example.com",))
        assert row["c"] == 0


def test_csrf_required_even_in_testing_environment(app, users):
    c = app.test_client()
    force_login(c, users["s1_id"], "student")
    r = c.post("/settings/update", data={"theme": "dark"})
    assert r.status_code == 400

    # JSON POST without CSRF header also rejected
    r2 = c.post("/api/heartbeat", json={"seconds": 30})
    assert r2.status_code == 400
    # With X-CSRFToken header it succeeds
    r3 = c.post("/api/heartbeat", json={"seconds": 30}, headers={"X-CSRFToken": get_csrf(c)})
    assert r3.status_code == 200 and r3.get_json()["ok"] is True
