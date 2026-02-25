"""
anomaly/db.py — Anomaly storage layer.
Extends the existing SQLite memory DB with an anomalies table.
"""
import sqlite3
import json
import os
from datetime import datetime
import sys
sys.path.insert(0, os.path.expanduser("~/neuvarc"))
import config as cfg

DB_PATH = os.path.expanduser(cfg.get("memory", "db_path", "~/.novarc/memory.db"))


def init_anomaly_db():
    """Create the anomalies table if it doesn't exist."""
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute('''CREATE TABLE IF NOT EXISTS anomalies (
        id          INTEGER PRIMARY KEY AUTOINCREMENT,
        timestamp   TEXT,
        source      TEXT,       -- cpu | ram | disk | systemd | network | logs
        severity    TEXT,       -- low | medium | high | critical
        title       TEXT,       -- short one-line description
        explanation TEXT,       -- model-generated explanation
        impact      TEXT,       -- model-generated impact assessment
        fix_summary TEXT,       -- human-readable fix description
        fix_action  TEXT,       -- JSON of the proposed Neuvarc action
        status      TEXT,       -- detected | acknowledged | executing | resolved | dismissed
        executed_at TEXT
    )''')
    conn.commit()
    conn.close()


def log_anomaly(source, severity, title, explanation, impact, fix_summary, fix_action):
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute('''INSERT INTO anomalies
        (timestamp, source, severity, title, explanation, impact, fix_summary, fix_action, status)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)''',
        (
            datetime.now().isoformat(),
            source,
            severity,
            title,
            explanation,
            impact,
            fix_summary,
            json.dumps(fix_action) if fix_action else None,
            "detected"
        )
    )
    anomaly_id = c.lastrowid
    conn.commit()
    conn.close()
    return anomaly_id


def update_anomaly_status(anomaly_id, status):
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    if status in ("executing", "resolved"):
        c.execute(
            "UPDATE anomalies SET status=?, executed_at=? WHERE id=?",
            (status, datetime.now().isoformat(), anomaly_id)
        )
    else:
        c.execute("UPDATE anomalies SET status=? WHERE id=?", (status, anomaly_id))
    conn.commit()
    conn.close()


def get_recent_anomalies(limit=20):
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute("SELECT * FROM anomalies ORDER BY id DESC LIMIT ?", (limit,))
    rows = c.fetchall()
    conn.close()
    return rows


def get_anomaly_by_id(anomaly_id):
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute("SELECT * FROM anomalies WHERE id=?", (anomaly_id,))
    row = c.fetchone()
    conn.close()
    return row
