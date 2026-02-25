import sqlite3
import json
import os
from datetime import datetime
import config as cfg
DB_PATH = os.path.expanduser(cfg.get("memory", "db_path", "~/.novarc/memory.db"))
def init_db():
    os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute('''CREATE TABLE IF NOT EXISTS actions (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        timestamp TEXT,
        user_request TEXT,
        task_class TEXT,
        action TEXT,
        path TEXT,
        parameters TEXT,
        result TEXT,
        status TEXT,
        rollback_action TEXT,
        rollback_path TEXT,
        rollback_parameters TEXT,
        snapshot TEXT
    )''')
    conn.commit()
    conn.close()
def log_action(user_request, task_class, action, path, parameters, result, status, rollback=None, snapshot=None):
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute('''INSERT INTO actions
        (timestamp, user_request, task_class, action, path, parameters, result, status, rollback_action, rollback_path, rollback_parameters, snapshot)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)''',
        (
            datetime.now().isoformat(),
            user_request,
            task_class,
            action,
            path,
            json.dumps(parameters),
            result,
            status,
            rollback.get("action") if rollback else None,
            rollback.get("path") if rollback else None,
            json.dumps(rollback.get("parameters", {})) if rollback else None,
            snapshot
        )
    )
    conn.commit()
    conn.close()
def get_last_action():
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute("SELECT * FROM actions ORDER BY id DESC LIMIT 1")
    row = c.fetchone()
    conn.close()
    return row
def get_recent_actions(limit=10):
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute("SELECT * FROM actions ORDER BY id DESC LIMIT ?", (limit,))
    rows = c.fetchall()
    conn.close()
    return rows
def get_action_by_id(action_id):
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute("SELECT * FROM actions WHERE id = ?", (action_id,))
    row = c.fetchone()
    conn.close()
    return row
def build_context(limit=5):
    rows = get_recent_actions(limit)
    if not rows:
        return ""

    # Compact single-line summary — just enough for the model to resolve
    # follow-up pronouns ("same thing", "that path", "again") without
    # bloating the prompt with full results or timestamps.
    # Format: [action:path, action:path, ...]  most recent last.
    entries = []
    for row in reversed(rows):
        action = row[4] or ""
        path = row[5] or ""
        # Shorten path to basename only to save tokens
        short_path = os.path.basename(path.rstrip("/")) or path
        entries.append(f"{action}:{short_path}" if short_path else action)

    return f"[recent: {', '.join(entries)}]"
