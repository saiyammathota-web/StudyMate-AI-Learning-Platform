"""SMTP email delivery with graceful development-mode fallback logging."""
import smtplib
import ssl
from email.message import EmailMessage
from email.utils import formataddr, parseaddr

from flask import current_app


def is_smtp_configured():
    return bool(current_app.config.get("MAIL_SERVER"))


def send_email(to_email, subject, text_body, html_body=None):
    """Send an email via SMTP. Returns (sent: bool, detail: str).

    When SMTP is not configured, logs the message content to the application logger
    and returns (False, 'smtp_not_configured') so callers can show a dev OTP banner
    during local development without ever leaking OTPs in production SMTP setups.
    """
    app = current_app
    if not app.config.get("MAIL_SERVER"):
        if app.config.get("DEBUG"):
            app.logger.warning("SMTP not configured. Email to %s | Subject: %s\n%s", to_email, subject, text_body)
        else:
            # Never write OTP codes or message bodies to production logs.
            app.logger.warning("SMTP not configured; email not sent to %s | Subject: %s", to_email, subject)
        return False, "smtp_not_configured"

    msg = EmailMessage()
    sender = app.config.get("MAIL_DEFAULT_SENDER") or app.config.get("MAIL_USERNAME")
    msg["From"] = formataddr(("StudyMate", parseaddr(sender)[1])) if sender else "no-reply@studymate.local"
    msg["To"] = to_email
    msg["Subject"] = subject
    msg.set_content(text_body)
    if html_body:
        msg.add_alternative(html_body, subtype="html")

    host = app.config["MAIL_SERVER"]
    port = int(app.config.get("MAIL_PORT", 587))
    username = app.config.get("MAIL_USERNAME") or ""
    password = app.config.get("MAIL_PASSWORD") or ""

    try:
        context = ssl.create_default_context()
        if app.config.get("MAIL_USE_SSL"):
            with smtplib.SMTP_SSL(host, port, timeout=20, context=context) as server:
                if username:
                    server.login(username, password)
                server.send_message(msg)
        else:
            with smtplib.SMTP(host, port, timeout=20) as server:
                server.ehlo()
                if app.config.get("MAIL_USE_TLS", True):
                    server.starttls(context=context)
                    server.ehlo()
                if username:
                    server.login(username, password)
                server.send_message(msg)
        return True, "sent"
    except Exception as exc:
        app.logger.exception("SMTP send failed to %s: %s", to_email, exc)
        # In non-production environments without real delivery, log content for developer testing
        if app.config.get("DEBUG"):
            app.logger.warning("DEV EMAIL BODY (delivery failed) -> %s\n%s", to_email, text_body)
        return False, str(exc)


def send_password_reset_otp(user, otp):
    subject = "StudyMate – Your Password Reset OTP"
    text_body = (
        f"Hello {user['full_name']},\n\n"
        f"Your StudyMate password reset OTP is: {otp}\n\n"
        f"This code is valid for 10 minutes. For your security, do not share this code with anyone.\n\n"
        f"If you did not request a password reset, you can safely ignore this email.\n\n"
        f"– Team StudyMate"
    )
    html_body = f"""
    <div style="font-family:Arial,sans-serif;max-width:560px;margin:auto;padding:24px;border:1px solid #e5e7eb;border-radius:12px">
      <h2 style="color:#4f46e5;margin-top:0">StudyMate Password Reset</h2>
      <p>Hello {user['full_name']},</p>
      <p>Use the One-Time Password (OTP) below to reset your StudyMate password:</p>
      <div style="font-size:32px;font-weight:bold;letter-spacing:8px;text-align:center;background:#f5f3ff;color:#4f46e5;padding:16px;border-radius:10px;margin:20px 0">{otp}</div>
      <p style="color:#6b7280;font-size:14px">This code expires in <strong>10 minutes</strong>. Never share it with anyone.</p>
      <p style="color:#6b7280;font-size:13px">If you didn't request this, please ignore this email.</p>
    </div>
    """
    return send_email(user["email"], subject, text_body, html_body)


def send_study_reminder_digest(user, tasks):
    lines = [f"Hello {user['full_name']}, here are your upcoming/pending StudyMate tasks:\n"]
    for t in tasks:
        lines.append(f"- [{t['priority'].upper()}] {t['title']} — due {t['due_date']}" + (f" ({t.get('subject_name')})" if t.get("subject_name") else ""))
    lines.append("\nHappy studying!\n– StudyMate")
    subject = "StudyMate – Your Study Reminder"
    text_body = "\n".join(lines)
    html_items = "".join(f"<li><strong>{t['title']}</strong> – due {t['due_date']} (priority: {t['priority']})</li>" for t in tasks)
    html_body = f"<h3>StudyMate Study Reminder</h3><p>Hello {user['full_name']},</p><ul>{html_items}</ul><p>Happy studying!</p>"
    return send_email(user["email"], subject, text_body, html_body)
