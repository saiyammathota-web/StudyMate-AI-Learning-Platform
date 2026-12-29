"""Authentication: registration, login, logout, OTP forgot/reset password."""
import re
import secrets
from datetime import datetime, timedelta

from flask import (
    Blueprint, current_app, flash, g, jsonify, redirect, render_template,
    request, session, url_for,
)
from werkzeug.security import check_password_hash, generate_password_hash

from ..db import fetch_one, insert, tx, update
from ..security import (
    check_rate_limit, clean_str, hash_otp, password_errors, record_activity,
    safe_next_url, validate_email, validate_username,
)
from ..services.mail_service import send_password_reset_otp

bp = Blueprint("auth", __name__, url_prefix="/auth")


def _establish_session(user):
    """Rotate session completely on login to prevent session fixation."""
    session.clear()
    session.permanent = True
    session["user_id"] = user["id"]
    session["session_version"] = user["session_version"]
    session["role"] = user["role"]


def _post_login_redirect(user):
    next_url = safe_next_url(request.args.get("next") or request.form.get("next"))
    if next_url:
        if next_url.startswith("/admin") and user["role"] != "admin":
            return redirect(url_for("dashboard.index"))
        return redirect(next_url)
    if user["role"] == "admin":
        return redirect(url_for("admin.index"))
    return redirect(url_for("dashboard.index"))


@bp.route("/register", methods=["GET", "POST"])
def register():
    if g.get("user"):
        return redirect(url_for("dashboard.index"))

    form_data = {}
    if request.method == "POST":
        form_data = {
            "full_name": clean_str(request.form.get("full_name"), 120),
            "username": clean_str(request.form.get("username"), 50).lower(),
            "email": clean_str(request.form.get("email"), 150).lower(),
        }
        password = request.form.get("password") or ""
        confirm_password = request.form.get("confirm_password") or request.form.get("password_confirm") or ""

        errors = []
        if len(form_data["full_name"]) < 2:
            errors.append("Please enter your full name (at least 2 characters).")
        if not validate_username(form_data["username"]):
            errors.append("Username must be 3–30 characters and contain only letters, numbers, or underscores.")
        if not validate_email(form_data["email"]):
            errors.append("Please enter a valid email address.")
        pw_errs = password_errors(password)
        if pw_errs:
            errors.extend(pw_errs)
        if password != confirm_password:
            errors.append("Password and Confirm Password do not match.")

        if not check_rate_limit("register", limit=20, window_seconds=3600):
            flash("Too many accounts have been created from your network. Please try again after an hour.", "warning")
            return render_template("auth/register.html", form=form_data), 429

        if not errors:
            existing = fetch_one(
                "SELECT id, email, username FROM users WHERE LOWER(email) = %s OR LOWER(username) = %s LIMIT 1",
                (form_data["email"], form_data["username"]),
            )
            if existing:
                if (existing["email"] or "").lower() == form_data["email"]:
                    errors.append("An account with this email address already exists. Please log in instead.")
                else:
                    errors.append("This username is already taken. Please choose another username.")

        if errors:
            for err in errors:
                flash(err, "danger")
            return render_template("auth/register.html", form=form_data), 400

        try:
            with tx() as cur:
                cur.execute(
                    """INSERT INTO users (full_name, username, email, password_hash, role, is_active, email_verified)
                       VALUES (%s, %s, %s, %s, 'student', 1, 0)""",
                    (
                        form_data["full_name"], form_data["username"], form_data["email"],
                        generate_password_hash(password),
                    ),
                )
                user_id = cur.lastrowid
                cur.execute("INSERT INTO user_settings (user_id) VALUES (%s)", (user_id,))
                cur.execute(
                    "INSERT INTO notifications (user_id, title, message, type, link_url) VALUES (%s, %s, %s, 'info', '/documents')",
                    (
                        user_id,
                        "Welcome to StudyMate!",
                        "Upload your first PDF in My Documents to start chatting with your notes, generating summaries, and practicing quizzes.",
                    ),
                )
        except Exception as exc:
            current_app.logger.exception("Registration failed: %s", exc)
            flash("We could not create your account right now. Please try again.", "danger")
            return render_template("auth/register.html", form=form_data), 500

        record_activity("register", "Created a new student account", user_id=user_id)
        user = fetch_one("SELECT * FROM users WHERE id = %s", (user_id,))
        _establish_session(user)
        flash(f"Welcome to StudyMate, {user['full_name'].split()[0]}! Your account is ready.", "success")
        next_url = safe_next_url(request.args.get("next"))
        return redirect(next_url if next_url and not next_url.startswith("/admin") else url_for("dashboard.index"))

    return render_template("auth/register.html", form={})


@bp.route("/login", methods=["GET", "POST"])
def login():
    if g.get("user"):
        return redirect(url_for("admin.index") if g.user["role"] == "admin" else url_for("dashboard.index"))

    next_arg = request.args.get("next", "")
    if request.method == "POST":
        identifier = clean_str(
            request.form.get("email") or request.form.get("identifier") or request.form.get("username"),
            150,
        ).lower()
        password = request.form.get("password") or ""

        if not check_rate_limit("login", limit=30, window_seconds=600):
            flash("Too many login attempts from your network. Please wait 10 minutes and try again.", "warning")
            return render_template("auth/login.html", email=identifier, next=next_arg), 429

        user = fetch_one(
            "SELECT * FROM users WHERE LOWER(email) = %s OR LOWER(username) = %s LIMIT 1",
            (identifier, identifier),
        )

        if user and check_password_hash(user["password_hash"], password):
            if not user["is_active"]:
                record_activity("login_blocked", f"Suspended account login attempt: {user['email']}", user_id=user["id"])
                flash("Your account has been suspended by an administrator. Please contact support.", "danger")
                return render_template("auth/login.html", email=identifier, next=next_arg), 403

            _establish_session(user)
            now = datetime.now()
            update("UPDATE users SET last_login_at = %s WHERE id = %s", (now, user["id"]))
            record_activity("login", "Logged in successfully", user_id=user["id"])
            return _post_login_redirect(user)

        record_activity("login_failed", f"Failed login attempt for '{identifier[:60]}'")
        flash("Invalid email/username or password. Please try again.", "danger")
        return render_template("auth/login.html", email=identifier, next=next_arg), 200

    return render_template("auth/login.html", email="", next=next_arg)


@bp.post("/logout")
def logout():
    if session.get("user_id"):
        record_activity("logout", "Logged out", user_id=session.get("user_id"))
    session.clear()
    flash("You have been logged out securely.", "success")
    return redirect(url_for("main.landing"))


def _create_and_send_otp(user):
    otp = f"{secrets.randbelow(1000000):06d}"
    expires = datetime.now() + timedelta(minutes=10)
    now = datetime.now()
    otp_hash = hash_otp(otp)

    with tx() as cur:
        cur.execute("UPDATE password_resets SET used = 1 WHERE user_id = %s AND used = 0", (user["id"],))
        cur.execute(
            "INSERT INTO password_resets (user_id, otp_hash, expires_at, created_at) VALUES (%s, %s, %s, %s)",
            (user["id"], otp_hash, expires, now),
        )
        token_id = cur.lastrowid

    sent, detail = send_password_reset_otp(user, otp)
    session["reset_user_id"] = user["id"]
    session["reset_token_id"] = token_id
    session.pop("otp_verified_token", None)

    # Only show dev OTP banner when SMTP is genuinely unconfigured and app is in debug/dev mode
    if not sent and detail == "smtp_not_configured" and current_app.config.get("DEBUG", False):
        session["dev_otp_hint"] = otp
        flash("SMTP is not configured for local development. Use the development OTP shown below or check the server console.", "info")
    elif sent:
        session.pop("dev_otp_hint", None)
    else:
        session.pop("dev_otp_hint", None)
        current_app.logger.warning("Password reset email delivery failed for user %s: %s", user["id"], detail)
    return token_id


@bp.route("/forgot-password", methods=["GET", "POST"])
def forgot_password():
    if request.method == "POST":
        email = clean_str(request.form.get("email"), 150).lower()
        if not validate_email(email):
            flash("Please enter a valid email address.", "danger")
            return render_template("auth/forgot_password.html", email=email), 400

        if not check_rate_limit("forgot_pw", limit=10, window_seconds=900):
            flash("Too many password reset requests. Please try again after 15 minutes.", "warning")
            return render_template("auth/forgot_password.html", email=email), 429

        user = fetch_one("SELECT * FROM users WHERE LOWER(email) = %s AND is_active = 1 LIMIT 1", (email,))
        if user:
            _create_and_send_otp(user)
        else:
            # Keep generic message & flow to avoid user enumeration
            session.pop("reset_user_id", None)
            session.pop("reset_token_id", None)
            session.pop("dev_otp_hint", None)
            session["reset_email_hint"] = email

        flash("If an account with that email exists, a 6-digit verification OTP has been generated.", "success")
        return redirect(url_for("auth.verify_otp"))

    return render_template("auth/forgot_password.html", email="")


def _get_reset_row(user_id, token_id):
    if not user_id or not token_id:
        return None
    return fetch_one(
        "SELECT * FROM password_resets WHERE id = %s AND user_id = %s",
        (token_id, user_id),
    )


@bp.route("/verify-otp", methods=["GET", "POST"])
def verify_otp():
    user_id = session.get("reset_user_id")
    token_id = session.get("reset_token_id")
    reset_row = _get_reset_row(user_id, token_id)
    now = datetime.now()
    dev_otp = session.get("dev_otp_hint") if current_app.config.get("DEBUG", False) else None

    if request.method == "POST":
        if not reset_row or reset_row["used"]:
            flash("Your reset session has expired. Please request a new OTP.", "warning")
            return redirect(url_for("auth.forgot_password"))

        if reset_row["expires_at"] < now:
            update("UPDATE password_resets SET used = 1 WHERE id = %s", (reset_row["id"],))
            flash("This OTP has expired (valid for 10 minutes). Please request a new one.", "danger")
            return redirect(url_for("auth.forgot_password"))

        if int(reset_row["attempts"]) >= int(reset_row["max_attempts"]):
            update("UPDATE password_resets SET used = 1 WHERE id = %s", (reset_row["id"],))
            flash("Maximum OTP attempts exceeded. Please request a new OTP.", "danger")
            return redirect(url_for("auth.forgot_password"))

        otp_input = clean_str(request.form.get("otp"), 10).replace(" ", "")
        if not re.fullmatch(r"\d{6}", otp_input):
            flash("Please enter the 6-digit numeric OTP.", "danger")
            return render_template("auth/verify_otp.html", dev_otp=dev_otp), 400

        if hash_otp(otp_input) == reset_row["otp_hash"]:
            new_expiry = now + timedelta(minutes=15)
            update(
                "UPDATE password_resets SET verified = 1, expires_at = %s WHERE id = %s",
                (new_expiry, reset_row["id"]),
            )
            session["otp_verified_token"] = reset_row["id"]
            flash("OTP verified successfully. Please choose a new password.", "success")
            return redirect(url_for("auth.reset_password"))

        attempts_used = int(reset_row["attempts"]) + 1
        update("UPDATE password_resets SET attempts = %s WHERE id = %s", (attempts_used, reset_row["id"]))
        remaining = max(0, int(reset_row["max_attempts"]) - attempts_used)
        flash(f"Incorrect OTP. You have {remaining} attempt{'s' if remaining != 1 else ''} remaining.", "danger")
        return render_template("auth/verify_otp.html", dev_otp=dev_otp), 200

    if not user_id:
        flash("Enter your registered email to receive an OTP.", "info")
        # Still render page cleanly with a prompt to request code
    return render_template("auth/verify_otp.html", dev_otp=dev_otp, has_session=bool(reset_row))


@bp.post("/resend-otp")
def resend_otp():
    user_id = session.get("reset_user_id")
    if not user_id:
        flash("Please start the password reset process again.", "info")
        return redirect(url_for("auth.forgot_password"))

    user = fetch_one("SELECT * FROM users WHERE id = %s AND is_active = 1", (user_id,))
    if not user:
        session.clear()
        return redirect(url_for("auth.forgot_password"))

    if not check_rate_limit("resend_otp", limit=6, window_seconds=600):
        flash("Too many OTP requests. Please wait a few minutes.", "warning")
        return redirect(url_for("auth.verify_otp"))

    _create_and_send_otp(user)
    flash("A new OTP has been generated.", "success")
    return redirect(url_for("auth.verify_otp"))


@bp.route("/reset-password", methods=["GET", "POST"])
def reset_password():
    user_id = session.get("reset_user_id")
    token_id = session.get("otp_verified_token")
    reset_row = _get_reset_row(user_id, token_id)
    now = datetime.now()

    valid_reset = bool(reset_row and reset_row["verified"] and not reset_row["used"] and reset_row["expires_at"] >= now)
    if not valid_reset:
        if request.method == "POST":
            flash("Please verify your OTP before resetting your password.", "warning")
            return redirect(url_for("auth.forgot_password"))
        return render_template("auth/reset_password.html", can_reset=False)

    if request.method == "POST":
        password = request.form.get("password") or ""
        confirm_password = request.form.get("confirm_password") or request.form.get("password_confirm") or ""

        errors = password_errors(password)
        if password != confirm_password:
            errors.append("Password and Confirm Password do not match.")

        if errors:
            for err in errors:
                flash(err, "danger")
            return render_template("auth/reset_password.html", can_reset=True), 400

        with tx() as cur:
            cur.execute(
                "UPDATE users SET password_hash = %s, session_version = session_version + 1, email_verified = 1 WHERE id = %s",
                (generate_password_hash(password), user_id),
            )
            cur.execute("UPDATE password_resets SET used = 1 WHERE id = %s", (reset_row["id"],))

        for k in ("reset_user_id", "reset_token_id", "otp_verified_token", "dev_otp_hint"):
            session.pop(k, None)
        record_activity("password_reset", "Reset password via email OTP verification", user_id=user_id)
        flash("Your password has been reset successfully! Please log in with your new password.", "success")
        return redirect(url_for("auth.login"))

    return render_template("auth/reset_password.html", can_reset=True)
