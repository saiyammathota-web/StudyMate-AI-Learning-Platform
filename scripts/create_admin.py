#!/usr/bin/env python3
"""Create an additional administrator account interactively or via arguments."""
import argparse
import getpass
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from werkzeug.security import generate_password_hash

from app import create_app
from app.db import fetch_one, tx
from app.security import password_errors, validate_email, validate_username


def main():
    parser = argparse.ArgumentParser(description="Create a StudyMate admin user")
    parser.add_argument("--email")
    parser.add_argument("--username")
    parser.add_argument("--full-name", default="StudyMate Admin")
    parser.add_argument("--password")
    args = parser.parse_args()

    app = create_app()
    with app.app_context():
        email = (args.email or input("Admin email: ")).strip().lower()
        username = (args.username or input("Admin username: ")).strip().lower()
        password = args.password or getpass.getpass("Admin password (min 8 chars, upper/lower/digit): ")

        if not validate_email(email):
            sys.exit("Invalid email address.")
        if not validate_username(username):
            sys.exit("Username must be 3-30 letters, numbers, or underscores.")
        errs = password_errors(password)
        if errs:
            sys.exit("Password invalid: " + " ".join(errs))

        if fetch_one("SELECT id FROM users WHERE email = %s OR username = %s", (email, username)):
            sys.exit("A user with that email or username already exists.")

        with tx() as cur:
            cur.execute(
                "INSERT INTO users (full_name, username, email, password_hash, role, is_active, email_verified) VALUES (%s,%s,%s,%s,'admin',1,1)",
                (args.full_name, username, email, generate_password_hash(password)),
            )
            uid = cur.lastrowid
            cur.execute("INSERT INTO user_settings (user_id) VALUES (%s)", (uid,))
        print(f"Admin user '{username}' ({email}) created successfully with id={uid}.")


if __name__ == "__main__":
    main()
