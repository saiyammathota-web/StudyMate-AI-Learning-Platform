"""Pytest configuration for StudyMate.

Runs against the dedicated `studymate_test_db` MySQL database and an isolated
temporary upload directory. Never touches the development `studymate_db` data.
"""
import sys
from pathlib import Path

import pymysql
import pytest
from werkzeug.security import generate_password_hash

BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))

from app import create_app  # noqa: E402
from app.db import get_conn  # noqa: E402
from scripts.db_tools import apply_schema, reset_database  # noqa: E402

DB_HOST, DB_PORT, DB_USER, DB_PASSWORD = "127.0.0.1", 3306, "root", ""
TEST_DB = "studymate_test_db"

ALL_TABLES = [
    "admin_logs", "notifications", "study_tasks", "quiz_attempts", "quiz_questions",
    "quizzes", "generated_questions", "generated_notes", "chat_messages", "chat_sessions",
    "document_chunks", "documents", "password_resets", "user_settings", "subjects",
    "study_sessions", "announcements", "activity_logs", "users",
]

# Pre-compute password hashes once per session so fixtures stay fast.
PW_HASHES = {
    "Admin@123": generate_password_hash("Admin@123"),
    "Alice@12345": generate_password_hash("Alice@12345"),
    "Bob@123456": generate_password_hash("Bob@123456"),
}


@pytest.fixture(scope="session")
def app(tmp_path_factory):
    # Ensure the test database exists (never touch studymate_db).
    root_conn = pymysql.connect(host=DB_HOST, port=DB_PORT, user=DB_USER, password=DB_PASSWORD)
    try:
        with root_conn.cursor() as cur:
            cur.execute(
                f"CREATE DATABASE IF NOT EXISTS {TEST_DB} CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci"
            )
        root_conn.commit()
    finally:
        root_conn.close()

    reset_database(DB_HOST, DB_PORT, DB_USER, DB_PASSWORD, TEST_DB)
    apply_schema(DB_HOST, DB_PORT, DB_USER, DB_PASSWORD, TEST_DB)

    upload_root = tmp_path_factory.mktemp("studymate_test_uploads")
    overrides = {
        "DB_HOST": DB_HOST,
        "DB_PORT": DB_PORT,
        "DB_USER": DB_USER,
        "DB_PASSWORD": DB_PASSWORD,
        "DB_NAME": TEST_DB,
        "UPLOAD_ROOT": upload_root,
        "MAX_UPLOAD_MB": 2,
        "MAX_CONTENT_LENGTH": 2 * 1024 * 1024,
        "TESTING": True,
        "DEBUG": True,
        "PROPAGATE_EXCEPTIONS": True,
        "GEMINI_API_KEY": "",
        "ALLOW_LOCAL_AI_FALLBACK": True,
        "SECRET_KEY": "pytest-studymate-secret-key-not-for-production",
        "SERVER_NAME": "localhost",
        "AUTO_CREATE_ADMIN": False,
        "WTF_CSRF_ENABLED": True,
        "WTF_CSRF_TIME_LIMIT": None,
        "MAIL_SERVER": "",
    }
    app_obj = create_app(overrides)
    yield app_obj


@pytest.fixture(autouse=True)
def clean_state(app):
    """Truncate every table and remove uploaded files before each test."""
    import shutil

    with app.app_context():
        conn = get_conn()
        with conn.cursor() as cur:
            cur.execute("SET FOREIGN_KEY_CHECKS = 0")
            for table in ALL_TABLES:
                cur.execute(f"TRUNCATE TABLE {table}")
            cur.execute("SET FOREIGN_KEY_CHECKS = 1")
        conn.commit()

    upload_root = Path(app.config["UPLOAD_ROOT"])
    for sub in ("documents", "avatars"):
        sub_dir = upload_root / sub
        if sub_dir.exists():
            shutil.rmtree(sub_dir, ignore_errors=True)
        sub_dir.mkdir(parents=True, exist_ok=True)

    yield

    for sub in ("documents", "avatars"):
        sub_dir = upload_root / sub
        if sub_dir.exists():
            shutil.rmtree(sub_dir, ignore_errors=True)
        sub_dir.mkdir(parents=True, exist_ok=True)


@pytest.fixture
def users(app):
    """Create two students and an administrator directly in the DB."""
    from app.db import insert

    with app.app_context():
        admin_id = insert(
            "INSERT INTO users (full_name, username, email, password_hash, role, is_active, email_verified) "
            "VALUES (%s,%s,%s,%s,'admin',1,1)",
            ("Site Admin", "admin_main", "admin@studymate.com", PW_HASHES["Admin@123"]),
        )
        insert("INSERT INTO user_settings (user_id) VALUES (%s)", (admin_id,))

        s1_id = insert(
            "INSERT INTO users (full_name, username, email, password_hash, role, is_active, email_verified) "
            "VALUES (%s,%s,%s,%s,'student',1,1)",
            ("Alice Sharma", "alice_stu", "alice@example.com", PW_HASHES["Alice@12345"]),
        )
        insert("INSERT INTO user_settings (user_id) VALUES (%s)", (s1_id,))

        s2_id = insert(
            "INSERT INTO users (full_name, username, email, password_hash, role, is_active, email_verified) "
            "VALUES (%s,%s,%s,%s,'student',1,1)",
            ("Bob Verma", "bob_stu", "bob@example.com", PW_HASHES["Bob@123456"]),
        )
        insert("INSERT INTO user_settings (user_id) VALUES (%s)", (s2_id,))

        return {
            "admin_id": admin_id,
            "s1_id": s1_id,
            "s2_id": s2_id,
            "admin_email": "admin@studymate.com",
            "s1_email": "alice@example.com",
            "s2_email": "bob@example.com",
            "admin_pw": "Admin@123",
            "s1_pw": "Alice@12345",
            "s2_pw": "Bob@123456",
        }


@pytest.fixture
def clients(app, users):
    """Logged-in Flask test clients for s1 (student), s2 (other student), admin."""
    from tests.utils import force_login

    app_obj = app
    s1 = app_obj.test_client()
    force_login(s1, users["s1_id"], "student")
    s2 = app_obj.test_client()
    force_login(s2, users["s2_id"], "student")
    admin = app_obj.test_client()
    force_login(admin, users["admin_id"], "admin")
    return {"s1": s1, "s2": s2, "admin": admin, "guest": app_obj.test_client()}
