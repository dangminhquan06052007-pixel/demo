import json
import shutil
import sqlite3
import time
import uuid

from .config import DATA_DIR, SHOT_DIR

DB_PATH = DATA_DIR / "devscope.db"


def _conn():
    c = sqlite3.connect(DB_PATH, timeout=30)
    c.row_factory = sqlite3.Row
    return c


def run(sql, args=(), fetch=None):
    c = _conn()
    try:
        cur = c.execute(sql, args)
        c.commit()
        if fetch == "all":
            return [dict(r) for r in cur.fetchall()]
        if fetch == "one":
            r = cur.fetchone()
            return dict(r) if r else None
    finally:
        c.close()


def init():
    c = _conn()
    c.executescript("""
    CREATE TABLE IF NOT EXISTS sessions(
        id TEXT PRIMARY KEY, url TEXT, created REAL, status TEXT,
        total INTEGER, done INTEGER, error TEXT);
    CREATE TABLE IF NOT EXISTS results(
        id TEXT PRIMARY KEY, session_id TEXT, idx INTEGER, browser TEXT, device TEXT,
        width INTEGER, height INTEGER, dpr REAL, mobile INTEGER, touch INTEGER,
        screenshot TEXT, issues TEXT, metrics TEXT, error TEXT, duration REAL);
    """)
    c.commit()
    c.close()


def create_session(url, total):
    sid = uuid.uuid4().hex[:12]
    run("INSERT INTO sessions VALUES(?,?,?,?,?,?,?)", (sid, url, time.time(), "running", total, 0, None))
    return sid


def bump(sid):
    run("UPDATE sessions SET done=done+1 WHERE id=?", (sid,))


def finish_session(sid, status, error=None):
    run("UPDATE sessions SET status=?, error=? WHERE id=?", (status, error, sid))


def add_result(sid, idx, t, shot, issues, metrics, error, duration):
    run("INSERT INTO results VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", (
        uuid.uuid4().hex[:12], sid, idx, t["browser"], t.get("device", "Custom"),
        t["width"], t["height"], t.get("dpr", 1), int(bool(t.get("mobile"))), int(bool(t.get("touch"))),
        shot, json.dumps(issues or []), json.dumps(metrics or {}), error, duration))


def _parse(r):
    r["issues"] = json.loads(r["issues"] or "[]")
    r["metrics"] = json.loads(r["metrics"] or "{}")
    return r


def get_session(sid):
    s = run("SELECT * FROM sessions WHERE id=?", (sid,), "one")
    if not s:
        return None
    rows = run("SELECT * FROM results WHERE session_id=? ORDER BY idx", (sid,), "all")
    s["results"] = [_parse(r) for r in rows]
    return s


def list_sessions():
    return run("SELECT * FROM sessions ORDER BY created DESC LIMIT 100", (), "all")


def delete_session(sid):
    run("DELETE FROM results WHERE session_id=?", (sid,))
    run("DELETE FROM sessions WHERE id=?", (sid,))
    shutil.rmtree(SHOT_DIR / sid, ignore_errors=True)


def list_results(limit=150):
    return run("""SELECT r.id, r.session_id, r.browser, r.device, r.width, r.height, r.dpr,
                  r.screenshot, s.url, s.created FROM results r JOIN sessions s ON s.id=r.session_id
                  WHERE r.screenshot IS NOT NULL ORDER BY s.created DESC, r.idx LIMIT ?""", (limit,), "all")


def get_result(rid):
    return run("SELECT * FROM results WHERE id=?", (rid,), "one")