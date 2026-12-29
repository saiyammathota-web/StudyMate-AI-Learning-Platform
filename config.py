"""Application configuration classes for StudyMate."""
import os
from datetime import timedelta
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")


def _bool(value, default=False):
    if value is None or value == "":
        return default
    return str(value).strip().lower() in {"1", "true", "yes", "on"}


class Config:
    """Base configuration shared by all environments."""

    APP_NAME = "StudyMate"
    SECRET_KEY = os.environ.get("SECRET_KEY", "dev-only-change-me-studymate-secret-key")

    # MySQL settings
    DB_HOST = os.environ.get("DB_HOST", "127.0.0.1")
    DB_PORT = int(os.environ.get("DB_PORT", "3306"))
    DB_USER = os.environ.get("DB_USER", "root")
    DB_PASSWORD = os.environ.get("DB_PASSWORD", "")
    DB_NAME = os.environ.get("DB_NAME", "studymate_db")
    DB_SSL_CA = os.environ.get(
    "DB_SSL_CA",
    str(BASE_DIR / "certs" / "ca.pem")
)
    DB_CHARSET = "utf8mb4"
    DB_CONNECT_TIMEOUT = 10

    # Gemini AI
    GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY", "")
    GEMINI_MODEL = os.environ.get("GEMINI_MODEL", "gemini-2.5-flash")
    AI_TIMEOUT_SECONDS = int(os.environ.get("AI_TIMEOUT_SECONDS", "60"))
    ALLOW_LOCAL_AI_FALLBACK = _bool(os.environ.get("ALLOW_LOCAL_AI_FALLBACK"), True)
    AI_CHUNK_CONTEXT_LIMIT = 7

    # SMTP mail
    MAIL_SERVER = os.environ.get("MAIL_SERVER", "")
    MAIL_PORT = int(os.environ.get("MAIL_PORT", "587"))
    MAIL_USE_TLS = _bool(os.environ.get("MAIL_USE_TLS"), True)
    MAIL_USE_SSL = _bool(os.environ.get("MAIL_USE_SSL"), False)
    MAIL_USERNAME = os.environ.get("MAIL_USERNAME", "")
    MAIL_PASSWORD = os.environ.get("MAIL_PASSWORD", "")
    MAIL_DEFAULT_SENDER = os.environ.get("MAIL_DEFAULT_SENDER") or os.environ.get("MAIL_USERNAME") or "no-reply@studymate.local"

    # Uploads (stored outside static/ so private PDFs can never be accessed directly by URL)
    UPLOAD_ROOT = Path(os.environ.get("UPLOAD_ROOT", str(BASE_DIR / "instance" / "uploads"))).resolve()
    MAX_UPLOAD_MB = int(os.environ.get("MAX_UPLOAD_MB", "16"))
    MAX_CONTENT_LENGTH = MAX_UPLOAD_MB * 1024 * 1024
    ALLOWED_PDF_EXTENSIONS = {"pdf"}
    ALLOWED_IMAGE_EXTENSIONS = {"png", "jpg", "jpeg", "gif", "webp"}
    MAX_AVATAR_BYTES = int(os.environ.get("MAX_AVATAR_MB", "3")) * 1024 * 1024

    # Secure session cookies
    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = "Lax"
    SESSION_COOKIE_SECURE = _bool(os.environ.get("SESSION_COOKIE_SECURE"), False)
    PERMANENT_SESSION_LIFETIME = timedelta(hours=int(os.environ.get("PERMANENT_SESSION_HOURS", "12")))
    SESSION_REFRESH_EACH_REQUEST = True

    # CSRF
    WTF_CSRF_TIME_LIMIT = int(os.environ.get("WTF_CSRF_TIME_LIMIT_SECONDS", "28800"))

    # Default admin seed (development defaults; override via env in production)
    ADMIN_EMAIL = os.environ.get("ADMIN_EMAIL", "admin@studymate.com")
    ADMIN_USERNAME = os.environ.get("ADMIN_USERNAME", "admin")
    ADMIN_PASSWORD = os.environ.get("ADMIN_PASSWORD", "Admin@123")
    AUTO_CREATE_ADMIN = _bool(os.environ.get("AUTO_CREATE_ADMIN"), True)

    # JSON / pagination
    ITEMS_PER_PAGE = 12
    ADMIN_ITEMS_PER_PAGE = 15
    MAX_CONTENT_LENGTH_EXCEEDED_MESSAGE = "File is too large. Maximum allowed size is {mb} MB."

    SMTP_CONFIGURED = bool(os.environ.get("MAIL_SERVER", ""))


class DevelopmentConfig(Config):
    DEBUG = True


class TestingConfig(Config):
    TESTING = True
    DEBUG = True
    DB_NAME = os.environ.get("TEST_DB_NAME", "studymate_test_db")
    WTF_CSRF_ENABLED = True
    AUTO_CREATE_ADMIN = False
    ALLOW_LOCAL_AI_FALLBACK = True
    PERMANENT_SESSION_LIFETIME = timedelta(hours=2)


class ProductionConfig(Config):
    DEBUG = False
    SESSION_COOKIE_SECURE = _bool(os.environ.get("SESSION_COOKIE_SECURE"), True)
    AUTO_CREATE_ADMIN = False


config_by_name = {
    "development": DevelopmentConfig,
    "testing": TestingConfig,
    "production": ProductionConfig,
}


def get_config(env_name=None):
    name = (env_name or os.environ.get("FLASK_ENV") or "development").lower()
    return config_by_name.get(name, DevelopmentConfig)
