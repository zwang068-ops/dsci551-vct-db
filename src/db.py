"""Connection helper. Credentials come from the environment, never the repo."""

from __future__ import annotations

import os

import mysql.connector

DEFAULTS = {
    "host": os.environ.get("VCT_DB_HOST", "127.0.0.1"),
    "port": int(os.environ.get("VCT_DB_PORT", "3306")),
    "user": os.environ.get("VCT_DB_USER", "root"),
    "password": os.environ.get("VCT_DB_PASSWORD", ""),
}
DATABASE = os.environ.get("VCT_DB_NAME", "vct")


def connect(with_db: bool = True, autocommit: bool = True):
    kwargs = dict(DEFAULTS)
    if with_db:
        kwargs["database"] = DATABASE
    conn = mysql.connector.connect(**kwargs, autocommit=autocommit)
    return conn


def server_version() -> str:
    conn = connect(with_db=False)
    try:
        cur = conn.cursor()
        cur.execute("SELECT VERSION()")
        return cur.fetchone()[0]
    finally:
        conn.close()
