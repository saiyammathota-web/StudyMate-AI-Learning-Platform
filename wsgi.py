"""WSGI entry point for production servers (gunicorn / waitress).

Examples:
    gunicorn -w 4 -b 0.0.0.0:8000 wsgi:app
    waitress-serve --host=0.0.0.0 --port=8000 wsgi:app
"""
from app import create_app

app = create_app()

if __name__ == "__main__":
    from waitress import serve

    serve(app, host="0.0.0.0", port=8000, threads=8)
