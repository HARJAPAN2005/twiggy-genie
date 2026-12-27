"""A transaction locks a single shopper on Postgres, or the writer on SQLite."""

import hashlib
import json
import os
import secrets
import sqlite3
import time
from contextlib import contextmanager

from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError

pool = None
hasher = PasswordHasher(memory_cost=19456, time_cost=2, parallelism=1)
DDL = [
    "CREATE TABLE IF NOT EXISTS shoppers (uid TEXT PRIMARY KEY, email TEXT UNIQUE, password_hash TEXT, state TEXT NOT NULL)",
    "CREATE TABLE IF NOT EXISTS sessions (digest TEXT PRIMARY KEY, uid TEXT NOT NULL REFERENCES shoppers(uid) ON DELETE CASCADE, expires BIGINT NOT NULL)",
    "CREATE TABLE IF NOT EXISTS orders (id TEXT PRIMARY KEY, uid TEXT NOT NULL REFERENCES shoppers(uid), placed DOUBLE PRECISION NOT NULL, snapshot TEXT NOT NULL, cancelled INTEGER NOT NULL DEFAULT 0)",
    "CREATE INDEX IF NOT EXISTS user_orders ON orders(uid,placed DESC)",
]


def start():
    global pool
    if url := os.getenv("DATABASE_URL"):
        from psycopg.conninfo import conninfo_to_dict
        from psycopg_pool import ConnectionPool

        settings = conninfo_to_dict(url)
        if settings.get("host") not in {"127.0.0.1", "::1", "localhost"}:
            if settings.get("sslmode") not in {"require", "verify-ca", "verify-full"}:
                raise RuntimeError("Remote PostgreSQL requires TLS")
        if os.getenv("DB_SCHEMA") not in (None, "public", "twiggy"):
            raise RuntimeError("Unsupported database schema")
        pool = ConnectionPool(
            url,
            min_size=1,
            max_size=5,
            timeout=12,
            check=ConnectionPool.check_connection,
            max_waiting=50,
            kwargs={"prepare_threshold": None, "connect_timeout": 7},
        )
    elif "DATABASE_URL" in os.environ or os.getenv("DB_SCHEMA"):
        raise RuntimeError("Missing configured PostgreSQL connection")
    with db(True) as sql:
        if pool:
            sql("SELECT pg_advisory_xact_lock(8213721)")
        for stmt in DDL:
            sql(stmt)


def stop():
    global pool
    if pool:
        pool.close()
    pool = None


@contextmanager
def db(write=False):
    if pool:
        with pool.connection() as c:
            if os.getenv("DB_SCHEMA") == "twiggy":
                c.execute("SET LOCAL search_path TO twiggy")
            yield lambda stmt, params=(): c.execute(stmt.replace("?", "%s"), params)
    else:
        c = sqlite3.connect(os.getenv("DB_FILE", "twiggy.db"), timeout=8)
        try:
            with c:
                c.execute("PRAGMA foreign_keys=ON")
                if write:
                    c.execute("BEGIN IMMEDIATE")
                yield c.execute
        finally:
            c.close()


def digest(raw):
    return hashlib.sha256(raw.encode()).hexdigest()


def issue(uid):
    raw = secrets.token_urlsafe(32)
    with db(True) as sql:
        sql(
            "INSERT INTO sessions VALUES(?,?,?)",
            (digest(raw), uid, int(time.time()) + 7 * 86400),
        )
    return raw


def authenticate(raw):
    return active(digest(raw))


def active(session_digest):
    with db() as sql:
        row = sql(
            "SELECT uid FROM sessions WHERE digest=? AND expires>?",
            (session_digest, time.time()),
        ).fetchone()
    return row[0] if row else None


def register(profile, email=None, password=None):
    uid = secrets.token_hex(16)
    state = json.dumps(
        dict(profile=profile, cart={}, preview=None, conversation={}, version=0)
    )
    encoded = hasher.hash(password) if password else None
    with db(True) as sql:
        if not sql(
            "INSERT INTO shoppers VALUES(?,?,?,?) ON CONFLICT(email) DO NOTHING",
            (uid, email, encoded, state),
        ).rowcount:
            return None
    return issue(uid)


def login(email, password):
    with db() as sql:
        row = sql(
            "SELECT uid,password_hash FROM shoppers WHERE email=?", (email,)
        ).fetchone()
    try:
        if row and hasher.verify(row[1], password):
            return issue(row[0])
    except VerifyMismatchError:
        pass
    return None


@contextmanager
def shopper(uid, write=False):
    with db(write) as sql:
        lock = " FOR UPDATE" if write and pool else ""
        row = sql("SELECT state FROM shoppers WHERE uid=?" + lock, (uid,)).fetchone()
        if not row:
            raise ValueError("Unknown user")
        state = json.loads(row[0])
        yield state, sql
        if write:
            sql("UPDATE shoppers SET state=? WHERE uid=?", (json.dumps(state), uid))
