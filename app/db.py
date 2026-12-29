"""PyMySQL database helpers with per-request connections and safe parameterization.

Every query in the application goes through this module using ``%s`` placeholders
so user input is never interpolated into SQL strings.
"""
from contextlib import contextmanager

import pymysql
from flask import current_app, g


def get_conn():
    """Return the per-request PyMySQL connection, opening or reconnecting as needed."""
    conn = getattr(g, "_db_conn", None)
    if conn is not None:
        try:
            conn.ping(reconnect=True)
            return conn
        except Exception:
            try:
                conn.close()
            except Exception:
                pass
            g._db_conn = None

    cfg = current_app.config
    conn = pymysql.connect(
        host=cfg["DB_HOST"],
        port=int(cfg["DB_PORT"]),
        user=cfg["DB_USER"],
        password=cfg["DB_PASSWORD"],
        database=cfg["DB_NAME"],
        charset=cfg.get("DB_CHARSET", "utf8mb4"),
        cursorclass=pymysql.cursors.DictCursor,
        autocommit=False,
        connect_timeout=int(cfg.get("DB_CONNECT_TIMEOUT", 10)),
        read_timeout=90,
        write_timeout=90,
    )
    g._db_conn = conn
    return conn


def close_db(exc=None):
    conn = g.pop("_db_conn", None)
    if conn is not None:
        try:
            if exc is not None:
                conn.rollback()
        except Exception:
            pass
        try:
            conn.close()
        except Exception:
            pass


@contextmanager
def tx():
    """Atomic transaction context manager: yields a DictCursor, commits or rolls back."""
    conn = get_conn()
    cur = conn.cursor()
    try:
        conn.begin()
        yield cur
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        cur.close()


def fetch_one(sql, params=None):
    conn = get_conn()
    with conn.cursor() as cur:
        cur.execute(sql, params)
        row = cur.fetchone()
    conn.commit()  # release read snapshot cleanly
    return row


def fetch_all(sql, params=None):
    conn = get_conn()
    with conn.cursor() as cur:
        cur.execute(sql, params)
        rows = cur.fetchall()
    conn.commit()
    return list(rows) if rows is not None else []


def insert(sql, params=None):
    """Execute an INSERT and return the new primary key (commits immediately)."""
    conn = get_conn()
    with conn.cursor() as cur:
        cur.execute(sql, params)
        last_id = cur.lastrowid
    conn.commit()
    return last_id


def update(sql, params=None):
    """Execute an UPDATE/DELETE and return affected row count (commits immediately)."""
    conn = get_conn()
    with conn.cursor() as cur:
        affected = cur.execute(sql, params)
    conn.commit()
    return affected


class Pagination:
    """Small helper object for rendering Bootstrap paginations."""

    def __init__(self, page, per_page, total):
        self.page = max(1, int(page or 1))
        self.per_page = max(1, int(per_page or 12))
        self.total = int(total or 0)
        self.pages = max(1, (self.total + self.per_page - 1) // self.per_page)
        if self.page > self.pages:
            self.page = self.pages
        self.has_prev = self.page > 1
        self.has_next = self.page < self.pages
        self.prev_num = self.page - 1
        self.next_num = self.page + 1

    @property
    def offset(self):
        return (self.page - 1) * self.per_page

    def iter_pages(self, left_edge=2, right_edge=2, left_current=2, right_current=3):
        last = 0
        for num in range(1, self.pages + 1):
            if (
                num <= left_edge
                or (self.page - left_current) <= num <= (self.page + right_current)
                or num > self.pages - right_edge
            ):
                if last + 1 != num:
                    yield None
                yield num
                last = num
